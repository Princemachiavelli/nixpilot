// Hardware layer of the cruise switch interposer (STM32G0B1RBT6, board Rev 2.4).
#ifndef HAL_H
#define HAL_H

#include <stdbool.h>
#include <stdint.h>

struct can_frame {
  uint16_t id; // 11-bit identifier
  uint8_t dlc;
  uint8_t data[8];
};

void hal_init(bool can_tx_enable);
uint32_t hal_millis(void);
void hal_watchdog_feed(void);
bool hal_reset_was_watchdog(void);
bool hal_clock_is_hse(void);

// outputs: bit mask of MOSFET channels (bit 0 = RES ... bit 5 = LKAS), relay and idle resistors, LEDs
void hal_set_channels(uint8_t mask);
void hal_set_relay(bool relay, bool idle);
void hal_set_leds(bool stat, bool can);

// ADC: 12-bit code, or 0xFFFF after a conversion timeout
uint16_t hal_adc_read(uint8_t channel);

// Call this each ms. After bus-off the CAN controller stops: start it again after 100 ms.
void hal_can_recover(uint32_t now_ms);
bool hal_can_receive(struct can_frame *frame);
bool hal_can_send(const struct can_frame *frame);

#endif
