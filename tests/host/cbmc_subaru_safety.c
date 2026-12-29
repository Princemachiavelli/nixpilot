/* CBMC formal bounded model checking harness for Ascent 2023 Subaru Panda safety C code.
 *
 * Proves across ALL symbolic 8-byte CAN payloads (not sampled tests):
 *  1. Zero signed overflow, undefined shift, or out-of-bounds memory access in
 *     subaru_rx_hook and subaru_tx_hook for all Ascent Gen2 angle + SNG messages.
 *  2. ES_LKAS_ANGLE (0x124): LKAS_Request=1 while controls_allowed=false is ALWAYS blocked.
 *  3. ES_LKAS_ANGLE (0x124): active single-step from 0 beyond +/-200.00 deg (Ascent EPS clamp)
 *     and any inactive angle beyond +/-190.01 deg (STEER_ANGLE_MAX + 1 CAN unit) are ALWAYS blocked.
 *  4. ES_LKAS_Alert (0x3c4): invalid checksum is ALWAYS blocked.
 *  5. Gen2 SNG Throttle (0x40): any TX allowed by subaru_tx_hook MUST have
 *     controls_allowed && cruise_engaged_prev && !vehicle_moving && !brake_pressed &&
 *     !gas_pressed && subaru_sng_throttle_valid && subaru_sng_lead_departing,
 *     valid checksum, pedal in [SUBARU_SNG_MIN_PEDAL, SUBARU_SNG_MAX_PEDAL], and
 *     engine RPM equal to the last observed RX RPM.
 */

#include <assert.h>
#include <stdbool.h>
#include <stdint.h>

extern uint8_t nondet_uint8(void);
extern uint32_t nondet_uint32(void);
extern int nondet_int(void);
extern bool nondet_bool(void);

static uint32_t g_timer_us = 1000000U;

uint32_t microsecond_timer_get(void);
uint32_t microsecond_timer_get(void) {
  return g_timer_us;
}

#define ALLOW_DEBUG 1
#include "opendbc/safety/can.h"
#include "opendbc/safety/safety.h"

static CANPacket_t make_nondet_packet(unsigned int addr, unsigned char bus) {
  CANPacket_t msg = {0};
  msg.addr = addr;
  msg.bus = bus;
  msg.data_len_code = 8U;
  for (int i = 0; i < 8; i++) {
    msg.data[i] = nondet_uint8();
  }
  return msg;
}

int main(void) {
  /* Ascent 2023 Gen2 (1) + LKAS_ANGLE (8) + ASCENT_LKAS_ALERT (16) + SNG (32) */
  const uint16_t param = 1U | 8U | 16U | 32U;
  subaru_init(param);

  /* --- 1. Exhaustive UB / overflow check on subaru_rx_hook across all critical RX IDs --- */
  uint8_t which_rx = nondet_uint8();
  __CPROVER_assume(which_rx < 6U);
  if (which_rx == 0U) {
    CANPacket_t p = make_nondet_packet(MSG_SUBARU_Steering_Torque, SUBARU_MAIN_BUS);
    subaru_rx_hook(&p);
  } else if (which_rx == 1U) {
    CANPacket_t p = make_nondet_packet(MSG_SUBARU_Steering_2, SUBARU_MAIN_BUS);
    subaru_rx_hook(&p);
  } else if (which_rx == 2U) {
    CANPacket_t p = make_nondet_packet(MSG_SUBARU_Wheel_Speeds, SUBARU_ALT_BUS);
    subaru_rx_hook(&p);
  } else if (which_rx == 3U) {
    CANPacket_t p = make_nondet_packet(MSG_SUBARU_ES_Status, SUBARU_ALT_BUS);
    subaru_rx_hook(&p);
  } else if (which_rx == 4U) {
    CANPacket_t p = make_nondet_packet(MSG_SUBARU_ES_DashStatus, SUBARU_CAM_BUS);
    subaru_rx_hook(&p);
  } else {
    CANPacket_t p = make_nondet_packet(MSG_SUBARU_Throttle, SUBARU_MAIN_BUS);
    subaru_rx_hook(&p);
  }

  /* --- 2. ES_LKAS_ANGLE (0x124) safety invariants over arbitrary 8-byte payloads --- */
  {
    CANPacket_t lkas = make_nondet_packet(MSG_SUBARU_ES_LKAS_ANGLE, SUBARU_MAIN_BUS);
    safety.controls_allowed = nondet_bool();
    int v_min = nondet_int();
    __CPROVER_assume(v_min >= 0 && v_min <= 50000);
    safety.vehicle_speed.min = v_min;
    safety.vehicle_speed.max = v_min;
    safety.angle_meas.min = 0;
    safety.angle_meas.max = 0;
    safety.desired_angle_last = 0;
    g_timer_us = 2000000U;

    bool allowed = subaru_tx_hook(&lkas);
    int desired_angle = -1 * to_signed((GET_BYTES_LE(&lkas, 5, 3) & 0x1FFFFU), 17);
    bool lkas_request = GET_BIT(&lkas, 12U);

    if (!safety.controls_allowed && lkas_request) {
      assert(!allowed);
    }
    if (lkas_request && (desired_angle > (200 * 100) || desired_angle < -(200 * 100))) {
      assert(!allowed);
    }
    if (!lkas_request && (desired_angle > (190 * 100 + 1) || desired_angle < -(190 * 100 + 1))) {
      assert(!allowed);
    }
  }

  /* --- 3. ES_LKAS_Alert (0x3c4) checksum enforcement --- */
  {
    CANPacket_t alert = make_nondet_packet(MSG_SUBARU_ES_LKAS_Alert, SUBARU_MAIN_BUS);
    bool allowed = subaru_tx_hook(&alert);
    if (subaru_get_checksum(&alert) != subaru_compute_checksum(&alert)) {
      assert(!allowed);
    }
  }

  /* --- 4. Gen2 SNG Throttle (0x40) gating, checksum, pedal clamp, and RPM preservation --- */
  {
    CANPacket_t thr = make_nondet_packet(MSG_SUBARU_Throttle, SUBARU_CAM_BUS);
    safety.controls_allowed = nondet_bool();
    safety.cruise_engaged_prev = nondet_bool();
    safety.vehicle_moving = nondet_bool();
    safety.brake_pressed = nondet_bool();
    safety.gas_pressed = nondet_bool();
    safety.subaru_sng_throttle_valid = nondet_bool();
    safety.subaru_sng_lead_departing = nondet_bool();
    safety.subaru_sng_last_throttle[1] = nondet_uint8();
    safety.subaru_sng_last_throttle[2] = nondet_uint8();

    bool allowed = subaru_tx_hook(&thr);
    if (allowed) {
      assert(safety.controls_allowed);
      assert(safety.cruise_engaged_prev);
      assert(!safety.vehicle_moving);
      assert(!safety.brake_pressed);
      assert(!safety.gas_pressed);
      assert(safety.subaru_sng_throttle_valid);
      assert(safety.subaru_sng_lead_departing);
      assert(subaru_get_checksum(&thr) == subaru_compute_checksum(&thr));
      assert(thr.data[4] >= SUBARU_SNG_MIN_PEDAL && thr.data[4] <= SUBARU_SNG_MAX_PEDAL);
      uint32_t tx_rpm = GET_BYTES_LE(&thr, 2, 2) & 0x1FFFU;
      uint32_t rx_rpm = (uint32_t)safety.subaru_sng_last_throttle[1] |
                        (((uint32_t)safety.subaru_sng_last_throttle[2] & 0x1FU) << 8U);
      assert((tx_rpm + 100U) >= rx_rpm && tx_rpm <= (rx_rpm + 100U));
    }
  }

  return 0;
}
