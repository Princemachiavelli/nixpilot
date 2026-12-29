// SPDX-License-Identifier: GPL-2.0+
/*
 * ubstamp - boot timestamps in the device tree for direct XBL_SC -> U-Boot (SDM845).
 *
 * Each stage is one property in /chosen of the device tree that Linux gets, readable at
 * /proc/device-tree/chosen/u-boot,stamp-<stage>-us (big-endian u32, microseconds):
 *
 *   start  first U-Boot code that can store a value. The time before it is PBL + XBL_SC.
 *   dm-f   driver model init before relocation done
 *   dm-r   driver model init after relocation done
 *   init   U-Boot init done, UFS scan starts next
 *   ufs    UFS scan done
 *   guard  ubguard done
 *   board  board setup done, systemd-boot starts next
 *   dtb    systemd-boot asks for the device tree fixup, near the start of the kernel
 *
 * "u-boot,early-failures" is the number of starts before this one that ended in a watchdog bite
 * before ubguard, and "u-boot,hang-count" is the ubguard hang count (ubdiag.c). 1 is normal.
 * "u-boot,wdt-status" and "u-boot,pon-regs" are the raw reset reason registers (ubdiag.c).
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

enum { S_START, S_DM_F, S_DM_R, S_INIT, S_UFS, S_GUARD, S_BOARD, S_DTB, S_COUNT };

static const char *const names[S_COUNT] = { "start", "dm-f", "dm-r", "init", "ufs", "guard", "board", "dtb" };

extern u32 ubguard_early_failures, ubguard_hangs, ubguard_wdt_sts;
extern u8 ubguard_pon[16];

void ubguard_progress(u32 bit);
void ubguard_linux_start(void);

static u32 stamp_us[S_COUNT];

/* dwosplash.c, only with enableSplash */
__weak void splash_ft_setup(void *blob, int node)
{
}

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

static int stamp_dm_f(void)
{
	gd->arch.timer_reset_value |= (u64)timer_get_boot_us() << 32;
	return 0;
}
EVENT_SPY_SIMPLE(EVT_DM_POST_INIT_F, stamp_dm_f);

static int stamp_dm_r(void)
{
	stamp_us[S_DM_R] = timer_get_boot_us();
	return 0;
}
EVENT_SPY_SIMPLE(EVT_DM_POST_INIT_R, stamp_dm_r);

/* Called for each device tree that U-Boot gives to an EFI program. Never stops the boot. */
int ft_system_setup(void *blob, struct bd_info *bd)
{
	static int calls;
	char prop[32];
	int s, node;

	/* The first call is for the internal device tree of bootefi, the second for systemd-boot. */
	if (++calls == 2)
		ubguard_linux_start();
	stamp_us[S_START] = lower_32_bits(gd->arch.timer_reset_value);
	stamp_us[S_DM_F] = upper_32_bits(gd->arch.timer_reset_value);
	stamp_us[S_DTB] = timer_get_boot_us();
	node = fdt_path_offset(blob, "/chosen");
	for (s = 0; node >= 0 && s < S_COUNT; s++) {
		snprintf(prop, sizeof(prop), "u-boot,stamp-%s-us", names[s]);
		if (fdt_setprop_u32(blob, node, prop, stamp_us[s]))
			break;
	}
	if (node >= 0) {
		fdt_setprop_u32(blob, node, "u-boot,early-failures", ubguard_early_failures);
		fdt_setprop_u32(blob, node, "u-boot,hang-count", ubguard_hangs);
		fdt_setprop_u32(blob, node, "u-boot,wdt-status", ubguard_wdt_sts);
		fdt_setprop(blob, node, "u-boot,pon-regs", ubguard_pon, sizeof(ubguard_pon));
		splash_ft_setup(blob, node);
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
			if (s == S_BOARD)
				ubguard_progress(8);
			printf("ubstamp: start %u, %s %u us\n",
			       lower_32_bits(gd->arch.timer_reset_value), names[s], stamp_us[s]);
			return 0;
		}
	}
	return CMD_RET_USAGE;
}

U_BOOT_CMD(ubstamp, 2, 0, do_ubstamp, "record a boot timestamp", "init|ufs|guard|board");
