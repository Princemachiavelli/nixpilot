#include "logic.h"

static const uint8_t BUTTON_LINE[BTN_COUNT] = {
    [BTN_NONE] = LINE_CRP,   [BTN_RES] = LINE_CRP,  [BTN_SET] = LINE_CRP, [BTN_DIST_UP] = LINE_CRP,
    [BTN_DIST_DN] = LINE_CRP, [BTN_MAIN] = LINE_CRM, [BTN_LKAS] = LINE_CRM,
};

static const uint8_t BUTTON_LEVEL[BTN_COUNT] = {
    [BTN_NONE] = LVL_IDLE,     [BTN_RES] = LVL_1470,   [BTN_SET] = LVL_250, [BTN_DIST_UP] = LVL_680,
    [BTN_DIST_DN] = LVL_SHORT, [BTN_MAIN] = LVL_SHORT, [BTN_LKAS] = LVL_680,
};

enum line_id logic_button_line(enum button b) { return (enum line_id)BUTTON_LINE[b]; }
enum level logic_button_level(enum button b) { return (enum level)BUTTON_LEVEL[b]; }

// The wheel button that gives this resistance level on this line
static enum button button_from_level(enum line_id line, enum level lvl) {
  for (uint8_t b = BTN_RES; b < BTN_COUNT; b++) {
    if (BUTTON_LINE[b] == (uint8_t)line && BUTTON_LEVEL[b] == (uint8_t)lvl) {
      return (enum button)b;
    }
  }
  return BTN_NONE;
}

enum level logic_level_from_es_code(uint16_t code) {
  if (code > 4095u) {
    return LVL_UNKNOWN; // conversion timeout
  }
  if (code <= ES_CODE(ES_MV_SHORT_MAX)) {
    return LVL_SHORT;
  }
  if (code <= ES_CODE(ES_MV_250_MAX)) {
    return LVL_250;
  }
  if (code <= ES_CODE(ES_MV_680_MAX)) {
    return LVL_680;
  }
  if (code <= ES_CODE(ES_MV_1470_MAX)) {
    return LVL_1470;
  }
  if (code <= ES_CODE(ES_MV_IDLE_MAX)) {
    return LVL_IDLE;
  }
  return LVL_OPEN;
}

enum level logic_level_from_wheel_code(uint16_t code) {
  if (code > 4095u) {
    return LVL_UNKNOWN;
  }
  if (code <= WHEEL_CODE_SHORT_MAX) {
    return LVL_SHORT;
  }
  if (code <= WHEEL_CODE_250_MAX) {
    return LVL_250;
  }
  if (code <= WHEEL_CODE_680_MAX) {
    return LVL_680;
  }
  if (code <= WHEEL_CODE_1470_MAX) {
    return LVL_1470;
  }
  if (code <= WHEEL_CODE_IDLE_MAX) {
    return LVL_IDLE;
  }
  return LVL_OPEN;
}

int logic_readback_compare(uint16_t es_code, enum level expected) {
  // Service manual windows (mV) for LVL_SHORT, LVL_250, LVL_680, LVL_1470, LVL_IDLE
  static const uint16_t window_mv[5][2] = {{0u, 100u}, {500u, 600u}, {1100u, 1200u}, {1600u, 1800u}, {2200u, 2400u}};
  if (es_code > 4095u || (uint8_t)expected > (uint8_t)LVL_IDLE) {
    return 1;
  }
  uint32_t mv = ((uint32_t)es_code * 6600u) / 4095u;
  uint32_t lo = window_mv[expected][0];
  uint32_t hi = window_mv[expected][1] + READBACK_MARGIN_MV;
  lo = lo > READBACK_MARGIN_MV ? lo - READBACK_MARGIN_MV : 0u;
  if (mv < lo) {
    return -1;
  }
  return mv > hi ? 1 : 0;
}

void logic_init(struct logic_state *s) {
  *s = (struct logic_state){0};
  for (uint8_t i = 0u; i < LINE_COUNT; i++) {
    s->line[i].wheel_level = LVL_UNKNOWN;
    s->line[i].wheel_candidate = LVL_UNKNOWN;
    s->line[i].es_level = LVL_UNKNOWN;
  }
}

static bool link_alive(const struct logic_state *s, uint32_t now) {
  return s->link_seen && (uint32_t)(now - s->link_ms) < LINK_TIMEOUT_MS;
}

static void driver_activity(struct line_state *l, uint32_t now) {
  l->driver_seen = true;
  l->driver_ms = now;
}

static bool holdoff_active(const struct line_state *l, uint32_t now) {
  return l->driver_seen && (uint32_t)(now - l->driver_ms) < DRIVER_HOLDOFF_MS;
}

static void set_drive(struct line_state *l, enum button b, bool is_driver, uint16_t time_ms,
                      uint32_t now) {
  l->drive = b;
  l->drive_is_driver = is_driver;
  l->drive_start_ms = now;
  l->drive_time_ms = time_ms;
  l->change_ms = now;
  l->mismatch = false;
}

static void set_relay(struct logic_state *s, bool on, uint32_t now) {
  s->relay_on = on;
  s->relay_ms = now;
  for (uint8_t i = 0u; i < LINE_COUNT; i++) {
    struct line_state *l = &s->line[i];
    if (!on && l->drive != BTN_NONE && l->drive_is_driver) {
      // The wheel is connected directly again. A copy of a wheel button is not necessary.
      set_drive(l, BTN_NONE, false, 0u, now);
    }
    l->change_ms = now;
    l->mismatch = false;
    l->low = false;
    l->wheel_level = LVL_UNKNOWN;
    l->wheel_candidate = LVL_UNKNOWN;
    l->wheel_candidate_ms = now;
  }
}

static bool settled(const struct line_state *l, uint32_t now) {
  return (uint32_t)(now - l->change_ms) >= SETTLE_MS;
}

static enum press_result try_press(struct logic_state *s, enum button b, uint16_t time_ms,
                                   uint32_t now) {
  if (b == BTN_NONE || b >= BTN_COUNT) {
    return PRESS_BAD_ARG;
  }
  for (uint8_t i = 0u; i < LINE_COUNT; i++) {
    if (s->line[i].drive != BTN_NONE && !s->line[i].drive_is_driver) {
      return PRESS_BUSY; // one host press at a time
    }
  }
  struct line_state *l = &s->line[BUTTON_LINE[b]];
  if (l->fault != FAULT_NONE) {
    return PRESS_FAULT;
  }
  if (l->drive != BTN_NONE || holdoff_active(l, now)) {
    return PRESS_DRIVER;
  }
  if ((uint32_t)(now - l->change_ms) < PRESS_GAP_MS) {
    return PRESS_COOLDOWN;
  }
  if (l->es_level != LVL_IDLE || (s->relay_on && l->wheel_level != LVL_IDLE)) {
    return PRESS_NOT_IDLE;
  }
  if (time_ms < PRESS_MIN_MS) {
    time_ms = PRESS_MIN_MS;
  }
  if (time_ms > PRESS_MAX_MS) {
    time_ms = PRESS_MAX_MS;
  }
  set_drive(l, b, false, time_ms, now);
  return PRESS_OK;
}

void logic_command(struct logic_state *s, const struct can_frame *frame, uint32_t now_ms) {
  if (frame->id != CAN_ID_COMMAND || frame->dlc != 8u || frame->data[5] != CMD_MAGIC) {
    return;
  }
  if (protocol_crc8(frame->id, frame->data, 7u) != frame->data[7]) {
    return;
  }
  uint8_t counter = frame->data[6];
  if (counter > 15u) {
    return;
  }
  bool alive = link_alive(s, now_ms);
  if (alive && s->counter_valid && counter == s->last_counter) {
    return; // a repeated frame is not a sign of a live host
  }
  if (!alive) {
    s->seq_valid = false; // the first frame of a new link cannot start a press
    s->flags = 0u;
  }
  s->last_counter = counter;
  s->counter_valid = true;
  s->link_seen = true;
  s->link_ms = now_ms;

  uint8_t flags = frame->data[0];
  if ((flags & CMD_FLAG_CLEAR_FAULT) != 0u && (s->flags & CMD_FLAG_CLEAR_FAULT) == 0u) {
    for (uint8_t i = 0u; i < LINE_COUNT; i++) {
      s->line[i].fault = FAULT_NONE;
      s->line[i].mismatch = false;
    }
  }
  s->flags = flags;

  uint8_t seq = frame->data[2];
  if (s->seq_valid && seq != s->last_seq && frame->data[1] != BTN_NONE) {
    uint16_t time_ms = (uint16_t)(frame->data[3] | ((uint16_t)frame->data[4] << 8));
    s->last_result = try_press(s, (enum button)frame->data[1], time_ms, now_ms);
  }
  s->last_seq = seq;
  s->seq_valid = true;
}

// Measure the line and stop a host press at the end of its time, or when the link is lost.
static void line_measure(struct line_state *l, uint16_t es_code, bool alive, uint32_t now) {
  l->es_code = es_code;
  l->es_level = logic_level_from_es_code(es_code);
  if (l->drive != BTN_NONE && !l->drive_is_driver) {
    if (!alive || (uint32_t)(now - l->drive_start_ms) >= l->drive_time_ms) {
      set_drive(l, BTN_NONE, false, 0u, now);
    }
  }
}

// Relay. On: only when the two lines are quiet. Off: immediately.
static void relay_step(struct logic_state *s, bool alive, uint32_t now) {
  bool want = alive && (s->flags & CMD_FLAG_INLINE) != 0u;
  bool quiet = true;
  for (uint8_t i = 0u; i < LINE_COUNT; i++) {
    const struct line_state *l = &s->line[i];
    want = want && l->fault == FAULT_NONE;
    quiet = quiet && l->drive == BTN_NONE && settled(l, now) && l->es_level == LVL_IDLE;
  }
  if (want != s->relay_on && (quiet || !want)) {
    set_relay(s, want, now);
  }
}

static void line_step(struct logic_state *s, enum line_id id, const struct logic_inputs *in) {
  struct line_state *l = &s->line[id];
  uint32_t now = in->now_ms;

  // 1. Wheel sense (only in in-line mode), with debounce.
  if (s->relay_on && settled(l, now)) {
    enum level lvl = logic_level_from_wheel_code(in->adc_wheel[id]);
    if (lvl != l->wheel_candidate) {
      l->wheel_candidate = lvl;
      l->wheel_candidate_ms = now;
    } else if ((uint32_t)(now - l->wheel_candidate_ms) >= WHEEL_DEBOUNCE_MS) {
      if (lvl == LVL_UNKNOWN || (lvl == LVL_OPEN && l->wheel_level == LVL_UNKNOWN)) {
        // No ADC result: the firmware cannot see the wheel buttons. Go back to bypass.
        // Or the wheel was open from the start of in-line mode: the relay did not operate, or the board
        // has a tap harness. The wheel is then parallel to the idle resistors (2 kOhm, near RES).
        l->fault = FAULT_WHEEL_OPEN;
      }
      l->wheel_level = lvl;
    }
  } else if (!s->relay_on) {
    l->wheel_level = LVL_UNKNOWN;
  }

  // 2. In-line mode: copy the wheel button to EyeSight. The driver has priority.
  if (s->relay_on && l->wheel_level != LVL_UNKNOWN) {
    if ((l->wheel_level == LVL_OPEN) &&
        (uint32_t)(now - l->wheel_candidate_ms) >= WHEEL_OPEN_FAIL_MS) {
      l->fault = FAULT_WHEEL_OPEN;
    }
    enum button want = button_from_level(id, l->wheel_level);
    if (l->wheel_level != LVL_IDLE && l->wheel_level != LVL_OPEN) {
      driver_activity(l, now);
    }
    if (want != BTN_NONE) {
      if (l->drive != want || !l->drive_is_driver) {
        if (l->drive != BTN_NONE && !l->drive_is_driver) {
          s->last_result = PRESS_DRIVER;
        }
        set_drive(l, want, true, 0u, now);
      }
    } else if (l->drive != BTN_NONE && l->drive_is_driver) {
      set_drive(l, BTN_NONE, false, 0u, now);
    }
  }

  // 3. Tap mode: a level that is not idle while no channel is closed is a wheel button.
  if (!s->relay_on && l->drive == BTN_NONE && settled(l, now) && l->es_level != LVL_IDLE) {
    driver_activity(l, now);
  }
  // An idle MOSFET that stays closed gives 2 kOhm: approx. 1.9 V, the level of RES.
  bool low = !s->relay_on && l->drive == BTN_NONE && l->es_level == LVL_1470;
  if (low && !l->low) {
    l->low_ms = now;
  }
  l->low = low;
  if (low && (uint32_t)(now - l->low_ms) >= IDLE_STUCK_FAIL_MS) {
    l->fault = FAULT_STUCK;
  }

  // 4. Read-back of the EyeSight line.
  bool bad = false;
  int compare = 0;
  if (l->drive != BTN_NONE) {
    compare = logic_readback_compare(l->es_code, (enum level)BUTTON_LEVEL[l->drive]);
    bad = settled(l, now) && compare != 0;
  } else if (s->relay_on) {
    bad = settled(l, now) && l->wheel_level == LVL_IDLE && l->es_level != LVL_IDLE;
  }
  if (!bad) {
    l->mismatch = false;
  } else if (!l->mismatch) {
    l->mismatch = true;
    l->mismatch_ms = now;
  } else if (l->drive != BTN_NONE) {
    if ((uint32_t)(now - l->mismatch_ms) >= READBACK_FAIL_MS) {
      if (!s->relay_on && !l->drive_is_driver && compare < 0) {
        // Tap mode: the driver pushed a button at the same time. Stop the simulated press.
        s->last_result = PRESS_DRIVER;
        driver_activity(l, now);
        set_drive(l, BTN_NONE, false, 0u, now);
      } else {
        l->fault = FAULT_READBACK;
      }
    }
  } else if ((uint32_t)(now - l->mismatch_ms) >= STUCK_FAIL_MS) {
    l->fault = FAULT_STUCK;
  }

  // 5. A fault releases the line. logic_step sets the relay off.
  if (l->fault != FAULT_NONE && l->drive != BTN_NONE) {
    if (!l->drive_is_driver) {
      s->last_result = PRESS_FAULT;
    }
    set_drive(l, BTN_NONE, false, 0u, now);
  }
}

void logic_step(struct logic_state *s, const struct logic_inputs *in, struct logic_outputs *out) {
  uint32_t now = in->now_ms;
  bool alive = link_alive(s, now);
  if (!alive) {
    s->link_seen = false;
    s->counter_valid = false;
    s->seq_valid = false;
    s->flags = 0u;
  }
  bool fault = false;
  bool driver = false;
  out->channel_mask = 0u;
  for (uint8_t i = 0u; i < LINE_COUNT; i++) {
    line_measure(&s->line[i], in->adc_es[i], alive, now);
  }
  relay_step(s, alive, now);
  for (uint8_t i = 0u; i < LINE_COUNT; i++) {
    line_step(s, (enum line_id)i, in);
    fault = fault || s->line[i].fault != FAULT_NONE;
  }
  if (fault && s->relay_on) {
    set_relay(s, false, now); // the wheel is connected directly, on the two lines
  }
  s->idle_on = s->relay_on && (uint32_t)(now - s->relay_ms) >= IDLE_DELAY_MS;
  out->relay = s->relay_on;
  out->idle = s->idle_on;
  for (uint8_t i = 0u; i < LINE_COUNT; i++) {
    const struct line_state *l = &s->line[i];
    if (l->drive != BTN_NONE) {
      out->channel_mask |= (uint8_t)(1u << ((uint8_t)l->drive - 1u));
    }
    driver = driver || holdoff_active(l, now);
  }
  out->led_can = alive;
  out->led_stat = ((now / (fault ? 100u : 500u)) & 1u) != 0u;

  out->status_valid = false;
  if ((uint32_t)(now - s->status_ms) >= STATUS_PERIOD_MS) {
    s->status_ms = now;
    const struct line_state *p = &s->line[LINE_CRP];
    const struct line_state *m = &s->line[LINE_CRM];
    struct can_frame *f = &out->status;
    f->id = CAN_ID_STATUS;
    f->dlc = 8u;
    f->data[0] = (uint8_t)((s->relay_on ? 0x01u : 0u) | (s->idle_on ? 0x02u : 0u) |
                           (alive ? 0x04u : 0u) | (driver ? 0x08u : 0u) | (fault ? 0x10u : 0u) |
                           (in->reset_was_watchdog ? 0x20u : 0u) | (in->clock_is_hse ? 0x40u : 0u));
    f->data[1] = (uint8_t)((uint8_t)p->drive | ((uint8_t)m->drive << 4));
    f->data[2] = (uint8_t)(p->es_code > 4095u ? 0xFFu : (p->es_code >> 4));
    f->data[3] = (uint8_t)(m->es_code > 4095u ? 0xFFu : (m->es_code >> 4));
    f->data[4] = (uint8_t)(((uint8_t)p->wheel_level & 0xFu) | (((uint8_t)m->wheel_level & 0xFu) << 4));
    f->data[5] = (uint8_t)(((uint8_t)s->last_result & 0xFu) | ((uint8_t)p->fault << 4) |
                           ((uint8_t)m->fault << 6));
    f->data[6] = (uint8_t)((s->last_seq & 0xFu) | ((s->status_counter & 0xFu) << 4));
    s->status_counter = (uint8_t)((s->status_counter + 1u) & 0xFu);
    f->data[7] = protocol_crc8(f->id, f->data, 7u);
    out->status_valid = true;
  }
}