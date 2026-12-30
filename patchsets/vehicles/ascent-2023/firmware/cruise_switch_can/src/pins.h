// Pin assignment of board Rev 2.3. tools/check_pins.py compares this file with the U10 pin
// map in hardware/cruise_switch_can/generate_board.py.
#ifndef PINS_H
#define PINS_H

// PIN(port letter, pin number, net name)
#define PIN_TABLE(PIN) \
  PIN(B, 2, CH_RES) \
  PIN(B, 0, CH_SET) \
  PIN(C, 4, CH_DIST_UP) \
  PIN(B, 1, CH_DIST_DN) \
  PIN(C, 5, CH_MAIN) \
  PIN(C, 3, CH_LKAS) \
  PIN(C, 6, RELAY_EN_CRP) \
  PIN(C, 7, RELAY_EN_CRM) \
  PIN(D, 6, LED_STAT) \
  PIN(C, 12, LED_CAN) \
  PIN(B, 5, CAN_STB) \
  PIN(B, 8, CAN_RX) \
  PIN(B, 9, CAN_TX) \
  PIN(A, 0, ADC_WHL_CRM) \
  PIN(A, 1, ADC_ES_CRM) \
  PIN(A, 4, ADC_ES_CR_P) \
  PIN(A, 5, ADC_WHL_CR_P)

// ADC channel number = port A pin number
#define ADC_CH_WHL_CRM 0u
#define ADC_CH_ES_CRM 1u
#define ADC_CH_ES_CR_P 4u
#define ADC_CH_WHL_CR_P 5u

#endif
