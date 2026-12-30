// CAN protocol of the cruise switch interposer (classic CAN, 500 kbit/s, standard IDs).
//
// Command frame (host -> interposer), ID 0x6E0, 8 bytes, at intervals of 100 ms or less:
//   byte 0  flags: bit 0 = in-line mode for CR+ (relay K1), bit 1 = in-line mode for CRM (K2),
//           bit 7 = clear the latched faults
//   byte 1  button: 0 none, 1 RES, 2 SET, 3 DIST_UP, 4 DIST_DN, 5 MAIN, 6 LKAS
//   byte 2  press sequence number: a press starts when this value changes and byte 1 is not 0
//   byte 3  press time in ms, low byte   (40..1200)
//   byte 4  press time in ms, high byte
//   byte 5  0xA5
//   byte 6  rolling counter 0..15 (must be different from the counter of the frame before)
//   byte 7  CRC-8 (SAE J1850: polynomial 0x1D, start 0xFF, final XOR 0xFF) of the two ID bytes
//           (low, high) and bytes 0..6
//
// Status frame (interposer -> host), ID 0x6E1, 8 bytes, each 50 ms. Only a firmware that is
// built with CAN_TX_ENABLE=1 sends it. The default firmware does not transmit.
//   byte 0  bit 0 relay K1 on, bit 1 relay K2 on, bit 2 command link alive, bit 3 driver press
//           or hold-off, bit 4 fault latched, bit 5 last reset was the watchdog, bit 6 crystal
//           clock in use
//   byte 1  low nibble: button that is simulated on CR+, high nibble: button on CRM
//   byte 2  ADC code of the ES_CR+ monitor >> 4     (EyeSight voltage = code * 16 * 2 * 3.3 / 4095)
//   byte 3  ADC code of the ES_CRM monitor >> 4
//   byte 4  low nibble: wheel level on CR+, high nibble: wheel level on CRM (enum level,
//           0xF = not measured because the relay is off)
//   byte 5  bits 0..3 result of the last press command (enum press_result),
//           bits 4..5 fault of CR+, bits 6..7 fault of CRM (enum fault)
//   byte 6  bits 0..3 low bits of the last press sequence number, bits 4..7 rolling counter
//   byte 7  CRC-8 as above
#ifndef PROTOCOL_H
#define PROTOCOL_H

#include <stdint.h>

#define CAN_ID_COMMAND 0x6E0u
#define CAN_ID_STATUS 0x6E1u
#define CMD_MAGIC 0xA5u
#define CMD_FLAG_INLINE_CRP 0x01u
#define CMD_FLAG_INLINE_CRM 0x02u
#define CMD_FLAG_CLEAR_FAULT 0x80u

enum button { BTN_NONE = 0, BTN_RES, BTN_SET, BTN_DIST_UP, BTN_DIST_DN, BTN_MAIN, BTN_LKAS, BTN_COUNT };

// Resistance level of a switch line. The two lines use the same ladder values.
enum level {
  LVL_SHORT = 0, // less than 1 Ohm: DIST_DN (CR+), MAIN (CRM)
  LVL_250,       // SET (CR+)
  LVL_680,       // DIST_UP (CR+), LKAS (CRM)
  LVL_1470,      // RES (CR+)
  LVL_IDLE,      // 4.02 kOhm
  LVL_OPEN,      // open circuit
  LVL_UNKNOWN = 0xF
};

enum press_result {
  PRESS_NONE = 0,
  PRESS_OK,
  PRESS_BAD_ARG,
  PRESS_BUSY,
  PRESS_COOLDOWN,
  PRESS_DRIVER, // the driver operates a button, or the hold-off time is not over
  PRESS_FAULT,
  PRESS_NOT_IDLE
};

enum fault { FAULT_NONE = 0, FAULT_WHEEL_OPEN, FAULT_READBACK, FAULT_STUCK };

uint8_t protocol_crc8(uint16_t id, const uint8_t *data, uint8_t len);

#endif
