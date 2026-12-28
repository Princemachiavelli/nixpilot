// SPDX-License-Identifier: GPL-2.0+
/*
 * ubstamp - boot timestamps in the device tree for direct XBL_SC -> U-Boot (SDM845).
 *
 * Each stage is one property in /chosen of the device tree that Linux gets, readable at
 * /proc/device-tree/chosen/u-boot,stamp-<stage>-us (big-endian u32, microseconds):
 *
 *   start  first U-Boot code that can store a value. The time before it is PBL + XBL_SC.
 *   init   U-Boot init done (relocation, driver model), UFS scan starts next
 *   ufs    UFS scan done
 *   guard  ubguard done
 *   board  board setup done, systemd-boot starts next
 *   dtb    systemd-boot asks for the device tree fixup, near the start of the kernel
 *
 * The time base is the Arm system counter (CNTPCT_EL0). It runs before U-Boot starts, and
 * nothing here resets it. This code uses no memory-mapped registers: a write of the old ABL
 * timestamps to IMEM or a read of the MPM sleep counter was in a build that did not boot.
 */

#include <bootstage.h>
#include <command.h>
#include <event.h>
#include <fdt_support.h>
#include <time.h>
#include <vsprintf.h>
#include <asm/global_data.h>
#include <linux/kernel.h>
#include <linux/libfdt.h>
#include <linux/string.h>

DECLARE_GLOBAL_DATA_PTR;

enum { S_START, S_INIT, S_UFS, S_GUARD, S_BOARD, S_DTB, S_COUNT };

static const char *const names[S_COUNT] = { "start", "init", "ufs", "guard", "board", "dtb" };

static u32 stamp_us[S_COUNT];

/*
 * This runs before relocation, where .bss is not usable and .data can be read-only (QEMU runs
 * from flash, and a write there can stop the CPU). Global data is always writable and moves
 * with the relocation. The Armv8 timer code does not use timer_reset_value.
 */
static int stamp_start(void)
{
	gd->arch.timer_reset_value = timer_get_boot_us();
	return 0;
}
EVENT_SPY_SIMPLE(EVT_FSP_INIT_F, stamp_start);

/* Called for each device tree that U-Boot gives to an EFI program. Never stops the boot. */
int ft_system_setup(void *blob, struct bd_info *bd)
{
	char prop[32];
	int s, node;

	stamp_us[S_START] = gd->arch.timer_reset_value;
	stamp_us[S_DTB] = timer_get_boot_us();
	node = fdt_path_offset(blob, "/chosen");
	for (s = 0; node >= 0 && s < S_COUNT; s++) {
		snprintf(prop, sizeof(prop), "u-boot,stamp-%s-us", names[s]);
		if (fdt_setprop_u32(blob, node, prop, stamp_us[s]))
			break;
	}
	return 0;
}

static int do_ubstamp(struct cmd_tbl *cmdtp, int flag, int argc, char *const argv[])
{
	int s;

	if (argc != 2)
		return CMD_RET_USAGE;
	for (s = S_INIT; s <= S_BOARD; s++) {
		if (!strcmp(argv[1], names[s])) {
			stamp_us[s] = timer_get_boot_us();
			printf("ubstamp: start %u, %s %u us\n",
			       (u32)gd->arch.timer_reset_value, names[s], stamp_us[s]);
			return 0;
		}
	}
	return CMD_RET_USAGE;
}

U_BOOT_CMD(ubstamp, 2, 0, do_ubstamp, "record a boot timestamp", "init|ufs|guard|board");
