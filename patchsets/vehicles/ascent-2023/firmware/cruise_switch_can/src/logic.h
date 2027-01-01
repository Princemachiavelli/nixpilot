// Control logic of the cruise switch interposer. No hardware access: the caller gives the
// time, the ADC codes and the received frames, and applies the outputs.
//
// The two switch lines (CR+ and CRM) have one relay and thus one common mode:
//   Tap mode (relay off): the wheel is connected directly to EyeSight. A MOSFET channel puts
//     a resistor in parallel with the 4.02 kOhm idle resistor of the wheel.
//   In-line mode (relay on): the wheel is connected to the sense inputs of the board and
//     EyeSight sees only the board: its idle resistors (output "idle") and the channels. The
//     firmware copies each wheel button to EyeSight.
// A fault on one line sets the two lines back to tap mode.
#ifndef LOGIC_H
#define LOGIC_H

#include <stdbool.h>
#include <stdint.h>

#include "hal.h"
#include "protocol.h"

// Timing rules (ms)
#define LINK_TIMEOUT_MS 250u    // no valid command frame: release all outputs
#define PRESS_MIN_MS 40u
#define PRESS_MAX_MS 1200u
#define PRESS_GAP_MS 80u        // idle time between two presses on one line
#define DRIVER_HOLDOFF_MS 1500u // no simulated press after the driver operated a button
#define SETTLE_MS 20u           // measurements are not used after a relay or channel change
// Relay on: the idle resistors come on after this time, when the wheel is disconnected (the operate time
// of the relay is 3 ms maximum). Relay off:
// they go off immediately, before the wheel is connected again (the contacts need 1 to 3 ms).
// If the wheel and the idle resistors are connected at the same time, EyeSight sees 2 kOhm, which
// is near RES. A short open line is the better error.
#define IDLE_DELAY_MS 4u
#define IDLE_STUCK_FAIL_MS 30000u // tap mode: 2 kOhm or RES for this time: an idle MOSFET is stuck
#define WHEEL_DEBOUNCE_MS 10u
#define READBACK_FAIL_MS 30u
#define STUCK_FAIL_MS 50u
#define WHEEL_OPEN_FAIL_MS 100u
#define STATUS_PERIOD_MS 50u

// Decision thresholds for the EyeSight line voltage (mV): the middle between two adjacent
// voltage windows of the Subaru service manual (0-0.1, 0.5-0.6, 1.1-1.2, 1.6-1.8, 2.2-2.4 V).
#define ES_MV_SHORT_MAX 300u
#define ES_MV_250_MAX 850u
#define ES_MV_680_MAX 1400u
#define ES_MV_1470_MAX 2000u
#define ES_MV_IDLE_MAX 2650u
// The monitor is a 100k/100k divider: code = mV / 2 * 4095 / 3300
#define ES_CODE(mv) ((uint16_t)(((uint32_t)(mv) * 4095u) / 6600u))

// Read-back of a simulated press: the EyeSight line voltage must be in the service manual
// window of the button, with this margin. A wheel button in parallel moves the voltage out
// of the window (see the README for the two cases in which it does not).
#define READBACK_MARGIN_MV 50u

// Wheel sense: 1 kOhm pull-up to the ADC reference, thus code = 4095 * R / (R + 1000).
// The thresholds are the middle between the codes of 0, 250, 680, 1470, 4020 Ohm and open.
#define WHEEL_CODE_SHORT_MAX 409u
#define WHEEL_CODE_250_MAX 1238u
#define WHEEL_CODE_680_MAX 2047u
#define WHEEL_CODE_1470_MAX 2858u
#define WHEEL_CODE_IDLE_MAX 3687u

enum line_id { LINE_CRP = 0, LINE_CRM = 1, LINE_COUNT = 2 };

struct line_state {
  uint32_t change_ms;       // last relay or channel change
  enum button drive;        // button that is simulated on this line, or BTN_NONE
  bool drive_is_driver;     // true: copy of a wheel button, false: host command
  uint32_t drive_start_ms;
  uint16_t drive_time_ms;
  bool driver_seen;         // the driver operated a button on this line
  uint32_t driver_ms;       // last time with driver activity
  enum level wheel_candidate;
  uint32_t wheel_candidate_ms;
  enum level wheel_level;   // debounced, LVL_UNKNOWN when the relay is off
  enum level es_level;
  uint16_t es_code;
  bool mismatch;            // a read-back mismatch is in progress
  uint32_t mismatch_ms;
  bool low;                 // tap mode: the line is at the level of RES or 2 kOhm
  uint32_t low_ms;
  enum fault fault;
};

struct logic_state {
  struct line_state line[LINE_COUNT];
  bool relay_on;
  bool idle_on;             // idle resistors of the board
  uint32_t relay_ms;        // last relay change
  bool link_seen;
  uint32_t link_ms;
  uint8_t flags;
  uint8_t last_counter;
  bool counter_valid;
  uint8_t last_seq;
  bool seq_valid;
  enum press_result last_result;
  uint32_t status_ms;
  uint8_t status_counter;
};

struct logic_inputs {
  uint32_t now_ms;
  uint16_t adc_es[LINE_COUNT];    // 12-bit code of the EyeSight line monitor
  uint16_t adc_wheel[LINE_COUNT]; // 12-bit code of the wheel sense input
  bool reset_was_watchdog;
  bool clock_is_hse;
};

struct logic_outputs {
  uint8_t channel_mask; // bit (button - 1), same order as hal_set_channels
  bool relay;
  bool idle; // idle resistors of the two lines
  bool led_stat;
  bool led_can;
  bool status_valid;
  struct can_frame status;
};

void logic_init(struct logic_state *s);
void logic_command(struct logic_state *s, const struct can_frame *frame, uint32_t now_ms);
void logic_step(struct logic_state *s, const struct logic_inputs *in, struct logic_outputs *out);

enum level logic_level_from_es_code(uint16_t code);
enum level logic_level_from_wheel_code(uint16_t code);
// -1: below the read-back window of this level, 0: in the window, +1: above
int logic_readback_compare(uint16_t es_code, enum level expected);
enum line_id logic_button_line(enum button b);
enum level logic_button_level(enum button b);

#endif