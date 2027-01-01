// Hardware layer for the STM32G0B1RBT6 on board Rev 2.4. No vendor library.
#include "hal.h"

#include "can_timing.h"
#include "pins.h"
#include "protocol.h"
#include "stm32g0b1.h"

#define PORT_A GPIOA_BASE
#define PORT_B GPIOB_BASE
#define PORT_C GPIOC_BASE
#define PORT_D GPIOD_BASE

#define CAN_RESTART_MS 100u

struct pin {
  uint32_t port;
  uint32_t num;
};

// One constant for each net of pins.h, for example P_CH_RES
#define PIN_DEF(port_letter, number, name) static const struct pin P_##name = {PORT_##port_letter, number##u};
PIN_TABLE(PIN_DEF)
#undef PIN_DEF

enum { MODE_INPUT = 0u, MODE_OUTPUT = 1u, MODE_AF = 2u, MODE_ANALOG = 3u };

static volatile uint32_t g_millis;
static bool g_clock_is_hse;
static bool g_reset_was_watchdog;
static bool g_can_on; // false: no crystal clock, the transceiver stays in standby
static bool g_can_tx_enable;

void SysTick_Handler(void) { g_millis++; }

uint32_t hal_millis(void) { return g_millis; }

static void pin_mode(struct pin p, uint32_t mode) {
  uint32_t v = GPIO_MODER(p.port);
  v &= ~(3u << (p.num * 2u));
  v |= mode << (p.num * 2u);
  GPIO_MODER(p.port) = v;
}

static void pin_write(struct pin p, bool high) {
  GPIO_BSRR(p.port) = high ? (1u << p.num) : (1u << (p.num + 16u));
}

static void pin_af(struct pin p, uint32_t af) {
  if (p.num < 8u) {
    uint32_t v = GPIO_AFRL(p.port);
    v &= ~(0xFu << (p.num * 4u));
    GPIO_AFRL(p.port) = v | (af << (p.num * 4u));
  } else {
    uint32_t v = GPIO_AFRH(p.port);
    v &= ~(0xFu << ((p.num - 8u) * 4u));
    GPIO_AFRH(p.port) = v | (af << ((p.num - 8u) * 4u));
  }
  pin_mode(p, MODE_AF);
}

// Each wait has a limit: a missing ready flag must not stop the fail-safe functions.
static bool wait_set(volatile uint32_t *reg, uint32_t mask, uint32_t loops) {
  while (loops-- > 0u) {
    if ((*reg & mask) == mask) {
      return true;
    }
  }
  return false;
}

static bool wait_clear(volatile uint32_t *reg, uint32_t mask, uint32_t loops) {
  while (loops-- > 0u) {
    if ((*reg & mask) == 0u) {
      return true;
    }
  }
  return false;
}

// Longest wait for a ready flag: 9 cycles for each loop, 28 ms at 16 MHz. The watchdog time is 94 ms or
// more (LSI tolerance), so a flag that stays off cannot cause a reset loop.
#define READY_LOOPS 50000u

static void clock_init(void) {
  // 16 MHz crystal as the system clock. If the crystal does not start, stay on HIS16 (16 MHz,
  // approx. 1 % accuracy): the timings stay the same, but this is not sufficient for CAN. hal_init
  // then does not start CAN, because a node with a wrong bit time can disturb the vehicle bus.
  RCC_CR |= RCC_CR_HSEON;
  if (wait_set(&RCC_CR, RCC_CR_HSERDY, READY_LOOPS)) {
    RCC_CFGR = (RCC_CFGR & ~7u) | RCC_CFGR_SW_HSE;
    g_clock_is_hse = wait_set(&RCC_CFGR, RCC_CFGR_SWS_HSE, READY_LOOPS) &&
                     ((RCC_CFGR & RCC_CFGR_SWS_MASK) == RCC_CFGR_SWS_HSE);
  }
  SYST_RVR = 16000u - 1u; // 1 ms at 16 MHz
  SYST_CVR = 0u;
  SYST_CSR = 7u; // processor clock, interrupt, enable
}

static void watchdog_init(void) {
  // LSI 32 kHz / 4 = 8 kHz. Reload 800 = 100 ms.
  IWDG_KR = 0xCCCCu;
  IWDG_KR = 0x5555u;
  IWDG_PR = 0u;
  IWDG_RLR = 800u - 1u;
  (void)wait_clear(&IWDG_SR, 7u, READY_LOOPS);
  IWDG_KR = 0xAAAAu;
}

void hal_watchdog_feed(void) { IWDG_KR = 0xAAAAu; }
bool hal_reset_was_watchdog(void) { return g_reset_was_watchdog; }
bool hal_clock_is_hse(void) { return g_clock_is_hse; }

static void gpio_init(void) {
  RCC_IOPENR |= 0xFu; // ports A to D
  (void)RCC_IOPENR;
  // Output data is 0 after reset. Write 0 again, then set the output mode: no pulse on a pin.
  static const struct pin outputs[] = {
      P_CH_RES,       P_CH_SET,       P_CH_DIST_UP, P_CH_DIST_DN, P_CH_MAIN, P_CH_LKAS,
      P_RELAY_EN,     P_CH_IDLE,      P_LED_STAT,   P_LED_CAN,    P_CAN_STB,
  };
  for (uint32_t i = 0u; i < sizeof(outputs) / sizeof(outputs[0]); i++) {
    pin_write(outputs[i], false);
  }
  pin_write(P_CAN_STB, true); // transceiver in standby until the CAN controller is ready
  for (uint32_t i = 0u; i < sizeof(outputs) / sizeof(outputs[0]); i++) {
    pin_mode(outputs[i], MODE_OUTPUT);
  }
  pin_mode(P_ADC_WHL_CRM, MODE_ANALOG);
  pin_mode(P_ADC_ES_CRM, MODE_ANALOG);
  pin_mode(P_ADC_ES_CR_P, MODE_ANALOG);
  pin_mode(P_ADC_WHL_CR_P, MODE_ANALOG);
  pin_af(P_CAN_RX, 3u); // FDCAN1_RX
  pin_af(P_CAN_TX, 3u); // FDCAN1_TX
}

void hal_set_channels(uint8_t mask) {
  static const struct pin channels[6] = {
      P_CH_RES, P_CH_SET, P_CH_DIST_UP, P_CH_DIST_DN, P_CH_MAIN, P_CH_LKAS,
  };
  // Open before close: two channels of one line are never closed at the same time.
  for (uint32_t i = 0u; i < 6u; i++) {
    if ((mask & (1u << i)) == 0u) {
      pin_write(channels[i], false);
    }
  }
  for (uint32_t i = 0u; i < 6u; i++) {
    if ((mask & (1u << i)) != 0u) {
      pin_write(channels[i], true);
    }
  }
}

void hal_set_relay(bool relay, bool idle) {
  pin_write(P_RELAY_EN, relay);
  pin_write(P_CH_IDLE, idle);
}

void hal_set_leds(bool stat, bool can) {
  pin_write(P_LED_STAT, stat);
  pin_write(P_LED_CAN, can);
}

static void adc_init(void) {
  RCC_APBENR2 |= RCC_APBENR2_ADCEN;
  (void)RCC_APBENR2;
  ADC_CFGR2 = 1u << 30; // clock = PCLK / 2
  ADC_CR = ADC_CR_ADVREGEN;
  for (volatile uint32_t i = 0u; i < 2000u; i++) {
    // regulator start time (20 us minimum)
  }
  ADC_CR = ADC_CR_ADVREGEN | ADC_CR_ADCAL;
  (void)wait_clear(&ADC_CR, ADC_CR_ADCAL, READY_LOOPS);
  ADC_SMPR = 7u; // 160.5 cycles: the sources are 100 kOhm dividers with 100 nF
  ADC_ISR = ADC_ISR_ADRDY;
  ADC_CR = ADC_CR_ADVREGEN | ADC_CR_ADEN;
  (void)wait_set(&ADC_ISR, ADC_ISR_ADRDY, READY_LOOPS);
}

uint16_t hal_adc_read(uint8_t channel) {
  ADC_ISR = ADC_ISR_EOC | ADC_ISR_CCRDY;
  ADC_CHSELR = 1u << channel;
  (void)wait_set(&ADC_ISR, ADC_ISR_CCRDY, 2000u);
  ADC_CR = ADC_CR_ADVREGEN | ADC_CR_ADEN | ADC_CR_ADSTART;
  if (!wait_set(&ADC_ISR, ADC_ISR_EOC, 20000u)) {
    return 0xFFFFu;
  }
  return (uint16_t)(ADC_DR & 0xFFFu);
}

static void can_init(bool tx_enable) {
  g_can_on = true;
  g_can_tx_enable = tx_enable;
  RCC_APBENR1 |= RCC_APBENR1_FDCANEN;
  (void)RCC_APBENR1;
  FDCAN_CCCR |= FDCAN_CCCR_INIT;
  (void)wait_set(&FDCAN_CCCR, FDCAN_CCCR_INIT, READY_LOOPS);
  FDCAN_CCCR |= FDCAN_CCCR_CCE;
  // Bus monitoring mode (CAN_TX_ENABLE=0): the node sends nothing (no acknowledge bit, no
  // error frame). The default build is a normal node that sends the status frame.
  if (tx_enable) {
    FDCAN_CCCR &= ~FDCAN_CCCR_MON;
  } else {
    FDCAN_CCCR |= FDCAN_CCCR_MON;
  }
  FDCAN_NBTP = CAN_NBTP_VALUE; // 500 kbit/s, see can_timing.h
  // One standard filter (classic ID + mask) into FIFO 0. Reject all other frames.
  REG32(FDCAN_RAM_STD_FILTERS) = (2u << 30) | (1u << 27) | ((uint32_t)CAN_ID_COMMAND << 16) | 0x7FFu;
  FDCAN_RXGFC = (1u << 16) | (2u << 4) | (2u << 2) | 3u;
  FDCAN_TXBC = 0u; // TX FIFO mode
  FDCAN_CCCR &= ~FDCAN_CCCR_INIT;
  (void)wait_clear(&FDCAN_CCCR, FDCAN_CCCR_INIT, READY_LOOPS);
  pin_write(P_CAN_STB, false); // transceiver to normal mode
}

void hal_can_recover(uint32_t now_ms) {
  static bool stopped;
  static uint32_t stop_ms;
  if (!g_can_on || (FDCAN_CCCR & FDCAN_CCCR_INIT) == 0u) {
    stopped = false;
  } else if (!stopped) {
    stopped = true;
    stop_ms = now_ms;
  } else if ((uint32_t)(now_ms - stop_ms) >= CAN_RESTART_MS) {
    stopped = false;
    FDCAN_CCCR &= ~FDCAN_CCCR_INIT; // the controller then waits for 129 times 11 recessive bits
  }
}

bool hal_can_receive(struct can_frame *frame) {
  if (!g_can_on) {
    return false;
  }
  uint32_t status = FDCAN_RXF0S;
  if ((status & 0xFu) == 0u) {
    return false;
  }
  uint32_t index = (status >> 8) & 3u;
  volatile uint32_t *element = (volatile uint32_t *)(FDCAN_RAM_RXFIFO0 + index * FDCAN_ELEMENT_SIZE);
  uint32_t w0 = element[0];
  uint32_t w1 = element[1];
  uint32_t d0 = element[2];
  uint32_t d1 = element[3];
  FDCAN_RXF0A = index;
  if ((w0 & (3u << 29)) != 0u) {
    return false; // extended or remote frame
  }
  frame->id = (uint16_t)((w0 >> 18) & 0x7FFu);
  frame->dlc = (uint8_t)((w1 >> 16) & 0xFu);
  for (uint32_t i = 0u; i < 4u; i++) {
    frame->data[i] = (uint8_t)(d0 >> (8u * i));
    frame->data[i + 4u] = (uint8_t)(d1 >> (8u * i));
  }
  return frame->dlc <= 8u;
}

bool hal_can_send(const struct can_frame *frame) {
  if (!g_can_on || !g_can_tx_enable) {
    return false;
  }
  uint32_t status = FDCAN_TXFQS;
  if ((status & (1u << 21)) != 0u) {
    return false; // FIFO full
  }
  uint32_t index = (status >> 16) & 3u;
  volatile uint32_t *element = (volatile uint32_t *)(FDCAN_RAM_TXBUFFERS + index * FDCAN_ELEMENT_SIZE);
  uint32_t d0 = 0u;
  uint32_t d1 = 0u;
  for (uint32_t i = 0u; i < 4u; i++) {
    d0 |= (uint32_t)frame->data[i] << (8u * i);
    d1 |= (uint32_t)frame->data[i + 4u] << (8u * i);
  }
  element[0] = ((uint32_t)frame->id & 0x7FFu) << 18;
  element[1] = ((uint32_t)frame->dlc & 0xFu) << 16;
  element[2] = d0;
  element[3] = d1;
  FDCAN_TXBAR = 1u << index;
  return true;
}

// The factory value of the option bit nBOOT_SEL is 1: the BOOT0 pin (the BOOT button) has no
// effect. Clear the bit one time. The new value becomes active with the option byte reload,
// which is a reset. Not more than one try for each power-on: after an option byte reload
// reset (OBLRSTF) there is no second try. This is before the start of the watchdog: RM0444 permits no
// watchdog reset during the option byte write (40 ms maximum). All outputs are off at this time.
// The simulator does not model this sequence, and it did not run on a chip.
static void boot_button_enable(bool reset_was_option_reload) {
#if PROGRAM_NBOOT_SEL
  if ((FLASH_OPTR & FLASH_OPTR_NBOOT_SEL) == 0u || reset_was_option_reload) {
    return;
  }
  if (!wait_clear(&FLASH_SR, FLASH_SR_BSY1, 200000u)) {
    return;
  }
  FLASH_KEYR = 0x45670123u;
  FLASH_KEYR = 0xCDEF89ABu;
  FLASH_OPTKEYR = 0x08192A3Bu;
  FLASH_OPTKEYR = 0x4C5D6E7Fu;
  if ((FLASH_CR & (FLASH_CR_LOCK | FLASH_CR_OPTLOCK)) == 0u) {
    FLASH_OPTR &= ~FLASH_OPTR_NBOOT_SEL;
    FLASH_CR |= FLASH_CR_OPTSTRT;
    if (wait_clear(&FLASH_SR, FLASH_SR_BSY1, 400000u)) {
      FLASH_CR |= FLASH_CR_OBL_LAUNCH; // reset; the outputs are in the safe state
    }
  }
  FLASH_CR |= FLASH_CR_LOCK;
#else
  (void)reset_was_option_reload;
#endif
}

void hal_init(bool can_tx_enable) {
  SCB_VTOR = FLASH_BASE; // after a start from the ROM bootloader, the vector table is in the ROM
  uint32_t reset_flags = RCC_CSR;
  g_reset_was_watchdog = (reset_flags & RCC_CSR_IWDGRSTF) != 0u;
  RCC_CSR |= RCC_CSR_RMVF;
  boot_button_enable((reset_flags & RCC_CSR_OBLRSTF) != 0u);
  watchdog_init(); // all code after this line is protected
  gpio_init();
  clock_init();
  adc_init();
  if (g_clock_is_hse) {
    can_init(can_tx_enable);
  }
}
