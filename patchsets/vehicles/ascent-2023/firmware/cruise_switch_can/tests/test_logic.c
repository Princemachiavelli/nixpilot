// Host tests of the control logic with an ideal model of the switch lines.
// Build and run: make test
#include <stdio.h>
#include <string.h>

#include "can_timing.h"
#include "logic.h"

static int g_failures;
static int g_checks;
#define CHECK(cond)                                                      \
  do {                                                                   \
    g_checks++;                                                          \
    if (!(cond)) {                                                       \
      g_failures++;                                                      \
      printf("  FAIL %s:%d: %s\n", __func__, __LINE__, #cond);           \
    }                                                                    \
  } while (0)

// --- Ideal plant (values of board Rev 2.4 and of the Subaru service manual) ---
#define R_OPEN 1e12
static const double CHANNEL_OHM[BTN_COUNT] = {0, 2320.0, 267.0, 820.0, 0.3, 0.3, 820.0};

struct sim {
  struct logic_state st;
  struct logic_outputs out;
  uint32_t now;
  double wheel_ohm[LINE_COUNT];
  bool stuck[BTN_COUNT];  // MOSFET channel that stays closed
  bool broken[BTN_COUNT]; // MOSFET channel that does not close
  bool idle_stuck[LINE_COUNT];  // idle MOSFET that stays closed
  bool idle_broken[LINE_COUNT]; // idle MOSFET that does not close
  bool relay_stuck_off;         // relay that does not operate
  bool tap_harness;             // the wheel is connected to EyeSight, W+ and WM are open
  uint8_t counter;
  uint8_t seq;
  uint8_t flags;
  double v_es[LINE_COUNT];
  bool host_on;
};

static void sim_init(struct sim *m) {
  memset(m, 0, sizeof(*m));
  logic_init(&m->st);
  m->wheel_ohm[0] = 4020.0;
  m->wheel_ohm[1] = 4020.0;
}

static void plant(struct sim *m, struct logic_inputs *in) {
  for (int line = 0; line < LINE_COUNT; line++) {
    bool relay = m->out.relay && !m->relay_stuck_off;
    double g = 1.0 / 200000.0;
    if (!relay || m->tap_harness) {
      g += 1.0 / m->wheel_ohm[line];
    }
    if ((m->out.idle && !m->idle_broken[line]) || m->idle_stuck[line]) {
      g += 1.0 / 4020.0;
    }
    for (int b = BTN_RES; b < BTN_COUNT; b++) {
      bool closed = (((unsigned)m->out.channel_mask >> (unsigned)(b - 1)) & 1u) != 0u;
      closed = (closed && !m->broken[b]) || m->stuck[b];
      if (closed && (int)logic_button_line((enum button)b) == line) {
        g += 1.0 / CHANNEL_OHM[b];
      }
    }
    double r = 1.0 / g;
    m->v_es[line] = 2.915 * r / (r + 1075.0);
    in->adc_es[line] = (uint16_t)(m->v_es[line] / 2.0 / 3.3 * 4095.0 + 0.5);
    double rw = relay && !m->tap_harness ? m->wheel_ohm[line] : R_OPEN;
    in->adc_wheel[line] = (uint16_t)(4095.0 * rw / (rw + 1000.0) + 0.5);
  }
}

static struct can_frame command(struct sim *m, enum button b, uint16_t time_ms) {
  struct can_frame f = {.id = CAN_ID_COMMAND, .dlc = 8};
  m->counter = (uint8_t)((m->counter + 1u) & 0xFu);
  if (b != BTN_NONE) {
    m->seq++;
  }
  f.data[0] = m->flags;
  f.data[1] = (uint8_t)b;
  f.data[2] = m->seq;
  f.data[3] = (uint8_t)(time_ms & 0xFFu);
  f.data[4] = (uint8_t)(time_ms >> 8);
  f.data[5] = CMD_MAGIC;
  f.data[6] = m->counter;
  f.data[7] = protocol_crc8(f.id, f.data, 7);
  return f;
}

// Run the simulation. The host sends a heartbeat frame each 50 ms when host_on is true.
static void run(struct sim *m, uint32_t ms) {
  for (uint32_t i = 0; i < ms; i++) {
    m->now++;
    if (m->host_on && m->now % 50u == 0u) {
      struct can_frame f = command(m, BTN_NONE, 0);
      logic_command(&m->st, &f, m->now);
    }
    struct logic_inputs in = {.now_ms = m->now, .clock_is_hse = true};
    plant(m, &in);
    logic_step(&m->st, &in, &m->out);
  }
}

static void press(struct sim *m, enum button b, uint16_t time_ms) {
  struct can_frame f = command(m, b, time_ms);
  logic_command(&m->st, &f, m->now);
}

static void start_host(struct sim *m, uint8_t flags) {
  m->flags = flags;
  m->host_on = true;
  run(m, 300);
}

static uint8_t mask_of(enum button b) { return (uint8_t)(1u << (b - 1)); }

// --- Tests ---
static void test_crc_and_timing(void) {
  // CRC-8 SAE J1850 check value for "123456789" is 0x4B
  CHECK(protocol_crc8(0x3231u, (const uint8_t *)"3456789", 7) == 0x4Bu);
  unsigned tq_per_bit = 1u + CAN_TSEG1_TQ + CAN_TSEG2_TQ;
  CHECK(CAN_CLOCK_HZ / CAN_PRESCALER / tq_per_bit == 500000u);
  CHECK(CAN_CLOCK_HZ % (CAN_PRESCALER * tq_per_bit) == 0u);
  double sample = (1.0 + CAN_TSEG1_TQ) / tq_per_bit;
  CHECK(sample >= 0.80 && sample <= 0.875);
  CHECK(CAN_SJW_TQ <= CAN_TSEG2_TQ);
  CHECK(CAN_NBTP_VALUE == ((1u << 25) | (1u << 16) | (12u << 8) | 1u));
}

static void test_levels(void) {
  // EyeSight voltage windows of the service manual (mV) -> level
  static const struct {
    unsigned lo, hi;
    enum level lvl;
  } windows[] = {{0, 100, LVL_SHORT}, {500, 600, LVL_250}, {1100, 1200, LVL_680},
                 {1600, 1800, LVL_1470}, {2200, 2400, LVL_IDLE}, {2850, 5000, LVL_OPEN}};
  for (unsigned i = 0; i < sizeof(windows) / sizeof(windows[0]); i++) {
    // +/-3 % for the ADC reference (XC6206 +/-2 %) and the divider
    for (unsigned mv = windows[i].lo; mv <= windows[i].hi; mv += 10) {
      CHECK(logic_level_from_es_code((uint16_t)(mv * 0.97 / 2 / 3300 * 4095)) == windows[i].lvl);
      CHECK(logic_level_from_es_code((uint16_t)(mv * 1.03 / 2 / 3300 * 4095)) == windows[i].lvl);
    }
  }
  static const struct {
    double ohm;
    enum level lvl;
  } wheel[] = {{0.5, LVL_SHORT}, {250, LVL_250}, {680, LVL_680}, {1470, LVL_1470},
               {4020, LVL_IDLE}, {R_OPEN, LVL_OPEN}};
  for (unsigned i = 0; i < sizeof(wheel) / sizeof(wheel[0]); i++) {
    for (double tol = 0.95; tol <= 1.05; tol += 0.05) {
      double r = wheel[i].ohm * tol;
      CHECK(logic_level_from_wheel_code((uint16_t)(4095.0 * r / (r + 1000.0))) == wheel[i].lvl);
    }
  }
  CHECK(logic_level_from_es_code(0xFFFFu) == LVL_UNKNOWN);
}

static void test_no_host_no_output(void) {
  struct sim m;
  sim_init(&m);
  run(&m, 1000);
  CHECK(m.out.channel_mask == 0u && !m.out.relay && !m.out.idle);
  // A frame with a bad CRC, a bad magic value or a bad ID does not start the link
  struct can_frame f = command(&m, BTN_NONE, 0);
  f.data[7] ^= 1u;
  logic_command(&m.st, &f, m.now);
  f = command(&m, BTN_NONE, 0);
  f.data[5] = 0u;
  f.data[7] = protocol_crc8(f.id, f.data, 7);
  logic_command(&m.st, &f, m.now);
  f = command(&m, BTN_NONE, 0);
  f.id = 0x6E2u;
  logic_command(&m.st, &f, m.now);
  run(&m, 10);
  CHECK(!m.out.led_can);
}

static void test_tap_press_each_button(void) {
  static const struct {
    enum button b;
    double lo, hi;
  } cases[] = {{BTN_RES, 1.6, 1.8}, {BTN_SET, 0.5, 0.6}, {BTN_DIST_UP, 1.1, 1.2},
               {BTN_DIST_DN, 0.0, 0.1}, {BTN_MAIN, 0.0, 0.1}, {BTN_LKAS, 1.1, 1.2}};
  struct sim m;
  sim_init(&m);
  start_host(&m, 0);
  for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
    int line = (int)logic_button_line(cases[i].b);
    press(&m, cases[i].b, 120);
    run(&m, 60);
    CHECK(m.st.last_result == PRESS_OK);
    CHECK(m.out.channel_mask == mask_of(cases[i].b));
    CHECK(m.v_es[line] >= cases[i].lo && m.v_es[line] <= cases[i].hi);
    CHECK(m.v_es[1 - line] >= 2.2 && m.v_es[1 - line] <= 2.4);
    run(&m, 62);
    CHECK(m.out.channel_mask == 0u); // 120 ms press is over (1 ms tolerance)
    CHECK(m.v_es[line] >= 2.2 && m.v_es[line] <= 2.4);
    CHECK(m.st.line[line].fault == FAULT_NONE);
    run(&m, 200);
  }
}

static void test_press_rules(void) {
  struct sim m;
  sim_init(&m);
  start_host(&m, 0);
  // Time clamp: 5000 ms -> 1200 ms, 1 ms -> 40 ms
  press(&m, BTN_RES, 5000);
  run(&m, 1199);
  CHECK(m.out.channel_mask == mask_of(BTN_RES));
  run(&m, 3);
  CHECK(m.out.channel_mask == 0u);
  run(&m, 200);
  press(&m, BTN_SET, 1);
  run(&m, 39);
  CHECK(m.out.channel_mask == mask_of(BTN_SET));
  run(&m, 3);
  CHECK(m.out.channel_mask == 0u);
  // Gap: a press in less than 80 ms after the release is refused
  run(&m, 30);
  press(&m, BTN_SET, 100);
  CHECK(m.st.last_result == PRESS_COOLDOWN);
  run(&m, 60);
  // Busy: one host press at a time (also on the other line)
  press(&m, BTN_RES, 300);
  CHECK(m.st.last_result == PRESS_OK);
  run(&m, 30);
  press(&m, BTN_MAIN, 100);
  CHECK(m.st.last_result == PRESS_BUSY);
  CHECK(m.out.channel_mask == mask_of(BTN_RES));
  run(&m, 400);
  // Bad button number
  press(&m, (enum button)9, 100);
  CHECK(m.st.last_result == PRESS_BAD_ARG);
  // A repeated frame (same counter) starts nothing
  struct can_frame f = command(&m, BTN_RES, 100);
  logic_command(&m.st, &f, m.now);
  run(&m, 300);
  CHECK(m.out.channel_mask == 0u);
  logic_command(&m.st, &f, m.now);
  run(&m, 5);
  CHECK(m.out.channel_mask == 0u);
  // A host that repeats one frame (same counter) does not keep the link alive
  m.host_on = false;
  f = command(&m, BTN_NONE, 0);
  for (int i = 0; i < 20; i++) {
    logic_command(&m.st, &f, m.now);
    run(&m, 50);
  }
  CHECK(!m.out.led_can);
}

static void test_first_frame_starts_no_press(void) {
  struct sim m;
  sim_init(&m);
  run(&m, 100);
  press(&m, BTN_RES, 100); // first frame of the link
  run(&m, 30);
  CHECK(m.out.channel_mask == 0u);
  m.host_on = true;
  run(&m, 100);
  press(&m, BTN_RES, 100);
  run(&m, 30);
  CHECK(m.out.channel_mask == mask_of(BTN_RES));
}

static void test_link_loss(void) {
  struct sim m;
  sim_init(&m);
  start_host(&m, CMD_FLAG_INLINE);
  CHECK(m.out.relay && m.out.idle);
  press(&m, BTN_RES, 1200);
  run(&m, 30);
  CHECK(m.out.channel_mask == mask_of(BTN_RES));
  m.host_on = false;
  uint32_t t0 = m.now;
  while (m.now - t0 < 1000u && (m.out.channel_mask != 0u || m.out.relay)) {
    run(&m, 1);
  }
  CHECK(m.now - t0 >= 200u && m.now - t0 <= 251u); // README rule: 250 ms
  CHECK(!m.out.led_can);
  // The link comes back: the relays close again, but no press starts
  m.host_on = true;
  run(&m, 300);
  CHECK(m.out.relay && m.out.idle && m.out.channel_mask == 0u);
}

static void test_inline_copy(void) {
  static const struct {
    int line;
    double ohm;
    enum button b;
    double lo, hi;
  } cases[] = {{0, 1470, BTN_RES, 1.6, 1.8},    {0, 250, BTN_SET, 0.5, 0.6},
               {0, 680, BTN_DIST_UP, 1.1, 1.2}, {0, 0.5, BTN_DIST_DN, 0.0, 0.1},
               {1, 0.5, BTN_MAIN, 0.0, 0.1},    {1, 680, BTN_LKAS, 1.1, 1.2}};
  struct sim m;
  sim_init(&m);
  start_host(&m, CMD_FLAG_INLINE);
  CHECK(m.out.relay && m.out.idle);
  CHECK(m.v_es[0] >= 2.2 && m.v_es[0] <= 2.4);
  for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
    m.wheel_ohm[cases[i].line] = cases[i].ohm;
    uint32_t t0 = m.now;
    while (m.now - t0 < 100u && m.out.channel_mask != mask_of(cases[i].b)) {
      run(&m, 1);
    }
    CHECK(m.now - t0 <= WHEEL_DEBOUNCE_MS + 2u); // copy delay
    run(&m, 2000);                               // a long press stays for the complete time
    CHECK(m.out.channel_mask == mask_of(cases[i].b));
    CHECK(m.v_es[cases[i].line] >= cases[i].lo && m.v_es[cases[i].line] <= cases[i].hi);
    m.wheel_ohm[cases[i].line] = 4020.0;
    run(&m, WHEEL_DEBOUNCE_MS + 2u);
    CHECK(m.out.channel_mask == 0u);
    CHECK(m.st.line[0].fault == FAULT_NONE && m.st.line[1].fault == FAULT_NONE);
    run(&m, 100);
  }
}

static void test_driver_priority(void) {
  struct sim m;
  sim_init(&m);
  // In-line mode: the wheel button replaces a host press
  start_host(&m, CMD_FLAG_INLINE);
  press(&m, BTN_RES, 1000);
  run(&m, 100);
  CHECK(m.out.channel_mask == mask_of(BTN_RES));
  m.wheel_ohm[0] = 250.0;
  run(&m, 15);
  CHECK(m.out.channel_mask == mask_of(BTN_SET));
  CHECK(m.st.last_result == PRESS_DRIVER);
  m.wheel_ohm[0] = 4020.0;
  run(&m, 100);
  CHECK(m.out.channel_mask == 0u);
  // Hold-off: 1500 ms after the driver, a host press is refused
  press(&m, BTN_RES, 100);
  CHECK(m.st.last_result == PRESS_DRIVER);
  run(&m, DRIVER_HOLDOFF_MS);
  press(&m, BTN_RES, 100);
  CHECK(m.st.last_result == PRESS_OK);
  run(&m, 300);

  // Tap mode: the wheel is in parallel. A wheel button during a host press stops the press.
  sim_init(&m);
  start_host(&m, 0);
  press(&m, BTN_RES, 1000);
  run(&m, 100);
  m.wheel_ohm[0] = 250.0;
  run(&m, READBACK_FAIL_MS + 3u);
  CHECK(m.out.channel_mask == 0u);
  CHECK(m.st.last_result == PRESS_DRIVER);
  CHECK(m.st.line[0].fault == FAULT_NONE);
  CHECK(m.v_es[0] >= 0.5 && m.v_es[0] <= 0.6); // EyeSight sees only the wheel button
  m.wheel_ohm[0] = 4020.0;
  run(&m, 100);
  press(&m, BTN_SET, 100);
  CHECK(m.st.last_result == PRESS_DRIVER);
  // Tap mode, wheel button pushed before the command
  run(&m, DRIVER_HOLDOFF_MS);
  m.wheel_ohm[0] = 1470.0;
  run(&m, 30);
  press(&m, BTN_SET, 100);
  CHECK(m.st.last_result == PRESS_DRIVER);
  run(&m, 30);
  CHECK(m.out.channel_mask == 0u);
}

static void test_faults(void) {
  struct sim m;
  // A channel that does not close: read-back fault, the line is released
  sim_init(&m);
  start_host(&m, CMD_FLAG_INLINE);
  m.broken[BTN_SET] = true;
  press(&m, BTN_SET, 500);
  run(&m, SETTLE_MS + READBACK_FAIL_MS + 3u);
  CHECK(m.st.line[0].fault == FAULT_READBACK);
  CHECK(m.out.channel_mask == 0u && !m.out.relay);
  CHECK(m.st.last_result == PRESS_FAULT);
  press(&m, BTN_RES, 100);
  CHECK(m.st.last_result == PRESS_FAULT);
  // The two lines are in tap mode now. The other line still accepts a press.
  run(&m, 100);
  press(&m, BTN_MAIN, 100);
  CHECK(m.st.last_result == PRESS_OK);
  run(&m, 300);
  CHECK(!m.out.relay && !m.out.idle && m.st.line[1].fault == FAULT_NONE);
  // Clear the fault
  m.broken[BTN_SET] = false;
  m.flags |= CMD_FLAG_CLEAR_FAULT;
  run(&m, 100);
  m.flags &= (uint8_t)~CMD_FLAG_CLEAR_FAULT;
  run(&m, 200);
  CHECK(m.st.line[0].fault == FAULT_NONE && m.out.relay);

  // A channel that stays closed in in-line mode
  sim_init(&m);
  start_host(&m, CMD_FLAG_INLINE);
  m.stuck[BTN_RES] = true;
  run(&m, STUCK_FAIL_MS + 3u);
  CHECK(m.st.line[0].fault == FAULT_STUCK && !m.out.relay);

  // In-line mode without a wheel: open-circuit fault, back to bypass
  sim_init(&m);
  m.wheel_ohm[1] = R_OPEN;
  start_host(&m, CMD_FLAG_INLINE);
  CHECK(!m.out.relay); // EyeSight saw an open line in tap mode: the relay did not close
  sim_init(&m);
  start_host(&m, CMD_FLAG_INLINE);
  m.wheel_ohm[1] = R_OPEN; // the wheel connector comes off
  run(&m, WHEEL_DEBOUNCE_MS + WHEEL_OPEN_FAIL_MS + 3u);
  CHECK(m.st.line[1].fault == FAULT_WHEEL_OPEN && !m.out.relay);

  // The relay does not close while the driver holds a button
  sim_init(&m);
  m.wheel_ohm[0] = 1470.0;
  start_host(&m, CMD_FLAG_INLINE);
  CHECK(!m.out.relay);
  m.wheel_ohm[0] = 4020.0;
  run(&m, 50);
  CHECK(m.out.relay);
}

static void test_relay_and_idle(void) {
  // The idle resistors come on IDLE_DELAY_MS after the relay and go off together with it
  struct sim m;
  sim_init(&m);
  m.flags = CMD_FLAG_INLINE;
  m.host_on = true;
  while (m.now < 1000u && !m.out.relay) {
    CHECK(!m.out.idle);
    run(&m, 1);
  }
  uint32_t t0 = m.now;
  CHECK(!m.out.idle);
  while (m.now - t0 < 100u && !m.out.idle) {
    run(&m, 1);
  }
  CHECK(m.now - t0 == IDLE_DELAY_MS);
  run(&m, 100);
  m.flags = 0;
  while (m.now - t0 < 1000u && m.out.relay) {
    run(&m, 1);
  }
  CHECK(!m.out.relay && !m.out.idle);

  // The relay needs a quiet line on both lines
  sim_init(&m);
  m.wheel_ohm[1] = 680.0;
  start_host(&m, CMD_FLAG_INLINE);
  CHECK(!m.out.relay && !m.out.idle);
  m.wheel_ohm[1] = 4020.0;
  run(&m, 50);
  CHECK(m.out.relay && m.out.idle);

  for (int line = 0; line < LINE_COUNT; line++) {
    // An idle MOSFET that does not close: EyeSight sees an open line in in-line mode
    sim_init(&m);
    m.idle_broken[line] = true;
    m.flags = CMD_FLAG_INLINE;
    m.host_on = true;
    run(&m, 300);
    CHECK(m.st.line[line].fault == FAULT_STUCK && !m.out.relay && !m.out.idle);

    // An idle MOSFET that stays closed: no in-line mode and no press, then a fault
    sim_init(&m);
    m.idle_stuck[line] = true;
    start_host(&m, CMD_FLAG_INLINE);
    CHECK(!m.out.relay && m.st.line[line].fault == FAULT_NONE);
    press(&m, line == 0 ? BTN_RES : BTN_MAIN, 100);
    CHECK(m.st.last_result == PRESS_DRIVER);
    run(&m, IDLE_STUCK_FAIL_MS);
    CHECK(m.st.line[line].fault == FAULT_STUCK);
    CHECK(m.st.line[1 - line].fault == FAULT_NONE);
  }

  // The relay does not operate, or in-line mode with a tap harness: the wheel and the idle resistors are
  // parallel for a short time (1.9 V). Back to tap mode with a fault
  for (int tap = 0; tap < 2; tap++) {
    sim_init(&m);
    m.relay_stuck_off = tap == 0;
    m.tap_harness = tap == 1;
    m.flags = CMD_FLAG_INLINE;
    m.host_on = true;
    uint32_t parallel_ms = 0;
    for (int i = 0; i < 300; i++) {
      run(&m, 1);
      parallel_ms += m.v_es[0] < 2.2 ? 1u : 0u;
    }
    CHECK(m.st.line[0].fault == FAULT_WHEEL_OPEN && !m.out.relay && !m.out.idle);
    CHECK(parallel_ms > 0u && parallel_ms <= SETTLE_MS + WHEEL_DEBOUNCE_MS);
  }

  // A driver who holds RES for 10 s does not cause a fault
  sim_init(&m);
  start_host(&m, 0);
  m.wheel_ohm[0] = 1470.0;
  run(&m, 10000);
  m.wheel_ohm[0] = 4020.0;
  run(&m, 100);
  CHECK(m.st.line[0].fault == FAULT_NONE);

  // Bit 1 of the flags (CRM relay of Rev 2.3) has no function
  sim_init(&m);
  start_host(&m, 0x02u);
  CHECK(!m.out.relay && !m.out.idle);
}

static void test_adc_timeout(void) {
  // In-line mode and no ADC result for the wheel input: fault, back to bypass
  struct sim m;
  sim_init(&m);
  start_host(&m, CMD_FLAG_INLINE);
  CHECK(m.out.relay);
  for (uint32_t i = 0; i < 40u; i++) {
    m.now++;
    if (m.now % 50u == 0u) {
      struct can_frame f = command(&m, BTN_NONE, 0);
      logic_command(&m.st, &f, m.now);
    }
    struct logic_inputs in = {.now_ms = m.now};
    plant(&m, &in);
    in.adc_wheel[0] = 0xFFFFu;
    logic_step(&m.st, &in, &m.out);
  }
  CHECK(m.st.line[0].fault == FAULT_WHEEL_OPEN && !m.out.relay);
  // No ADC result for the EyeSight monitor: fault in in-line mode, no press in tap mode
  sim_init(&m);
  start_host(&m, CMD_FLAG_INLINE);
  for (uint32_t i = 0; i < 100u; i++) {
    m.now++;
    if (m.now % 50u == 0u) {
      struct can_frame f = command(&m, BTN_NONE, 0);
      logic_command(&m.st, &f, m.now);
    }
    struct logic_inputs in = {.now_ms = m.now};
    plant(&m, &in);
    in.adc_es[0] = 0xFFFFu;
    logic_step(&m.st, &in, &m.out);
  }
  CHECK(m.st.line[0].fault != FAULT_NONE && !m.out.relay);
  press(&m, BTN_RES, 100);
  CHECK(m.st.last_result != PRESS_OK);
}

// Tap mode: each combination of a simulated button and a wheel button on the same line.
// Result: the press is stopped (driver priority), or EyeSight sees a voltage that is in the
// service manual window of the simulated button. A voltage between two windows must not stay.
static void test_tap_driver_combinations(void) {
  static const double window[BTN_COUNT][2] = {{0, 0}, {1.6, 1.8}, {0.5, 0.6}, {1.1, 1.2}, {0.0, 0.1}, {0.0, 0.1}, {1.1, 1.2}};
  static const double wheel_ohm[] = {1470.0, 680.0, 250.0, 0.5};
  int stopped = 0;
  int masked = 0;
  for (int b = BTN_RES; b < BTN_COUNT; b++) {
    for (unsigned w = 0; w < 4; w++) {
      struct sim m;
      sim_init(&m);
      start_host(&m, 0);
      int line = (int)logic_button_line((enum button)b);
      press(&m, (enum button)b, 1000);
      run(&m, 100);
      m.wheel_ohm[line] = wheel_ohm[w];
      run(&m, READBACK_FAIL_MS + 3u);
      bool is_stopped = m.out.channel_mask == 0u && m.st.last_result == PRESS_DRIVER;
      bool in_window = m.v_es[line] >= window[b][0] && m.v_es[line] <= window[b][1];
      CHECK(m.st.line[line].fault == FAULT_NONE);
      CHECK(is_stopped || (m.out.channel_mask == mask_of((enum button)b) && in_window));
      stopped += is_stopped ? 1 : 0;
      masked += is_stopped ? 0 : 1;
      // The masked cases are only: a simulated short (DIST- or MAIN), and SET with wheel RES
      if (!is_stopped) {
        CHECK(b == BTN_DIST_DN || b == BTN_MAIN || (b == BTN_SET && wheel_ohm[w] == 1470.0));
      }
    }
  }
  CHECK(stopped == 15 && masked == 9);
}

static void test_status_frame(void) {
  struct sim m;
  sim_init(&m);
  start_host(&m, CMD_FLAG_INLINE);
  int frames = 0;
  for (int i = 0; i < 200; i++) {
    run(&m, 1);
    if (m.out.status_valid) {
      frames++;
      const struct can_frame *f = &m.out.status;
      CHECK(f->id == CAN_ID_STATUS && f->dlc == 8u);
      CHECK(protocol_crc8(f->id, f->data, 7) == f->data[7]);
      CHECK((f->data[0] & 0x47u) == 0x47u); // K1 on, idle resistors on, link alive, crystal clock
      double v = f->data[2] * 16.0 * 2.0 * 3.3 / 4095.0;
      CHECK(v >= 2.2 && v <= 2.4);
      CHECK((f->data[4] & 0xFu) == LVL_IDLE && (f->data[4] >> 4) == LVL_IDLE);
    }
  }
  CHECK(frames == 4);
}

int main(void) {
  test_crc_and_timing();
  test_levels();
  test_no_host_no_output();
  test_tap_press_each_button();
  test_press_rules();
  test_first_frame_starts_no_press();
  test_link_loss();
  test_inline_copy();
  test_driver_priority();
  test_faults();
  test_relay_and_idle();
  test_adc_timeout();
  test_tap_driver_combinations();
  test_status_frame();
  printf("%d checks, %d failures\n", g_checks, g_failures);
  return g_failures == 0 ? 0 : 1;
}