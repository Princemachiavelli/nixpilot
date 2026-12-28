// SPDX-License-Identifier: GPL-2.0+
/*
 * rpmhvote - set and enable one RPMh (VRM) regulator: rpmhvote <resource> <millivolts>
 *
 * Stock XBL_Core leaves some rails on that the Linux device tree does not describe.
 * Example on comma four: PM8998 LDO28 (3.3 V), which supplies the touchscreen.
 * RPMh keeps this vote after Linux starts, because Linux does not own the resource.
 */

#include <command.h>
#include <dm.h>
#include <vsprintf.h>
#include <dm/device-internal.h>
#include <linux/kernel.h>
#include <soc/qcom/cmd-db.h>
#include <soc/qcom/rpmh.h>
#include <soc/qcom/tcs.h>

#define VRM_VOLTAGE	0x0
#define VRM_ENABLE	0x4
#define VRM_MODE	0x8
#define PMIC4_LDO_HPM	7

static int do_rpmhvote(struct cmd_tbl *cmdtp, int flag, int argc, char *const argv[])
{
	struct tcs_cmd cmd[3] = { };
	int i;
	struct udevice *dev;
	u32 addr;
	int ret;

	if (argc != 3)
		return CMD_RET_USAGE;

	/* rpmh_write() needs a child of the RSC. The power domain device is always there. */
	ret = uclass_get_device_by_driver(UCLASS_POWER_DOMAIN, DM_DRIVER_GET(qcom_rpmhpd_drv), &dev);
	if (ret) {
		printf("rpmhvote: no RPMh device: %d\n", ret);
		return CMD_RET_FAILURE;
	}
	addr = cmd_db_read_addr(argv[1]);
	if (!addr) {
		printf("rpmhvote: %s is not in cmd-db\n", argv[1]);
		return CMD_RET_FAILURE;
	}

	cmd[0].addr = addr + VRM_VOLTAGE;
	cmd[0].data = dectoul(argv[2], NULL);
	cmd[1].addr = addr + VRM_MODE;
	cmd[1].data = PMIC4_LDO_HPM;
	cmd[2].addr = addr + VRM_ENABLE;
	cmd[2].data = 1;
	/*
	 * Send one command at a time. rpmh_rsc_send_data() waits only for the first command of a
	 * request. A later command then completes after the interrupt clear, and Linux gets a
	 * stale TCS interrupt (WARNING in tcs_tx_done()).
	 */
	for (i = 0, ret = 0; i < ARRAY_SIZE(cmd) && !ret; i++)
		ret = rpmh_write(dev, RPMH_ACTIVE_ONLY_STATE, &cmd[i], 1);
	printf("rpmhvote: %s (0x%x) %u mV: %d\n", argv[1], addr, cmd[0].data, ret);

	return ret ? CMD_RET_FAILURE : CMD_RET_SUCCESS;
}

U_BOOT_CMD(rpmhvote, 3, 0, do_rpmhvote, "set and enable an RPMh regulator",
	   "<resource> <millivolts>");
