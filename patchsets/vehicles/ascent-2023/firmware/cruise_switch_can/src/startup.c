// Vector table and reset code for the STM32G0B1 (Cortex-M0+).
#include <stdint.h>

extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss;
int main(void);
void SysTick_Handler(void);

void Reset_Handler(void) {
  uint32_t *src = &_sidata;
  for (uint32_t *dst = &_sdata; dst < &_edata;) {
    *dst++ = *src++;
  }
  for (uint32_t *dst = &_sbss; dst < &_ebss;) {
    *dst++ = 0u;
  }
  (void)main();
  for (;;) {
    // main does not return. If it does, the watchdog resets the MCU.
  }
}

// An unexpected exception or interrupt: stop here and let the watchdog reset the MCU.
// The reset releases all outputs.
void Default_Handler(void) {
  for (;;) {
  }
}

__attribute__((section(".isr_vector"), used)) static void (*const g_vectors[16 + 32])(void) = {
    (void (*)(void))(&_estack),
    Reset_Handler,
    Default_Handler, // NMI
    Default_Handler, // HardFault
    0, 0, 0, 0, 0, 0, 0,
    Default_Handler, // SVCall
    0, 0,
    Default_Handler, // PendSV
    SysTick_Handler,
    Default_Handler, Default_Handler, Default_Handler, Default_Handler, Default_Handler, Default_Handler,
    Default_Handler, Default_Handler, Default_Handler, Default_Handler, Default_Handler, Default_Handler,
    Default_Handler, Default_Handler, Default_Handler, Default_Handler, Default_Handler, Default_Handler,
    Default_Handler, Default_Handler, Default_Handler, Default_Handler, Default_Handler, Default_Handler,
    Default_Handler, Default_Handler, Default_Handler, Default_Handler, Default_Handler, Default_Handler,
    Default_Handler, Default_Handler,
};

// The compiler can generate calls to these functions (structure copy and clear).
void *memset(void *dst, int value, unsigned int count) {
  unsigned char *d = dst;
  while (count-- > 0u) {
    *d++ = (unsigned char)value;
  }
  return dst;
}

void *memcpy(void *dst, const void *src, unsigned int count) {
  unsigned char *d = dst;
  const unsigned char *s = src;
  while (count-- > 0u) {
    *d++ = *s++;
  }
  return dst;
}
