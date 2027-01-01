// Cruise switch interposer firmware (STM32G0B1RBT6, board Rev 2.4).
#include "hal.h"
#include "logic.h"
#include "pins.h"

#ifndef CAN_TX_ENABLE
#define CAN_TX_ENABLE 1 // 0: listen only (no acknowledge, no status frame)
#endif

int main(void) {
  static struct logic_state state;
  static struct logic_outputs out;
  hal_init(CAN_TX_ENABLE != 0);
  logic_init(&state);
  uint32_t last = hal_millis();
  for (;;) {
    struct can_frame frame;
    for (uint8_t n = 0u; n < 4u && hal_can_receive(&frame); n++) {
      logic_command(&state, &frame, hal_millis());
    }
    uint32_t now = hal_millis();
    if (now == last) {
      continue;
    }
    last = now;
    // The watchdog is fed only here: the 1 ms tick and the main loop must both be alive.
    hal_watchdog_feed();
    hal_can_recover(now);
    struct logic_inputs in = {
        .now_ms = now,
        .adc_es = {hal_adc_read(ADC_CH_ES_CR_P), hal_adc_read(ADC_CH_ES_CRM)},
        .adc_wheel = {hal_adc_read(ADC_CH_WHL_CR_P), hal_adc_read(ADC_CH_WHL_CRM)},
        .reset_was_watchdog = hal_reset_was_watchdog(),
        .clock_is_hse = hal_clock_is_hse(),
    };
    logic_step(&state, &in, &out);
    hal_set_channels(out.channel_mask);
    hal_set_relay(out.relay, out.idle);
    hal_set_leds(out.led_stat, out.led_can);
    if (out.status_valid) {
      (void)hal_can_send(&out.status);
    }
  }
}
