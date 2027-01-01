// Minimal register definitions for the STM32G0B1. Only the registers that this firmware uses
// are here. The bases, offsets and bit positions were compared with the ST device header
// stm32g0b1xx.h (cmsis_device_g0), and the FDCAN message RAM layout and the flash keys with the
// ST HAL (stm32g0xx_hal_fdcan.c, stm32g0xx_hal_flash.h).
#ifndef STM32G0B1_H
#define STM32G0B1_H

#include <stdint.h>

#define REG32(addr) (*(volatile uint32_t *)(addr))

// --- Core ---
#define FLASH_BASE 0x08000000u
#define SCB_VTOR REG32(0xE000ED08u)

// --- RCC ---
#define RCC_BASE 0x40021000u
#define RCC_CR REG32(RCC_BASE + 0x00u)
#define RCC_CFGR REG32(RCC_BASE + 0x08u)
#define RCC_IOPENR REG32(RCC_BASE + 0x34u)
#define RCC_APBENR1 REG32(RCC_BASE + 0x3Cu)
#define RCC_APBENR2 REG32(RCC_BASE + 0x40u)
#define RCC_CSR REG32(RCC_BASE + 0x60u)
#define RCC_CR_HSEON (1u << 16)
#define RCC_CR_HSERDY (1u << 17)
#define RCC_CFGR_SW_HSE 1u
#define RCC_CFGR_SWS_MASK (7u << 3)
#define RCC_CFGR_SWS_HSE (1u << 3)
#define RCC_APBENR1_FDCANEN (1u << 12)
#define RCC_APBENR2_ADCEN (1u << 20)
#define RCC_CSR_RMVF (1u << 23)
#define RCC_CSR_OBLRSTF (1u << 25)
#define RCC_CSR_IWDGRSTF (1u << 29)

// --- GPIO ---
#define GPIOA_BASE 0x50000000u
#define GPIOB_BASE 0x50000400u
#define GPIOC_BASE 0x50000800u
#define GPIOD_BASE 0x50000C00u
#define GPIO_MODER(base) REG32((base) + 0x00u)
#define GPIO_IDR(base) REG32((base) + 0x10u)
#define GPIO_ODR(base) REG32((base) + 0x14u)
#define GPIO_BSRR(base) REG32((base) + 0x18u)
#define GPIO_AFRL(base) REG32((base) + 0x20u)
#define GPIO_AFRH(base) REG32((base) + 0x24u)

// --- ADC1 ---
#define ADC_BASE 0x40012400u
#define ADC_ISR REG32(ADC_BASE + 0x00u)
#define ADC_CR REG32(ADC_BASE + 0x08u)
#define ADC_CFGR1 REG32(ADC_BASE + 0x0Cu)
#define ADC_CFGR2 REG32(ADC_BASE + 0x10u)
#define ADC_SMPR REG32(ADC_BASE + 0x14u)
#define ADC_CHSELR REG32(ADC_BASE + 0x28u)
#define ADC_DR REG32(ADC_BASE + 0x40u)
#define ADC_ISR_ADRDY (1u << 0)
#define ADC_ISR_EOC (1u << 2)
#define ADC_ISR_CCRDY (1u << 13)
#define ADC_CR_ADEN (1u << 0)
#define ADC_CR_ADSTART (1u << 2)
#define ADC_CR_ADVREGEN (1u << 28)
#define ADC_CR_ADCAL (1u << 31)

// --- IWDG ---
#define IWDG_BASE 0x40003000u
#define IWDG_KR REG32(IWDG_BASE + 0x00u)
#define IWDG_PR REG32(IWDG_BASE + 0x04u)
#define IWDG_RLR REG32(IWDG_BASE + 0x08u)
#define IWDG_SR REG32(IWDG_BASE + 0x0Cu)

// --- FDCAN1 ---
#define FDCAN1_BASE 0x40006400u
#define FDCAN_RAM_BASE 0x4000B400u
#define FDCAN_CCCR REG32(FDCAN1_BASE + 0x18u)
#define FDCAN_NBTP REG32(FDCAN1_BASE + 0x1Cu)
#define FDCAN_ECR REG32(FDCAN1_BASE + 0x40u)
#define FDCAN_PSR REG32(FDCAN1_BASE + 0x44u)
#define FDCAN_RXGFC REG32(FDCAN1_BASE + 0x80u)
#define FDCAN_RXF0S REG32(FDCAN1_BASE + 0x90u)
#define FDCAN_RXF0A REG32(FDCAN1_BASE + 0x94u)
#define FDCAN_TXBC REG32(FDCAN1_BASE + 0xC0u)
#define FDCAN_TXFQS REG32(FDCAN1_BASE + 0xC4u)
#define FDCAN_TXBAR REG32(FDCAN1_BASE + 0xCCu)
#define FDCAN_CCCR_INIT (1u << 0)
#define FDCAN_CCCR_CCE (1u << 1)
#define FDCAN_CCCR_MON (1u << 5)
#define FDCAN_CCCR_DAR (1u << 6)
#define FDCAN_RAM_STD_FILTERS (FDCAN_RAM_BASE + 0x000u)
#define FDCAN_RAM_RXFIFO0 (FDCAN_RAM_BASE + 0x0B0u)
#define FDCAN_RAM_TXBUFFERS (FDCAN_RAM_BASE + 0x278u)
#define FDCAN_ELEMENT_SIZE 72u

// --- FLASH (option bytes) ---
#define FLASH_BASE_REG 0x40022000u
#define FLASH_KEYR REG32(FLASH_BASE_REG + 0x08u)
#define FLASH_OPTKEYR REG32(FLASH_BASE_REG + 0x0Cu)
#define FLASH_SR REG32(FLASH_BASE_REG + 0x10u)
#define FLASH_CR REG32(FLASH_BASE_REG + 0x14u)
#define FLASH_OPTR REG32(FLASH_BASE_REG + 0x20u)
#define FLASH_SR_BSY1 (1u << 16)
#define FLASH_CR_OPTSTRT (1u << 17)
#define FLASH_CR_OBL_LAUNCH (1u << 27)
#define FLASH_CR_OPTLOCK (1u << 30)
#define FLASH_CR_LOCK (1u << 31)
#define FLASH_OPTR_NBOOT_SEL (1u << 24)

// --- SysTick ---
#define SYST_CSR REG32(0xE000E010u)
#define SYST_RVR REG32(0xE000E014u)
#define SYST_CVR REG32(0xE000E018u)

#endif
