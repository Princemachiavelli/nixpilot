// Subaru Gen2 EyeSight Cruise Control Switch Interposer (ATmega328P + Omron G3VM-61A1)
//
// Safe USB-serial controller for zero-cut parallel PhotoMOS switching across
// Subaru 24-pin EyeSight Rf21 Pin 19 (CR+, PT10) <-> Pin 7 (CRG, PT2), plus
// optional Pin 20 (CRM, PT9) channels.
//
// Hardware (ATmega328P: Arduino Nano / Uno / Pro Mini):
//   - Active-HIGH outputs driving Omron G3VM-61A1 PhotoMOS LEDs via current-limit
//     resistors (470 ohm on 5V boards -> ~8.2 mA; 330 ohm on 3.3V boards -> ~6.5 mA).
//   - Avoids D0/D1 (UART) and D13 (bootloader LED blink on reset).
//   - ATmega328P boots with all GPIOs High-Z -> zero phantom presses on power-up.
//
// Safety invariants enforced in firmware:
//   1. Hardware WDT (250 ms): any firmware hang resets MCU and opens all PhotoMOS relays.
//   2. Mutual exclusion: at most ONE PhotoMOS channel can ever be energized at a time.
//   3. Hard max pulse clamp (MAX_PULSE_MS = 1200 ms): impossible to trigger EyeSight's
//      stuck-button DTC B28B8/B28B9 even if host crashes or sends an invalid duration.
//   4. Mandatory idle cooldown (MIN_GAP_MS = 80 ms) between pulses so EyeSight always
//      sees a clean 4,020 ohm (~2.3 V) idle return.
//   5. Optional A0 analog sense of CR+ (via 100k series resistor): blocks actuation and
//      holds off for 1500 ms whenever the driver physically presses a wheel button.
//
// Serial protocol (115200 8N1, LF or CRLF terminated):
//   PING
//   STATUS
//   PULSE <RES|SET|DIST_UP|DIST_DN|MAIN|LKAS> [duration_ms]
//   STOP
//   SENSE <0|1> [vref_mv] [idle_low_mv]

#include <Arduino.h>
#include <avr/wdt.h>
#include <ctype.h>
#include <stdlib.h>
#include <string.h>

static const uint32_t SERIAL_BAUD = 115200UL;

// Safe GPIO pins (active-HIGH -> PhotoMOS LED Anode through 470 ohm @ 5V or 330 ohm @ 3.3V)
static const uint8_t PIN_RES     = 2;  // D2: RES / +      (2.32k parallel -> 1,470 ohm)
static const uint8_t PIN_SET     = 3;  // D3: SET / -      (267 ohm parallel -> 250 ohm)
static const uint8_t PIN_DIST_UP = 4;  // D4: DISTANCE +   (820 ohm parallel -> 680 ohm)
static const uint8_t PIN_DIST_DN = 5;  // D5: DISTANCE -   (0 ohm -> ~1 ohm G3VM-61A1 Ron)
static const uint8_t PIN_MAIN    = 6;  // D6: CRUISE MAIN  (Pin 20 CRM, 0 ohm, optional)
static const uint8_t PIN_LKAS    = 7;  // D7: LANE CENTER  (Pin 20 CRM, 820 ohm, optional)

static const uint8_t PIN_SENSE_CR_PLUS = A0;  // Optional CR+ voltage sense via 100k series resistor

// Timing & safety limits
static const uint16_t DEFAULT_PULSE_MS    = 120U;
static const uint16_t MIN_PULSE_MS        = 40U;
static const uint16_t MAX_PULSE_MS        = 1200U;  // Supports 5 mph tap (~120 ms) & 1 mph hold (~700 ms)
static const uint16_t MIN_GAP_MS          = 80U;    // Guaranteed idle return between presses
static const uint16_t HUMAN_HOLDOFF_MS    = 1500U;  // Yield after human presses a wheel button

// Default ADC sense calibration (5.0V Uno/Nano; change via SENSE command if 3.3V board)
static const uint16_t DEFAULT_VREF_MV     = 5000U;
static const uint16_t DEFAULT_IDLE_LOW_MV = 1950U;  // Below ~1.95 V on CR+ indicates button press

enum ChannelId : int8_t {
  CH_NONE    = -1,
  CH_RES     = 0,
  CH_SET     = 1,
  CH_DIST_UP = 2,
  CH_DIST_DN = 3,
  CH_MAIN    = 4,
  CH_LKAS    = 5,
  CH_COUNT   = 6
};

struct ChannelDef {
  const char *name;
  uint8_t pin;
};

static const ChannelDef CHANNELS[CH_COUNT] = {
  {"RES",     PIN_RES},
  {"SET",     PIN_SET},
  {"DIST_UP", PIN_DIST_UP},
  {"DIST_DN", PIN_DIST_DN},
  {"MAIN",    PIN_MAIN},
  {"LKAS",    PIN_LKAS},
};

// Runtime state
static ChannelId active_ch = CH_NONE;
static uint32_t pulse_start_ms = 0;
static uint16_t pulse_dur_ms = 0;
static uint32_t last_release_ms = 0;
static bool has_released = false;

static bool sense_enabled = false;
static uint16_t vref_mv = DEFAULT_VREF_MV;
static uint16_t idle_low_mv = DEFAULT_IDLE_LOW_MV;
static uint32_t human_holdoff_until_ms = 0;
static bool holdoff_active = false;

static char rx_buf[80];
static uint8_t rx_len = 0;
static bool rx_overflow = false;
static const uint8_t MAX_RX_BYTES_PER_LOOP = 64U;

static void release_all(uint32_t now_ms) {
  for (uint8_t i = 0; i < CH_COUNT; i++) {
    digitalWrite(CHANNELS[i].pin, LOW);
  }
  if (active_ch != CH_NONE) {
    active_ch = CH_NONE;
    pulse_dur_ms = 0;
    last_release_ms = now_ms;
    has_released = true;
  }
}

static uint16_t read_sense_adc() {
  // Discard first conversion after mux settle, average 4 samples for clean reading
  (void)analogRead(PIN_SENSE_CR_PLUS);
  uint32_t acc = 0;
  for (uint8_t i = 0; i < 4; i++) {
    acc += (uint16_t)analogRead(PIN_SENSE_CR_PLUS);
  }
  return (uint16_t)(acc >> 2);
}

static uint16_t adc_to_mv(uint16_t adc) {
  return (uint16_t)(((uint32_t)adc * (uint32_t)vref_mv + 511UL) / 1023UL);
}

static bool is_human_pressed_now(uint32_t now_ms, uint16_t *out_adc, uint16_t *out_mv) {
  uint16_t adc = read_sense_adc();
  uint16_t mv = adc_to_mv(adc);
  if (out_adc) *out_adc = adc;
  if (out_mv) *out_mv = mv;

  if (!sense_enabled) {
    return false;
  }
  // Only treat low CR+ as a human press when we are NOT ourselves pulling CR+ down
  if (active_ch == CH_NONE && mv < idle_low_mv) {
    human_holdoff_until_ms = now_ms + HUMAN_HOLDOFF_MS;
    holdoff_active = true;
    return true;
  }
  if (!holdoff_active) {
    return false;
  }
  if ((int32_t)(human_holdoff_until_ms - now_ms) > 0) {
    return true;
  }
  holdoff_active = false;
  return false;
}

static ChannelId parse_channel(const char *tok) {
  for (uint8_t i = 0; i < CH_COUNT; i++) {
    if (strcmp(tok, CHANNELS[i].name) == 0) {
      return (ChannelId)i;
    }
  }
  return CH_NONE;
}

static void str_upper(char *s) {
  while (*s) {
    *s = (char)toupper((unsigned char)*s);
    s++;
  }
}

static void handle_command(char *line, uint32_t now_ms) {
  // Trim leading/trailing whitespace
  while (*line == ' ' || *line == '\t') line++;
  size_t n = strlen(line);
  while (n > 0 && (line[n - 1] == ' ' || line[n - 1] == '\t' || line[n - 1] == '\r' || line[n - 1] == '\n')) {
    line[--n] = '\0';
  }
  if (n == 0) return;

  str_upper(line);

  char *cmd = strtok(line, " \t");
  if (!cmd) return;

  if (strcmp(cmd, "PING") == 0) {
    Serial.println(F("OK PONG v1"));
    return;
  }

  if (strcmp(cmd, "STOP") == 0) {
    release_all(now_ms);
    Serial.println(F("OK STOP"));
    return;
  }

  if (strcmp(cmd, "STATUS") == 0) {
    uint16_t adc = 0;
    uint16_t mv = 0;
    bool human = is_human_pressed_now(now_ms, &adc, &mv);
    uint32_t rem_ms = 0;
    if (active_ch != CH_NONE) {
      uint32_t elapsed = now_ms - pulse_start_ms;
      rem_ms = (elapsed < pulse_dur_ms) ? (pulse_dur_ms - elapsed) : 0;
    }
    Serial.print(F("OK STATUS active="));
    Serial.print(active_ch == CH_NONE ? "NONE" : CHANNELS[active_ch].name);
    Serial.print(F(" rem_ms="));
    Serial.print(rem_ms);
    Serial.print(F(" sense="));
    Serial.print(sense_enabled ? 1 : 0);
    Serial.print(F(" adc="));
    Serial.print(adc);
    Serial.print(F(" mv="));
    Serial.print(mv);
    Serial.print(F(" human="));
    Serial.print(human ? 1 : 0);
    Serial.print(F(" uptime_ms="));
    Serial.println(now_ms);
    return;
  }

  if (strcmp(cmd, "SENSE") == 0) {
    char *en_tok = strtok(NULL, " \t");
    if (!en_tok || (strcmp(en_tok, "0") != 0 && strcmp(en_tok, "1") != 0)) {
      Serial.println(F("ERR BAD_ARGS"));
      return;
    }
    bool new_sense = (en_tok[0] == '1');
    char *vref_tok = strtok(NULL, " \t");
    char *the_tok = strtok(NULL, " \t");
    if (vref_tok) {
      char *endp = NULL;
      long vr = strtol(vref_tok, &endp, 10);
      if (endp == vref_tok || *endp != '\0' || vr < 1800L || vr > 5500L) {
        Serial.println(F("ERR BAD_VREF"));
        return;
      }
      vref_mv = (uint16_t)vr;
    }
    if (the_tok) {
      char *endp = NULL;
      long th = strtol(the_tok, &endp, 10);
      if (endp == the_tok || *endp != '\0' || th < 500L || th > 3000L) {
        Serial.println(F("ERR BAD_THRESH"));
        return;
      }
      idle_low_mv = (uint16_t)th;
    }
    sense_enabled = new_sense;
    human_holdoff_until_ms = 0;
    holdoff_active = false;
    Serial.print(F("OK SENSE "));
    Serial.print(sense_enabled ? 1 : 0);
    Serial.print(' ');
    Serial.print(vref_mv);
    Serial.print(' ');
    Serial.println(idle_low_mv);
    return;
  }

  if (strcmp(cmd, "PULSE") == 0) {
    char *btn_tok = strtok(NULL, " \t");
    if (!btn_tok) {
      Serial.println(F("ERR BAD_BTN"));
      return;
    }
    ChannelId ch = parse_channel(btn_tok);
    if (ch == CH_NONE) {
      Serial.println(F("ERR BAD_BTN"));
      return;
    }

    uint16_t dur_ms = DEFAULT_PULSE_MS;
    char *ms_tok = strtok(NULL, " \t");
    if (ms_tok) {
      char *endp = NULL;
      long v = strtol(ms_tok, &endp, 10);
      if (endp == ms_tok || *endp != '\0' || v < (long)MIN_PULSE_MS || v > (long)MAX_PULSE_MS) {
        Serial.println(F("ERR BAD_MS"));
        return;
      }
      dur_ms = (uint16_t)v;
    }

    if (active_ch != CH_NONE) {
      Serial.println(F("ERR BUSY"));
      return;
    }
    if (has_released && (now_ms - last_release_ms) < MIN_GAP_MS) {
      Serial.println(F("ERR COOLDOWN"));
      return;
    }
    if (is_human_pressed_now(now_ms, NULL, NULL)) {
      Serial.println(F("ERR HUMAN_OVERRIDE"));
      return;
    }

    // Defensive: ensure all channels LOW before asserting the single requested channel
    release_all(now_ms);
    digitalWrite(CHANNELS[ch].pin, HIGH);
    active_ch = ch;
    pulse_start_ms = now_ms;
    pulse_dur_ms = dur_ms;

    Serial.print(F("OK PULSE "));
    Serial.print(CHANNELS[ch].name);
    Serial.print(' ');
    Serial.println(dur_ms);
    return;
  }

  Serial.println(F("ERR UNKNOWN_CMD"));
}

void setup() {
  // Disable WDT first in case of watchdog reset loop on older bootloaders
  wdt_disable();

  // Drive all relay pins LOW before configuring OUTPUT so outputs never glitch HIGH
  for (uint8_t i = 0; i < CH_COUNT; i++) {
    digitalWrite(CHANNELS[i].pin, LOW);
    pinMode(CHANNELS[i].pin, OUTPUT);
  }
  pinMode(PIN_SENSE_CR_PLUS, INPUT);

  Serial.begin(SERIAL_BAUD);
  // Enable 250 ms hardware watchdog: any lockup drops all PhotoMOS relays open
  wdt_enable(WDTO_250MS);
}

void loop() {
  wdt_reset();
  uint32_t now_ms = millis();

  // Auto-release active pulse as soon as duration expires
  if (active_ch != CH_NONE && (now_ms - pulse_start_ms) >= (uint32_t)pulse_dur_ms) {
    release_all(now_ms);
  }

  // Continuously track human presses when sense is enabled
  if (sense_enabled && active_ch == CH_NONE) {
    (void)is_human_pressed_now(now_ms, NULL, NULL);
  }

  // Non-blocking line reader (bounded per loop so UART floods cannot starve pulse release or WDT)
  uint8_t rx_budget = MAX_RX_BYTES_PER_LOOP;
  while (Serial.available() > 0 && rx_budget-- > 0) {
    now_ms = millis();
    if (active_ch != CH_NONE && (now_ms - pulse_start_ms) >= (uint32_t)pulse_dur_ms) {
      release_all(now_ms);
    }

    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (rx_overflow) {
        rx_overflow = false;
        rx_len = 0;
      } else if (rx_len > 0) {
        rx_buf[rx_len] = '\0';
        handle_command(rx_buf, now_ms);
        rx_len = 0;
      }
    } else if (rx_overflow) {
      // Discard remaining bytes of an oversized line until EOL
    } else if (rx_len < (sizeof(rx_buf) - 1)) {
      rx_buf[rx_len++] = c;
    } else {
      // Overflow: drop buffer and discard remainder of line until EOL
      rx_len = 0;
      rx_overflow = true;
      Serial.println(F("ERR LINE_TOO_LONG"));
    }
  }
}
