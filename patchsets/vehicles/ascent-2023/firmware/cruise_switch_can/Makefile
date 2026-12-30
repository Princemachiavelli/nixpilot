# Cruise switch interposer firmware (STM32G0B1RBT6).
#   make                    firmware that sends the status frame 0x6E1 (default)
#   make CAN_TX_ENABLE=0    firmware that only listens on CAN (no acknowledge, no status frame)
#   make test               host tests of the control logic
CROSS ?= arm-none-eabi-
BUILD ?= build
CAN_TX_ENABLE ?= 1
PROGRAM_NBOOT_SEL ?= 1

CFLAGS_COMMON = -std=c11 -Wall -Wextra -Werror -Wshadow -Wconversion -Isrc
CFLAGS = $(CFLAGS_COMMON) -mcpu=cortex-m0plus -mthumb -Os -g -ffreestanding -ffunction-sections \
  -fdata-sections -DCAN_TX_ENABLE=$(CAN_TX_ENABLE) -DPROGRAM_NBOOT_SEL=$(PROGRAM_NBOOT_SEL)
LDFLAGS = -nostdlib -T stm32g0b1rb.ld -Wl,--gc-sections -Wl,-Map=$(BUILD)/cruise_switch_can.map
SRC = src/startup.c src/hal.c src/logic.c src/protocol.c src/main.c
HDR = $(wildcard src/*.h)

all: $(BUILD)/cruise_switch_can.elf $(BUILD)/cruise_switch_can.bin

$(BUILD)/cruise_switch_can.elf: $(SRC) $(HDR) stm32g0b1rb.ld
	@mkdir -p $(BUILD)
	$(CROSS)gcc $(CFLAGS) $(LDFLAGS) -o $@ $(SRC) -lgcc
	$(CROSS)size $@

$(BUILD)/cruise_switch_can.bin: $(BUILD)/cruise_switch_can.elf
	$(CROSS)objcopy -O binary $< $@

$(BUILD)/test_logic: tests/test_logic.c src/logic.c src/protocol.c $(HDR)
	@mkdir -p $(BUILD)
	$(CC) $(CFLAGS_COMMON) -O1 -g -fsanitize=address,undefined -o $@ tests/test_logic.c src/logic.c src/protocol.c

test: $(BUILD)/test_logic
	$(BUILD)/test_logic

clean:
	rm -rf $(BUILD)

.PHONY: all test clean
