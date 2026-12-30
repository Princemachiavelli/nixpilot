#include "protocol.h"

uint8_t protocol_crc8(uint16_t id, const uint8_t *data, uint8_t len) {
  uint8_t crc = 0xFFu;
  for (uint8_t n = 0u; n < (uint8_t)(len + 2u); n++) {
    uint8_t byte;
    if (n == 0u) {
      byte = (uint8_t)(id & 0xFFu);
    } else if (n == 1u) {
      byte = (uint8_t)(id >> 8);
    } else {
      byte = data[n - 2u];
    }
    crc ^= byte;
    for (uint8_t bit = 0u; bit < 8u; bit++) {
      unsigned next = (unsigned)crc << 1;
      if ((crc & 0x80u) != 0u) {
        next ^= 0x1Du;
      }
      crc = (uint8_t)next;
    }
  }
  return (uint8_t)(crc ^ 0xFFu);
}
