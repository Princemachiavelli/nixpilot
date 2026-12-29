// SPDX-License-Identifier: GPL-2.0+
/*
 * dwosplash - bare-metal SDM845 DPU 4.0 + DSI 6G v2.2 + 10nm PHY splash driver
 *             for comma four (mici) DWO 240x536 AMOLED panel.
 *
 * Replaces Qualcomm DisplayDxe + EnvDxe when mainline U-Boot boots directly from XBL_SC:
 *   1. Powers panel + DSI rails via RPMh (single-command writes), PM8998 GPIO 13, and REFGEN.
 *   2. Enables GCC/DISPCC display clocks and MDSS_GDSC (MDP on GPLL0 @ 171.4 MHz).
 *   3. Installs exact APPS_SMMU bypass entries (0x880/0x8, 0xc80/0x8) for MDSS DMA so Linux
 *      arm-smmu adopts them cleanly without partial-overlap -EINVAL.
 *   4. Brings up DSI0 10nm PHY + PLL (VCO 2.1086 GHz -> byteclk 32.9472 MHz, pclk 10.9824 MHz).
 *   5. Resets the DWO panel (TLMM NORTH GPIO 6) and sends the dwo_240x536_on() DCS sequence
 *      over DSI0 LP CMD DMA (brightness 0xA5 = 165/255 matching magic.py / patch-xbl-splash.py).
 *   6. Loads the 24-bit Windows BMP from /dev/disk/by-partlabel/splash (DDPH v1 + BMP at
 *      0x4000 for slot_a or 0x84000 for slot_b) into 0x9D400000 (240x536 XRGB8888).
 *   7. Starts DPU 4.0 single-pipe video scanout (SSPP_DMA0 -> LM_0 -> PP_0 -> INTF_1 on CTL_0)
 *      in continuous-splash state compatible with Linux drm-msm-sdm845-cont-splash.patch.
 *
 * All register bases, offsets, and bitfields are derived directly from mainline Linux 7.3.9
 * SDM845 drivers (dispcc-sdm845.c, gcc-sdm845.c, qcom-refgen-regulator.c, pinctrl-sdm845.c,
 * dsi_phy_10nm.c, dsi_host.c, dpu_4_0_sdm845.h, dpu_hw_*.c, panel-dwo-240x536.c).
 */

#include <blk.h>
#include <command.h>
#include <cpu_func.h>
#include <dm.h>
#include <dm/device-internal.h>
#include <env.h>
#include <part.h>
#include <power/pmic.h>
#include <time.h>
#include <vsprintf.h>
#include <linux/libfdt.h>
#include <asm/cache.h>
#include <asm/io.h>
#include <linux/bitfield.h>
#include <linux/delay.h>
#include <linux/kernel.h>
#include <linux/sizes.h>
#include <linux/string.h>
#include <soc/qcom/cmd-db.h>
#include <soc/qcom/rpmh.h>
#include <soc/qcom/tcs.h>

/* -------------------------------------------------------------------------
 * Panel & framebuffer geometry (comma,dwo-240x536: 240x536@60, 1-lane RGB888)
 * ------------------------------------------------------------------------- */
#define FB_ADDR			0x9d400000UL
#define FB_WIDTH		240U
#define FB_HEIGHT		536U
#define FB_BPP			4U
#define FB_STRIDE		(FB_WIDTH * FB_BPP)		/* 960 bytes */
#define FB_SIZE			(FB_STRIDE * FB_HEIGHT)		/* 514,560 bytes */

#define PANEL_HFP		20U
#define PANEL_HSW		20U
#define PANEL_HBP		40U
#define PANEL_HTOTAL		(FB_WIDTH + PANEL_HFP + PANEL_HSW + PANEL_HBP)	/* 320 */

#define PANEL_VFP		20U
#define PANEL_VSW		4U
#define PANEL_VBP		12U
#define PANEL_VTOTAL		(FB_HEIGHT + PANEL_VFP + PANEL_VSW + PANEL_VBP)	/* 572 */

#define PANEL_FPS		60U
#define PANEL_PCLK_HZ		(PANEL_HTOTAL * PANEL_VTOTAL * PANEL_FPS)	/* 10,982,400 */
#define PANEL_BITCLK_HZ		(PANEL_PCLK_HZ * 24UL)				/* 263,577,600 */
#define PANEL_BYTECLK_HZ	(PANEL_BITCLK_HZ / 8UL)				/* 32,947,200 */
#define PANEL_ESCCLK_HZ		19200000UL

/*
 * 10nm DSI PLL clock tree for 263.5776 MHz bitclk / 10.9824 MHz pclk:
 *   VCO       = 263,577,600 * 8 = 2,108,620,800 Hz (within [1.0 GHz, 3.5 GHz])
 *   out_div   = 8  (PLL_OUTDIV_RATE = 3) -> pll_out_div = 263,577,600 Hz
 *   bit_div   = 1  (CMN_CLK_CFG0[3:0] = 1) -> pll_bit = 263,577,600 Hz -> byteclk = /8 = 32,947,200 Hz
 *   pclk_mux  = 1  (CMN_CLK_CFG1[1:0] = 1, pll_by_2_bit = 131,788,800 Hz)
 *   pix_div   = 12 (CMN_CLK_CFG0[7:4] = 12) -> dsiclk = 131,788,800 / 12 = 10,982,400 Hz (exact!)
 */
#define DSI_PLL_REF_HZ		19200000ULL
#define DSI_PLL_OUT_DIV_REG	3U		/* 2^3 = 8 */
#define DSI_PLL_VCO_HZ		(PANEL_BITCLK_HZ * 8ULL)	/* 2,108,620,800 */
#define DSI_PLL_FRAC_BITS	18U

#define PANEL_INIT_BRIGHTNESS	0xa5U		/* 165/255 (~65%), matching magic.py & patch-xbl-splash.py */

/* Splash partition format (scripts/make-splash-img.py) */
#define DDPH_MAGIC		"DDPH\x01"
#define SPLASH_SLOT_A_OFF	0x00004000U	/* LBA 4   (4 KiB sectors) */
#define SPLASH_SLOT_B_OFF	0x00084000U	/* LBA 132 (4 KiB sectors) */
#define SPLASH_MAX_READ		0x00100000U	/* 1 MiB covers header + both slot BMPs */

/* -------------------------------------------------------------------------
 * SDM845 MMIO Bases & Register Offsets
 * ------------------------------------------------------------------------- */
#define GCC_BASE		0x00100000UL
#define GCC_DISP_AHB_CBCR	0x0b00c
#define GCC_DISP_AXI_CBCR	0x0b024
#define GCC_DISP_XO_CBCR	0x0b030
#define GCC_APCS_CLK_BRANCH_ENA	0x52004
#define GCC_DISP_GPLL0_BIT	BIT(18)
#define GCC_DISP_GPLL0_DIV_BIT	BIT(19)

#define REFGEN_BASE		0x00ff1000UL
#define REFGEN_BIAS_EN		0x08
#define REFGEN_BG_CTRL		0x14

#define TLMM_BASE		0x03400000UL
#define TLMM_NORTH_OFF		0x00500000UL
#define TLMM_GPIO_STRIDE	0x1000UL
#define TLMM_PANEL_RST_GPIO	6U
#define TLMM_GPIO_CFG		0x00
#define TLMM_GPIO_IN_OUT	0x04

#define DISPCC_BASE		0x0af00000UL
#define DISP_CC_MDSS_PCLK0_CBCR		0x2004
#define DISP_CC_MDSS_MDP_CBCR		0x200c
#define DISP_CC_MDSS_VSYNC_CBCR		0x2024
#define DISP_CC_MDSS_BYTE0_CBCR		0x2028
#define DISP_CC_MDSS_BYTE0_INTF_CBCR	0x202c
#define DISP_CC_MDSS_ESC0_CBCR		0x2038
#define DISP_CC_MDSS_PCLK0_CMD_RCGR	0x2058
#define DISP_CC_MDSS_MDP_CMD_RCGR	0x2088
#define DISP_CC_MDSS_VSYNC_CMD_RCGR	0x20b8
#define DISP_CC_MDSS_BYTE0_CMD_RCGR	0x20d0
#define DISP_CC_MDSS_BYTE0_DIV		0x20e8
#define DISP_CC_MDSS_ESC0_CMD_RCGR	0x2108
#define DISP_CC_MDSS_GDSCR		0x3000
#define DISP_CC_MDSS_CFG_GDSCR		0x3004
#define DISP_CC_MDSS_AHB_CBCR		0x4004
#define DISP_CC_MDSS_AXI_CBCR		0x4008
#define DISP_CC_MDSS_RSCC_AHB_CBCR	0x5004
#define DISP_CC_HW_CLKGATE		0x8000

#define CBCR_CLK_ENABLE		BIT(0)
#define CBCR_CLK_OFF		BIT(31)
#define CMD_RCGR_UPDATE		BIT(0)
#define GDSCR_SW_COLLAPSE	BIT(0)
#define CFG_GDSCR_POWER_UP_COMPLETE	BIT(16)		/* Linux gdsc.c, POLL_CFG_GDSCR */

#define APPS_SMMU_BASE		0x15000000UL
#define SMMU_IDR0		0x020
#define SMMU_SMR(n)		(0x800 + 4 * (n))
#define SMMU_S2CR(n)		(0xc00 + 4 * (n))
#define SMMU_SMR_VALID		BIT(31)
#define SMMU_S2CR_BYPASS	(1U << 16)
#define SMMU_S2CR_TYPE		(3U << 16)
#define SMMU_IDR1		0x024
#define SMMU_CBAR_S1_BYPASS_S2	(1U << 16)

/* PM8998 SPMI GPIO 13 (lcd_3v3_en_n, active-low) */
#define PM8998_GPIO13_BASE	0xcc00U
#define PMIC_GPIO_MODE_CTL	0x40U
#define PMIC_GPIO_DIG_OUT_SRC	0x44U
#define PMIC_GPIO_DIG_OUT_CTL	0x45U
#define PMIC_GPIO_EN_CTL	0x46U

/* RPMh VRM offsets (same as rpmhvote.c) */
#define VRM_VOLTAGE		0x0
#define VRM_ENABLE		0x4
#define VRM_MODE		0x8
#define PMIC4_LDO_HPM		7U

/*
 * DSI0 6G v2.2 controller. The first register is the hardware version, and all others are 4 bytes
 * higher than their offsets in dsi.xml (DSI_6G_REG_SHIFT in Linux dsi_cfg.h).
 */
#define DSI0_HW_VERSION		0x0ae94000UL
#define DSI0_BASE		0x0ae94004UL
#define DSI_CTRL		0x000
#define DSI_STATUS0		0x004
#define DSI_FIFO_STATUS		0x008
#define DSI_VID_CFG0		0x00c
#define DSI_VID_CFG1		0x01c
#define DSI_ACTIVE_H		0x020
#define DSI_ACTIVE_V		0x024
#define DSI_TOTAL		0x028
#define DSI_ACTIVE_HSYNC	0x02c
#define DSI_ACTIVE_VSYNC_HPOS	0x030
#define DSI_ACTIVE_VSYNC_VPOS	0x034
#define DSI_CMD_DMA_CTRL	0x038
#define DSI_DMA_BASE		0x044
#define DSI_DMA_LEN		0x048
#define DSI_ACK_ERR_STATUS	0x064
#define DSI_TRIG_CTRL		0x080
#define DSI_TRIG_DMA		0x08c
#define DSI_LANE_CTRL		0x0a8
#define DSI_LANE_SWAP_CTRL	0x0ac
#define DSI_CLKOUT_TIMING_CTRL	0x0c0
#define DSI_EOT_PACKET_CTRL	0x0c8
#define DSI_ERR_INT_MASK0	0x108
#define DSI_INTR_CTRL		0x10c
#define DSI_RESET		0x114
#define DSI_CLK_CTRL		0x118
#define DSI_PHY_RESET		0x128
#define DSI_T_CLK_PRE_EXTEND	0x17c

#define DSI_CTRL_ENABLE		BIT(0)
#define DSI_CTRL_VID_MODE_EN	BIT(1)
#define DSI_CTRL_CMD_MODE_EN	BIT(2)
#define DSI_CTRL_LANE0		BIT(4)
#define DSI_CTRL_CLK_EN		BIT(8)

#define DSI_CLK_CTRL_ENABLE_ALL	(BIT(0) | BIT(1) | BIT(2) | BIT(3) | BIT(4) | BIT(5) | BIT(9))
#define DSI_IRQ_CMD_DMA_DONE	BIT(0)

/* DSI0 10nm PHY + Lanes + PLL */
#define DSI0_PHY_BASE		0x0ae94400UL
#define DSI0_PHY_LANE_BASE	0x0ae94600UL
#define DSI0_PHY_PLL_BASE	0x0ae94a00UL

#define PHY_CMN_CLK_CFG0	0x010
#define PHY_CMN_CLK_CFG1	0x014
#define PHY_CMN_GLBL_CTRL	0x018
#define PHY_CMN_RBUF_CTRL	0x01c
#define PHY_CMN_VREG_CTRL	0x020
#define PHY_CMN_CTRL_0		0x024
#define PHY_CMN_CTRL_2		0x02c
#define PHY_CMN_LANE_CFG0	0x030
#define PHY_CMN_LANE_CFG1	0x034
#define PHY_CMN_PLL_CNTRL	0x038
#define PHY_CMN_LANE_CTRL0	0x098
#define PHY_CMN_TIMING_CTRL(n)	(0x0ac + 4 * (n))
#define PHY_CMN_PHY_STATUS	0x0ec

#define PHY_LN(i, off)		((i) * 0x80 + (off))
#define PHY_LN_CFG0		0x00
#define PHY_LN_CFG1		0x04
#define PHY_LN_CFG2		0x08
#define PHY_LN_CFG3		0x0c
#define PHY_LN_PIN_SWAP		0x14
#define PHY_LN_HSTX_STR_CTRL	0x18
#define PHY_LN_OFFSET_TOP_CTRL	0x1c
#define PHY_LN_OFFSET_BOT_CTRL	0x20
#define PHY_LN_LPTX_STR_CTRL	0x24
#define PHY_LN_LPRX_CTRL	0x28
#define PHY_LN_TX_DCTRL		0x2c

#define PLL_ANALOG_CTRL_1	0x000
#define PLL_ANALOG_CTRL_2	0x004
#define PLL_ANALOG_CTRL_3	0x010
#define PLL_DSM_DIVIDER		0x01c
#define PLL_FEEDBACK_DIVIDER	0x020
#define PLL_SYSTEM_MUXES	0x024
#define PLL_CMODE		0x02c
#define PLL_CALIBRATION		0x030
#define PLL_BAND_SEL_CAL_3	0x054
#define PLL_FREQ_DETECT_1	0x064
#define PLL_PFILT		0x07c
#define PLL_IFILT		0x080
#define PLL_OUTDIV		0x094
#define PLL_CORE_OVERRIDE	0x0a4
#define PLL_CORE_INPUT_OVERRIDE	0x0a8
#define PLL_DIGITAL_TIMERS_2	0x0b4
#define PLL_DEC_DIV_START_1	0x0cc
#define PLL_FRAC_DIV_LOW_1	0x0d0
#define PLL_FRAC_DIV_MID_1	0x0d4
#define PLL_FRAC_DIV_HIGH_1	0x0d8
#define PLL_OUTDIV_RATE		0x140
#define PLL_LOCKDET_RATE_1	0x144
#define PLL_PROP_GAIN_RATE_1	0x14c
#define PLL_BAND_SET_RATE_1	0x154
#define PLL_INT_GAIN_IFILT_1	0x15c
#define PLL_FL_INT_GAIN_PFILT_1	0x164
#define PLL_LOCK_OVERRIDE	0x180
#define PLL_LOCK_DELAY		0x184
#define PLL_CLOCK_INVERTERS	0x18c
#define PLL_COMMON_STATUS_1	0x1a0

/* DPU 4.0 (SDM845) */
#define DPU_MDP_BASE		0x0ae01000UL
#define DPU_CTL0_BASE		(DPU_MDP_BASE + 0x01000UL)
#define DPU_DMA0_BASE		(DPU_MDP_BASE + 0x24000UL)
#define DPU_LM0_BASE		(DPU_MDP_BASE + 0x44000UL)
#define DPU_INTF1_BASE		(DPU_MDP_BASE + 0x6a800UL)

/* CTL_0 */
#define CTL_LAYER_LM0		0x000
#define CTL_TOP			0x014
#define CTL_FLUSH		0x018
#define CTL_LAYER_EXT_LM0	0x040
#define CTL_LAYER_EXT2_LM0	0x070
#define CTL_LAYER_EXT3_LM0	0x0a0
#define CTL_MIXER_BORDER_OUT	BIT(24)
#define CTL_DMA0_STAGE0		(2U << 18)	/* DPU_STAGE_0 -> mix=2, DMA0 shift=18 */
#define CTL_INTF1_VID		(2U << 4)	/* INTF_1 = 2, video mode (bit 17 = 0) */
#define CTL_FLUSH_DMA0		BIT(11)
#define CTL_FLUSH_LM0		BIT(6)
#define CTL_FLUSH_CTL		BIT(17)
#define CTL_FLUSH_INTF1		BIT(30)

/* SSPP_DMA0 */
#define SSPP_SRC_SIZE		0x000
#define SSPP_SRC_XY		0x008
#define SSPP_OUT_SIZE		0x00c
#define SSPP_OUT_XY		0x010
#define SSPP_SRC0_ADDR		0x014
#define SSPP_SRC_YSTRIDE0	0x024
#define SSPP_SRC_YSTRIDE1	0x028
#define SSPP_SRC_FORMAT		0x030
#define SSPP_SRC_UNPACK_PATTERN	0x034
#define SSPP_SRC_OP_MODE	0x038
#define SSPP_FETCH_CONFIG	0x048
#define SSPP_DANGER_LUT		0x060
#define SSPP_SAFE_LUT		0x064
#define SSPP_CREQ_LUT		0x068
#define SSPP_QOS_CTRL		0x06c
/* XRGB8888 linear interleaved, tight unpack, bpp=4, BPC8/8/8/8A, {B,G,R,A} = {1,0,2,3} */
#define SSPP_FMT_XRGB8888	0x000236ffU
#define SSPP_UNPACK_XRGB8888	0x03020001U

/* LM_0 */
#define LM_OP_MODE		0x000
#define LM_OUT_SIZE		0x004
#define LM_BORDER_COLOR_0	0x008
#define LM_BORDER_COLOR_1	0x010
#define LM_STAGE0_OFF		0x020
#define LM_BLEND0_OP		(LM_STAGE0_OFF + 0x00)
#define LM_BLEND0_CONST_ALPHA	(LM_STAGE0_OFF + 0x04)
/* FG_ALPHA_FG_CONST (0<<0) | BG_ALPHA_BG_CONST (1<<8), fg=0xff bg=0x00 -> opaque FG */
#define LM_BLEND_OPAQUE_FG	(1U << 8)
#define LM_ALPHA_OPAQUE_FG	(0xffU << 16)

/* INTF_1 */
#define INTF_TIMING_ENGINE_EN	0x000
#define INTF_CONFIG		0x004
#define INTF_HSYNC_CTL		0x008
#define INTF_VSYNC_PERIOD_F0	0x00c
#define INTF_VSYNC_PULSE_W_F0	0x014
#define INTF_DISPLAY_V_START_F0	0x01c
#define INTF_DISPLAY_V_END_F0	0x024
#define INTF_ACTIVE_V_START_F0	0x02c
#define INTF_ACTIVE_V_END_F0	0x034
#define INTF_DISPLAY_HCTL	0x03c
#define INTF_ACTIVE_HCTL	0x040
#define INTF_BORDER_COLOR	0x044
#define INTF_UNDERFLOW_COLOR	0x048
#define INTF_HSYNC_SKEW		0x04c
#define INTF_POLARITY_CTL	0x050
#define INTF_PANEL_FORMAT	0x090
#define INTF_FRAME_LINE_CNT_EN	0x0a8
#define INTF_FRAME_COUNT	0x0ac
#define INTF_LINE_COUNT		0x0b0
#define INTF_FMT_RGB888		((3U << 0) | (3U << 2) | (3U << 4) | (0x21U << 8))

/* MIPI DSI packet types */
#define MIPI_DCS_SHORT_WRITE_0	0x05
#define MIPI_DCS_SHORT_WRITE_1	0x15
#define MIPI_DCS_LONG_WRITE	0x39

/* -------------------------------------------------------------------------
 * Helpers: register polling & RPMh/PMIC power bring-up
 * ------------------------------------------------------------------------- */
static int poll_reg_mask(ulong addr, u32 mask, u32 want, u32 timeout_us)
{
	u32 elapsed = 0;

	while (elapsed <= timeout_us) {
		if ((readl(addr) & mask) == want)
			return 0;
		udelay(5);
		elapsed += 5;
	}
	return -ETIMEDOUT;
}

/*
 * What happened, for Linux: /chosen/u-boot,splash. There is no console on the device.
 * The last step that started, its result, then registers. Two frame counts: the scanout runs.
 */
enum { R_STEP, R_RET, R_S2CR, R_GDSCR, R_DSI_CTRL, R_PLL, R_FRAME1, R_FRAME2, R_LINE, R_BMP, R_US,
       R_DSI_VER, R_DSI_ERR, R_DSI_STATUS, R_NUM };
static u32 record[R_NUM];

void ubguard_splash_step(u32 step);

static void splash_step(u32 step)
{
	record[R_STEP] = step;
	ubguard_splash_step(step);
}

/* Called by ft_system_setup() in ubstamp.c. U-Boot does not send EVT_FT_FIXUP with a live tree. */
void splash_ft_setup(void *blob, int node)
{
	fdt32_t cells[R_NUM];
	int i;

	for (i = 0; i < R_NUM; i++)
		cells[i] = cpu_to_fdt32(record[i]);
	fdt_setprop(blob, node, "u-boot,splash", cells, sizeof(cells));
}

/* The lowest bandwidth vote for the path from the display to the DRAM. Linux replaces it. */
static int rpmh_vote_bcm(struct udevice *rpmh_dev, const char *name)
{
	struct tcs_cmd cmd = { .addr = cmd_db_read_addr(name), .data = BCM_TCS_CMD(1, 1, 1, 1) };

	return cmd.addr ? rpmh_write(rpmh_dev, RPMH_ACTIVE_ONLY_STATE, &cmd, 1) : -ENOENT;
}

static int rpmh_enable_ldo(struct udevice *rpmh_dev, const char *name, u32 mv)
{
	struct tcs_cmd cmd[3] = { };
	u32 addr;
	int i, ret;

	addr = cmd_db_read_addr(name);
	if (!addr) {
		printf("dwosplash: %s missing in cmd-db\n", name);
		return -ENOENT;
	}

	cmd[0].addr = addr + VRM_VOLTAGE;
	cmd[0].data = mv;
	cmd[1].addr = addr + VRM_MODE;
	cmd[1].data = PMIC4_LDO_HPM;
	cmd[2].addr = addr + VRM_ENABLE;
	cmd[2].data = 1;

	/* Send one command per call (U-Boot rpmh_rsc_send_data waits only for cmd[0]). */
	for (i = 0; i < ARRAY_SIZE(cmd); i++) {
		ret = rpmh_write(rpmh_dev, RPMH_ACTIVE_ONLY_STATE, &cmd[i], 1);
		if (ret) {
			printf("dwosplash: rpmh %s[%d] failed: %d\n", name, i, ret);
			return ret;
		}
	}
	return 0;
}

static int enable_power_rails(void)
{
	struct udevice *rpmh_dev, *pmic_dev;
	u32 v;
	int ret;

	ret = uclass_get_device_by_driver(UCLASS_POWER_DOMAIN,
					  DM_DRIVER_GET(qcom_rpmhpd_drv), &rpmh_dev);
	if (ret) {
		printf("dwosplash: no RPMh device: %d\n", ret);
		return ret;
	}

	ret = rpmh_vote_bcm(rpmh_dev, "MM1");
	if (!ret)
		ret = rpmh_vote_bcm(rpmh_dev, "MM0");
	if (ret) {
		printf("dwosplash: no bandwidth vote: %d\n", ret);
		return ret;
	}

	/* DSI0 PHY (0.88V), DSI0 ctrl (1.2V), panel VDDIO (1.8V) */
	ret = rpmh_enable_ldo(rpmh_dev, "ldoa1", 880);
	if (ret)
		return ret;
	ret = rpmh_enable_ldo(rpmh_dev, "ldoa26", 1200);
	if (ret)
		return ret;
	ret = rpmh_enable_ldo(rpmh_dev, "ldoa14", 1800);
	if (ret)
		return ret;

	/*
	 * Enable lcd3v3 (PM8998 GPIO 13, active-low lcd_3v3_en_n):
	 *   MODE_CTL = 0x10 (digital output, output value = 0 / low)
	 *   DIG_OUT_SRC = 0x00 (function = normal)
	 *   DIG_OUT_CTL = 0x01 (CMOS, drive strength low)
	 *   EN_CTL = 0x80 (peripheral enable)
	 */
	ret = pmic_get("pmic@0", &pmic_dev);
	if (ret) {
		printf("dwosplash: no pmic@0: %d\n", ret);
		return ret;
	}
	pmic_reg_write(pmic_dev, PM8998_GPIO13_BASE + PMIC_GPIO_DIG_OUT_CTL, 0x01);
	pmic_reg_write(pmic_dev, PM8998_GPIO13_BASE + PMIC_GPIO_DIG_OUT_SRC, 0x00);
	pmic_reg_write(pmic_dev, PM8998_GPIO13_BASE + PMIC_GPIO_MODE_CTL, 0x10);
	pmic_reg_write(pmic_dev, PM8998_GPIO13_BASE + PMIC_GPIO_EN_CTL, 0x80);

	/* Enable SDM845 REFGEN (required for DSI 10nm PHY REFGEN_READY) */
	v = readl(REFGEN_BASE + REFGEN_BG_CTRL);
	v = (v & ~GENMASK(2, 1)) | (3U << 1);
	writel(v, REFGEN_BASE + REFGEN_BG_CTRL);
	writel(0x7, REFGEN_BASE + REFGEN_BIAS_EN);
	udelay(10);

	return 0;
}

/* -------------------------------------------------------------------------
 * Clocks & MDSS_GDSC (GCC + DISPCC)
 * ------------------------------------------------------------------------- */
static int cbcr_enable(ulong addr)
{
	setbits_le32(addr, CBCR_CLK_ENABLE);
	return poll_reg_mask(addr, CBCR_CLK_OFF, 0, 5000);
}

static int rcg2_set(ulong cmd_rcgr, u32 src_sel, u32 hid_div)
{
	u32 cfg = ((src_sel & 0x7) << 8) | (hid_div & 0x1f);

	writel(cfg, cmd_rcgr + 0x4);
	setbits_le32(cmd_rcgr, CMD_RCGR_UPDATE);
	return poll_reg_mask(cmd_rcgr, CMD_RCGR_UPDATE, 0, 5000);
}

static int enable_mdss_clocks(void)
{
	u32 v;
	int ret;

	/* GCC display interface / bus / GPLL0 branches */
	setbits_le32(GCC_BASE + GCC_APCS_CLK_BRANCH_ENA,
		     GCC_DISP_GPLL0_BIT | GCC_DISP_GPLL0_DIV_BIT);
	udelay(10);
	ret = cbcr_enable(GCC_BASE + GCC_DISP_AHB_CBCR);
	if (ret)
		return ret;
	ret = cbcr_enable(GCC_BASE + GCC_DISP_XO_CBCR);
	if (ret)
		return ret;
	setbits_le32(GCC_BASE + GCC_DISP_AXI_CBCR, CBCR_CLK_ENABLE);
	udelay(10);

	/* Enable MDSS_GDSC (en_few_wait=0x6, en_rest_wait=0x5, clear SW_COLLAPSE) */
	v = readl(DISPCC_BASE + DISP_CC_MDSS_GDSCR);
	v &= ~(GENMASK(23, 16) | GDSCR_SW_COLLAPSE);
	v |= (0x5U << 20) | (0x6U << 16);
	writel(v, DISPCC_BASE + DISP_CC_MDSS_GDSCR);
	ret = poll_reg_mask(DISPCC_BASE + DISP_CC_MDSS_CFG_GDSCR,
			    CFG_GDSCR_POWER_UP_COMPLETE, CFG_GDSCR_POWER_UP_COMPLETE, 10000);
	if (ret) {
		printf("dwosplash: MDSS_GDSC power-on timeout (gdscr=0x%08x cfg=0x%08x)\n",
		       readl(DISPCC_BASE + DISP_CC_MDSS_GDSCR),
		       readl(DISPCC_BASE + DISP_CC_MDSS_CFG_GDSCR));
		return ret;
	}

	/* No clock may start in the first 400 ns after the power-on (Linux gdsc_enable) */
	udelay(1);

	/* Enable HW clock gating for DSI and MDP clocks (matches disp_cc_sdm845_probe) */
	setbits_le32(DISPCC_BASE + DISP_CC_HW_CLKGATE, 0x7f0);

	/* Core AHB / AXI / RSCC AHB clocks */
	ret = cbcr_enable(DISPCC_BASE + DISP_CC_MDSS_AHB_CBCR);
	if (ret)
		return ret;
	ret = cbcr_enable(DISPCC_BASE + DISP_CC_MDSS_AXI_CBCR);
	if (ret)
		return ret;
	ret = cbcr_enable(DISPCC_BASE + DISP_CC_MDSS_RSCC_AHB_CBCR);
	if (ret)
		return ret;

	/*
	 * MDP core clock: GPLL0_OUT_MAIN (src=4, 600 MHz) / 3.5 (hid_div=6) = 171.4 MHz.
	 * Uses GPLL0 so disp_cc_pll0 does not need to be brought up just for 240x536@60.
	 */
	ret = rcg2_set(DISPCC_BASE + DISP_CC_MDSS_MDP_CMD_RCGR, 4, 6);
	if (ret)
		return ret;
	ret = cbcr_enable(DISPCC_BASE + DISP_CC_MDSS_MDP_CBCR);
	if (ret)
		return ret;

	/* VSYNC and ESC0 on BI_TCXO (19.2 MHz, src=0, div=1 -> hid_div=1) */
	ret = rcg2_set(DISPCC_BASE + DISP_CC_MDSS_VSYNC_CMD_RCGR, 0, 1);
	if (ret)
		return ret;
	ret = cbcr_enable(DISPCC_BASE + DISP_CC_MDSS_VSYNC_CBCR);
	if (ret)
		return ret;

	ret = rcg2_set(DISPCC_BASE + DISP_CC_MDSS_ESC0_CMD_RCGR, 0, 1);
	if (ret)
		return ret;
	return cbcr_enable(DISPCC_BASE + DISP_CC_MDSS_ESC0_CBCR);
}

static int enable_dsi_link_clocks(void)
{
	int ret;

	/* BYTE0: parent 1 (dsi0_phy_pll_out_byteclk), div=1 (hid_div=1) */
	ret = rcg2_set(DISPCC_BASE + DISP_CC_MDSS_BYTE0_CMD_RCGR, 1, 1);
	if (ret)
		return ret;
	/* BYTE0_INTF: div-2 (byte_intf_clk_div_2 = true for 10nm PHY) */
	writel(1, DISPCC_BASE + DISP_CC_MDSS_BYTE0_DIV);

	/* PCLK0: parent 1 (dsi0_phy_pll_out_dsiclk), div=1 (hid_div=1), M/N bypass */
	writel(0, DISPCC_BASE + DISP_CC_MDSS_PCLK0_CMD_RCGR + 0x08);	/* M */
	writel(0, DISPCC_BASE + DISP_CC_MDSS_PCLK0_CMD_RCGR + 0x0c);	/* N */
	writel(0, DISPCC_BASE + DISP_CC_MDSS_PCLK0_CMD_RCGR + 0x10);	/* D */
	ret = rcg2_set(DISPCC_BASE + DISP_CC_MDSS_PCLK0_CMD_RCGR, 1, 1);
	if (ret)
		return ret;

	ret = cbcr_enable(DISPCC_BASE + DISP_CC_MDSS_BYTE0_CBCR);
	if (ret)
		return ret;
	ret = cbcr_enable(DISPCC_BASE + DISP_CC_MDSS_BYTE0_INTF_CBCR);
	if (ret)
		return ret;
	return cbcr_enable(DISPCC_BASE + DISP_CC_MDSS_PCLK0_CBCR);
}

/* -------------------------------------------------------------------------
 * APPS_SMMU MDSS bypass entries (matches sdm845.dtsi iommus = <0x880 0x8>, <0xc80 0x8>)
 * ------------------------------------------------------------------------- */
static int smmu_add_bypass(u16 sid, u16 mask)
{
	u32 want = SMMU_SMR_VALID | ((u32)(mask & 0x7fff) << 16) | sid;
	int i, n, free_idx = -1;

	n = readl(APPS_SMMU_BASE + SMMU_IDR0) & 0xff;
	for (i = 0; i < n; i++) {
		u32 smr = readl(APPS_SMMU_BASE + SMMU_SMR(i));

		if (smr == want)
			return 0;
		if (!(smr & SMMU_SMR_VALID) && free_idx < 0)
			free_idx = i;
	}
	if (free_idx < 0) {
		printf("dwosplash: no free APPS_SMMU SMR for 0x%x/0x%x\n", sid, mask);
		return -ENOSPC;
	}

	writel(SMMU_S2CR_BYPASS, APPS_SMMU_BASE + SMMU_S2CR(free_idx));
	dsb();
	/*
	 * The hypervisor of comma four stores FAULT when the type is BYPASS. Then use the last context
	 * bank with its translation off, as Linux does (qcom_smmu_cfg_probe).
	 */
	record[R_S2CR] = readl(APPS_SMMU_BASE + SMMU_S2CR(free_idx));
	if ((record[R_S2CR] & SMMU_S2CR_TYPE) != SMMU_S2CR_BYPASS) {
		u32 idr1 = readl(APPS_SMMU_BASE + SMMU_IDR1);
		u32 shift = idr1 & BIT(31) ? 16 : 12;
		u32 cb = (idr1 & 0xff) - 1;
		ulong cb_base = APPS_SMMU_BASE + ((1UL << (((idr1 >> 28) & 7) + 1)) << shift);

		writel(0, cb_base + ((ulong)cb << shift));		/* SCTLR */
		writel(SMMU_CBAR_S1_BYPASS_S2, APPS_SMMU_BASE + (1UL << shift) + 4 * cb);
		writel(cb, APPS_SMMU_BASE + SMMU_S2CR(free_idx));	/* type TRANS */
	}
	writel(want, APPS_SMMU_BASE + SMMU_SMR(free_idx));
	dsb();
	return 0;
}

/* -------------------------------------------------------------------------
 * SDM845 10nm DSI PHY & PLL (exact math from msm_dsi_dphy_timing_calc_v3 + dsi_phy_10nm.c)
 * ------------------------------------------------------------------------- */
struct dphy_timing {
	u32 clk_prepare, clk_zero, clk_trail;
	u32 hs_prepare, hs_zero, hs_trail, hs_rqst, hs_exit;
	u32 clk_pre, clk_post, clk_pre_inc_by_2;
};

static s32 s_div_round_up(s32 n, s32 d)
{
	return n >= 0 ? (n + d - 1) / d : (n - d + 1) / d;	/* S_DIV_ROUND_UP() of Linux */
}

static s32 linear_inter(s32 tmax, s32 tmin, s32 percent)
{
	s32 v = (tmax - tmin) * percent;

	v = s_div_round_up(v, 100) + tmin;
	return v < 0 ? 0 : v;
}

static void calc_dphy_v3_timings(struct dphy_timing *t)
{
	const s32 coeff = 1000;
	/* ui = (1,000,000 * 1000) / (bit_rate / 1000) in picoseconds * coeff / 1000 */
	s32 ui = (s32)((1000000ULL * coeff) / (PANEL_BITCLK_HZ / 1000ULL));
	s32 ui_x8 = ui << 3;
	s32 tmin, tmax, tmp, hs_rqst_ckln;

	tmin = max(s_div_round_up(38 * coeff, ui_x8), 0);
	tmax = max((95 * coeff) / ui_x8, 0);
	t->clk_prepare = linear_inter(tmax, tmin, 50);

	tmp = 300 * coeff - ((s32)t->clk_prepare << 3) * ui;
	tmin = s_div_round_up(tmp, ui_x8) - 1;
	tmax = (tmin > 255) ? 511 : 255;
	t->clk_zero = linear_inter(tmax, tmin, 2);

	tmin = DIV_ROUND_UP(60 * coeff + 3 * ui, ui_x8);
	tmax = (105 * coeff + 12 * ui - 20 * coeff + 3 * ui) / ui_x8;
	t->clk_trail = linear_inter(tmax, tmin, 30);

	tmin = max(s_div_round_up(40 * coeff + 4 * ui, ui_x8), 0);
	tmax = max((85 * coeff + 6 * ui) / ui_x8, 0);
	t->hs_prepare = linear_inter(tmax, tmin, 50);

	tmp = 145 * coeff + 10 * ui - ((s32)t->hs_prepare << 3) * ui;
	tmin = s_div_round_up(tmp, ui_x8) - 1;
	t->hs_zero = linear_inter(255, tmin, 10);

	tmin = DIV_ROUND_UP(60 * coeff + 4 * ui, ui_x8) - 1;
	tmax = ((105 * coeff + 12 * ui - 20 * coeff) / ui_x8) - 1;
	t->hs_trail = linear_inter(tmax, tmin, 30);

	t->hs_rqst = s_div_round_up(50 * coeff - 8 * ui, ui_x8);
	hs_rqst_ckln = t->hs_rqst;

	tmin = DIV_ROUND_UP(100 * coeff, ui_x8) - 1;
	t->hs_exit = linear_inter(255, tmin, 10);

	tmin = DIV_ROUND_UP(60 * coeff + 9 * ui, ui_x8) - 1;
	t->clk_post = linear_inter(63, tmin, 10);

	tmp = 8 * ui + ((s32)t->clk_prepare << 3) * ui +
	      (((s32)(t->clk_zero + 3) << 3) + 11) * ui +
	      ((hs_rqst_ckln << 3) + 8) * ui;
	tmin = s_div_round_up(tmp, ui_x8) - 1;
	if (tmin > 63) {
		t->clk_pre = linear_inter(126, tmin, 10) >> 1;
		t->clk_pre_inc_by_2 = 1;
	} else {
		t->clk_pre = linear_inter(63, tmin, 10);
		t->clk_pre_inc_by_2 = 0;
	}
}

static int enable_dsi_phy_and_pll(const struct dphy_timing *t)
{
	static const u8 tx_dctrl[5] = { 0x00, 0x00, 0x00, 0x04, 0x01 };
	u64 divider = DSI_PLL_REF_HZ * 2ULL;
	u64 dec_mult = (DSI_PLL_VCO_HZ << DSI_PLL_FRAC_BITS) / divider;
	u32 dec = (u32)(dec_mult >> DSI_PLL_FRAC_BITS);
	u32 frac = (u32)(dec_mult & ((1ULL << DSI_PLL_FRAC_BITS) - 1));
	u32 prop_gain = DSI_PLL_VCO_HZ <= 1900000000ULL ? 8 :
			DSI_PLL_VCO_HZ <= 3000000000ULL ? 10 : 12;
	u32 clk_inv = DSI_PLL_VCO_HZ < 1100000000ULL ? 8 : 0;
	int i, ret;

	/* Reset DSI PHY via DSI controller */
	writel(1, DSI0_BASE + DSI_PHY_RESET);
	udelay(1000);
	writel(0, DSI0_BASE + DSI_PHY_RESET);
	udelay(100);

	/* Wait for REFGEN READY */
	ret = poll_reg_mask(DSI0_PHY_BASE + PHY_CMN_PHY_STATUS, BIT(0), BIT(0), 2000);
	if (ret) {
		printf("dwosplash: DSI PHY REFGEN not ready (status=0x%08x)\n",
		       readl(DSI0_PHY_BASE + PHY_CMN_PHY_STATUS));
		return ret;
	}

	/* PHY common setup (dsi_10nm_phy_enable) */
	writel(BIT(6) | BIT(5), DSI0_PHY_BASE + PHY_CMN_CTRL_0);
	writel(0x00, DSI0_PHY_BASE + PHY_CMN_PLL_CNTRL);
	writel(0x00, DSI0_PHY_BASE + PHY_CMN_RBUF_CTRL);
	writel(0x10, DSI0_PHY_BASE + PHY_CMN_GLBL_CTRL);
	writel(0x59, DSI0_PHY_BASE + PHY_CMN_VREG_CTRL);	/* 400 mV default LDO level */
	writel(0x21, DSI0_PHY_BASE + PHY_CMN_LANE_CFG0);
	writel(0x84, DSI0_PHY_BASE + PHY_CMN_LANE_CFG1);

	/* PHY D-PHY v3 timings */
	writel(0, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(0));
	writel(t->clk_zero, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(1));
	writel(t->clk_prepare, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(2));
	writel(t->clk_trail, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(3));
	writel(t->hs_exit, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(4));
	writel(t->hs_zero, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(5));
	writel(t->hs_prepare, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(6));
	writel(t->hs_trail, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(7));
	writel(t->hs_rqst, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(8));
	writel(3, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(9));	/* ta_go=3, ta_sure=0 */
	writel(4, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(10));	/* ta_get=4 */
	writel(0, DSI0_PHY_BASE + PHY_CMN_TIMING_CTRL(11));

	/* Power up all PHY blocks & lanes; select full-rate standalone mode */
	writel(0x7f, DSI0_PHY_BASE + PHY_CMN_CTRL_0);
	writel(0x1f, DSI0_PHY_BASE + PHY_CMN_LANE_CTRL0);
	writel(0x40, DSI0_PHY_BASE + PHY_CMN_CTRL_2);

	/*
	 * Post-dividers & pclk mux:
	 *   CMN_CLK_CFG0 = (pix_div=12 << 4) | (bit_div=1) = 0xC1
	 *   CMN_CLK_CFG1 = (internal PLL << 2) | (pclk_mux=1, pll_by_2_bit) = 0x01
	 */
	writel((12U << 4) | 1U, DSI0_PHY_BASE + PHY_CMN_CLK_CFG0);
	writel(0x01, DSI0_PHY_BASE + PHY_CMN_CLK_CFG1);

	/* Lane electrical & freeze-I/O release settings */
	for (i = 0; i < 5; i++) {
		writel(0x55, DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_LPTX_STR_CTRL));
		writel(i == 0 ? 0x03 : 0x00, DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_LPRX_CTRL));
		writel(0x00, DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_PIN_SWAP));
		writel(0x88, DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_HSTX_STR_CTRL));
		writel(0x00, DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_CFG0));
		writel(0x00, DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_CFG1));
		writel(0x00, DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_CFG2));
		writel(i == 4 ? 0x80 : 0x00, DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_CFG3));
		writel(0x00, DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_OFFSET_TOP_CTRL));
		writel(0x00, DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_OFFSET_BOT_CTRL));
		writel(tx_dctrl[i], DSI0_PHY_LANE_BASE + PHY_LN(i, PHY_LN_TX_DCTRL));
	}
	writel(0x05, DSI0_PHY_LANE_BASE + PHY_LN(3, PHY_LN_TX_DCTRL));
	writel(0x04, DSI0_PHY_LANE_BASE + PHY_LN(3, PHY_LN_TX_DCTRL));

	/* Enable PLL bias & program 10nm PLL registers (dsi_pll_10nm_vco_prepare) */
	setbits_le32(DSI0_PHY_BASE + PHY_CMN_CTRL_0, BIT(5));
	writel(0xc0, DSI0_PHY_PLL_BASE + PLL_SYSTEM_MUXES);
	udelay(1);

	writel(0x12, DSI0_PHY_PLL_BASE + PLL_CORE_INPUT_OVERRIDE);
	writel(dec, DSI0_PHY_PLL_BASE + PLL_DEC_DIV_START_1);
	writel(frac & 0xff, DSI0_PHY_PLL_BASE + PLL_FRAC_DIV_LOW_1);
	writel((frac >> 8) & 0xff, DSI0_PHY_PLL_BASE + PLL_FRAC_DIV_MID_1);
	writel((frac >> 16) & 0x3, DSI0_PHY_PLL_BASE + PLL_FRAC_DIV_HIGH_1);
	writel(64, DSI0_PHY_PLL_BASE + PLL_LOCKDET_RATE_1);
	writel(0x06, DSI0_PHY_PLL_BASE + PLL_LOCK_DELAY);
	writel(0x10, DSI0_PHY_PLL_BASE + PLL_CMODE);
	writel(clk_inv, DSI0_PHY_PLL_BASE + PLL_CLOCK_INVERTERS);

	/* Hz-independent PLL calibration registers */
	writel(0x80, DSI0_PHY_PLL_BASE + PLL_ANALOG_CTRL_1);
	writel(0x03, DSI0_PHY_PLL_BASE + PLL_ANALOG_CTRL_2);
	writel(0x00, DSI0_PHY_PLL_BASE + PLL_ANALOG_CTRL_3);
	writel(0x00, DSI0_PHY_PLL_BASE + PLL_DSM_DIVIDER);
	writel(0x4e, DSI0_PHY_PLL_BASE + PLL_FEEDBACK_DIVIDER);
	writel(0x40, DSI0_PHY_PLL_BASE + PLL_CALIBRATION);
	writel(0xba, DSI0_PHY_PLL_BASE + PLL_BAND_SEL_CAL_3);
	writel(0x0c, DSI0_PHY_PLL_BASE + PLL_FREQ_DETECT_1);
	writel(0x00, DSI0_PHY_PLL_BASE + PLL_OUTDIV);
	writel(0x00, DSI0_PHY_PLL_BASE + PLL_CORE_OVERRIDE);
	writel(0x08, DSI0_PHY_PLL_BASE + PLL_DIGITAL_TIMERS_2);
	writel(prop_gain, DSI0_PHY_PLL_BASE + PLL_PROP_GAIN_RATE_1);
	writel(0xc0, DSI0_PHY_PLL_BASE + PLL_BAND_SET_RATE_1);
	writel(0xfa, DSI0_PHY_PLL_BASE + PLL_INT_GAIN_IFILT_1);
	writel(0x4c, DSI0_PHY_PLL_BASE + PLL_FL_INT_GAIN_PFILT_1);
	writel(0x80, DSI0_PHY_PLL_BASE + PLL_LOCK_OVERRIDE);
	writel(0x29, DSI0_PHY_PLL_BASE + PLL_PFILT);
	writel(0x3f, DSI0_PHY_PLL_BASE + PLL_IFILT);
	writel(DSI_PLL_OUT_DIV_REG, DSI0_PHY_PLL_BASE + PLL_OUTDIV_RATE);
	dsb();

	/* Start PLL & wait for lock */
	writel(0x01, DSI0_PHY_BASE + PHY_CMN_PLL_CNTRL);
	dsb();
	ret = poll_reg_mask(DSI0_PHY_PLL_BASE + PLL_COMMON_STATUS_1, BIT(0), BIT(0), 5000);
	if (ret) {
		printf("dwosplash: DSI0 PLL lock failed (status=0x%08x)\n",
		       readl(DSI0_PHY_PLL_BASE + PLL_COMMON_STATUS_1));
		return ret;
	}

	/* Enable global clock & resync FIFO */
	setbits_le32(DSI0_PHY_BASE + PHY_CMN_CLK_CFG1, BIT(5));
	writel(0x01, DSI0_PHY_BASE + PHY_CMN_RBUF_CTRL);
	dsb();
	return 0;
}

/* -------------------------------------------------------------------------
 * Panel reset (TLMM NORTH GPIO 6) & DSI0 LP CMD DMA + Video Mode Setup
 * ------------------------------------------------------------------------- */
static void panel_reset_pulse(void)
{
	ulong base = TLMM_BASE + TLMM_NORTH_OFF + TLMM_PANEL_RST_GPIO * TLMM_GPIO_STRIDE;

	/* Post-power-on settle delay matching dwo_240x536_prepare */
	mdelay(20);

	/* Function 0 (GPIO), drive strength 8 mA (3 << 6), output enable (BIT(9)), no pull */
	writel(BIT(9) | (3U << 6), base + TLMM_GPIO_CFG);

	writel(BIT(1), base + TLMM_GPIO_IN_OUT);
	udelay(1500);
	writel(0, base + TLMM_GPIO_IN_OUT);
	udelay(1500);
	writel(BIT(1), base + TLMM_GPIO_IN_OUT);
	mdelay(11);
}

/*
 * The DMA base register has 32 bits, and U-Boot runs above 4 GiB (top of the RAM). Use the reserved
 * splash region (2 MiB), after the framebuffer.
 */
#define DSI_CMD_BUF_SIZE	64
static u8 *const dsi_cmd_buf = (u8 *)(FB_ADDR + 0x100000);

static int dsi_send_dcs(const u8 *payload, size_t len)
{
	u32 pkt_len;
	int ret;

	memset(dsi_cmd_buf, 0xff, DSI_CMD_BUF_SIZE);

	if (len == 1) {
		dsi_cmd_buf[0] = payload[0];
		dsi_cmd_buf[1] = 0x00;
		dsi_cmd_buf[2] = MIPI_DCS_SHORT_WRITE_0;
		dsi_cmd_buf[3] = BIT(7);		/* Last packet */
		pkt_len = 4;
	} else if (len == 2) {
		dsi_cmd_buf[0] = payload[0];
		dsi_cmd_buf[1] = payload[1];
		dsi_cmd_buf[2] = MIPI_DCS_SHORT_WRITE_1;
		dsi_cmd_buf[3] = BIT(7);		/* Last packet */
		pkt_len = 4;
	} else if (len <= DSI_CMD_BUF_SIZE - 4) {
		dsi_cmd_buf[0] = len & 0xff;
		dsi_cmd_buf[1] = (len >> 8) & 0xff;
		dsi_cmd_buf[2] = MIPI_DCS_LONG_WRITE;
		dsi_cmd_buf[3] = BIT(7) | BIT(6);	/* Last + Long packet */
		memcpy(dsi_cmd_buf + 4, payload, len);
		pkt_len = ALIGN(4 + len, 4);
	} else {
		return -EINVAL;
	}

	flush_dcache_range((ulong)dsi_cmd_buf, (ulong)dsi_cmd_buf + DSI_CMD_BUF_SIZE);

	/* Clear pending CMD_DMA_DONE, trigger DMA, poll completion */
	writel(DSI_IRQ_CMD_DMA_DONE, DSI0_BASE + DSI_INTR_CTRL);
	writel((u32)(ulong)dsi_cmd_buf, DSI0_BASE + DSI_DMA_BASE);
	writel(pkt_len, DSI0_BASE + DSI_DMA_LEN);
	writel(1, DSI0_BASE + DSI_TRIG_DMA);
	dsb();

	ret = poll_reg_mask(DSI0_BASE + DSI_INTR_CTRL,
			    DSI_IRQ_CMD_DMA_DONE, DSI_IRQ_CMD_DMA_DONE, 50000);
	writel(DSI_IRQ_CMD_DMA_DONE, DSI0_BASE + DSI_INTR_CTRL);
	if (ret)
		printf("dwosplash: DCS 0x%02x (len=%zu) DMA timeout (status=0x%08x)\n",
		       payload[0], len, readl(DSI0_BASE + DSI_STATUS0));
	return ret;
}

static int dsi_init_and_send_panel_on(const struct dphy_timing *t)
{
	struct dcs_step {
		u8 len;
		u8 delay_ms;
		u8 data[4];
	};
	/* Exact sequence from upstream panel-dwo-240x536.c dwo_240x536_on(), BL=0xA5 */
	static const struct dcs_step seq[] = {
		{ 2,  10, { 0xfe, 0x05 } },
		{ 2,  10, { 0x05, 0x00 } },
		{ 2,  10, { 0x91, 0x00 } },
		{ 2,  10, { 0x00, 0x00 } },
		{ 2,  10, { 0xfe, 0x01 } },
		{ 2,  10, { 0x1c, 0x99 } },
		{ 2,  10, { 0xfe, 0x00 } },
		{ 2,  10, { 0x3a, 0x77 } },				/* Set pixel format RGB888 */
		{ 2,  10, { 0x51, 0x00 } },				/* Brightness 0 before on */
		{ 2,  10, { 0x36, 0x00 } },				/* Set address mode */
		{ 2,  10, { 0x35, 0x01 } },				/* Tear on VHBLANK */
		{ 2,  10, { 0xc2, 0x03 } },
		{ 1, 100, { 0x11 } },					/* Exit sleep mode */
		{ 1, 120, { 0x29 } },					/* Display on */
		{ 3,  10, { 0x51, PANEL_INIT_BRIGHTNESS, PANEL_INIT_BRIGHTNESS } },
	};
	u32 vid_cfg0, trig_ctrl, ha_start, ha_end, va_start, va_end;
	int i, ret;

	/* SW reset DSI0 controller with internal clocks forced on */
	writel(0, DSI0_BASE + DSI_CTRL);
	writel(DSI_CLK_CTRL_ENABLE_ALL, DSI0_BASE + DSI_CLK_CTRL);
	dsb();
	writel(1, DSI0_BASE + DSI_RESET);
	mdelay(1);
	writel(0, DSI0_BASE + DSI_RESET);
	dsb();

	/* Video mode config: Burst mode (2), RGB888 (3), BLLP/EOF LP stop */
	vid_cfg0 = BIT(15) | BIT(12) | (2U << 8) | (3U << 4);
	writel(vid_cfg0, DSI0_BASE + DSI_VID_CFG0);
	writel(0, DSI0_BASE + DSI_VID_CFG1);

	/* Command DMA in Low-Power mode from DDR */
	writel(BIT(28) | BIT(26), DSI0_BASE + DSI_CMD_DMA_CTRL);

	/* SW trigger for DMA, NONE for MDP, block DMA within frame, dedicated TE */
	trig_ctrl = BIT(31) | BIT(12) | 4U;
	writel(trig_ctrl, DSI0_BASE + DSI_TRIG_CTRL);

	/* Clock lane pre/post timings */
	writel(((t->clk_post & 0x3f) << 8) | (t->clk_pre & 0x3f),
	       DSI0_BASE + DSI_CLKOUT_TIMING_CTRL);
	if (t->clk_pre_inc_by_2)
		writel(1, DSI0_BASE + DSI_T_CLK_PRE_EXTEND);
	writel(1, DSI0_BASE + DSI_EOT_PACKET_CTRL);
	writel(0x13ff3fe0, DSI0_BASE + DSI_ERR_INT_MASK0);
	writel(0, DSI0_BASE + DSI_LANE_SWAP_CTRL);
	writel(DSI_CLK_CTRL_ENABLE_ALL, DSI0_BASE + DSI_CLK_CTRL);

	/* Enable DSI controller in command mode (1 data lane + clock lane) for DCS init */
	writel(DSI_CTRL_CLK_EN | DSI_CTRL_LANE0 | DSI_CTRL_CMD_MODE_EN | DSI_CTRL_ENABLE,
	       DSI0_BASE + DSI_CTRL);
	dsb();

	for (i = 0; i < ARRAY_SIZE(seq); i++) {
		ret = dsi_send_dcs(seq[i].data, seq[i].len);
		if (ret)
			return ret;
		if (seq[i].delay_ms)
			mdelay(seq[i].delay_ms);
	}

	/* Program DSI video mode timings (matches dsi_timing_setup) */
	ha_start = PANEL_HTOTAL - (FB_WIDTH + PANEL_HFP);		/* 60 = HSW + HBP */
	ha_end = ha_start + FB_WIDTH;					/* 300 */
	va_start = PANEL_VTOTAL - (FB_HEIGHT + PANEL_VFP);		/* 16 = VSW + VBP */
	va_end = va_start + FB_HEIGHT;					/* 552 */

	writel((ha_end << 16) | ha_start, DSI0_BASE + DSI_ACTIVE_H);
	writel((va_end << 16) | va_start, DSI0_BASE + DSI_ACTIVE_V);
	writel(((PANEL_VTOTAL - 1) << 16) | (PANEL_HTOTAL - 1), DSI0_BASE + DSI_TOTAL);
	writel((PANEL_HSW << 16) | 0, DSI0_BASE + DSI_ACTIVE_HSYNC);
	writel(0, DSI0_BASE + DSI_ACTIVE_VSYNC_HPOS);
	writel((PANEL_VSW << 16) | 0, DSI0_BASE + DSI_ACTIVE_VSYNC_VPOS);

	/* Switch to Video Mode (matches msm_dsi_host_init cont_splash check) */
	writel(DSI_CTRL_CLK_EN | DSI_CTRL_LANE0 | DSI_CTRL_VID_MODE_EN | DSI_CTRL_ENABLE,
	       DSI0_BASE + DSI_CTRL);
	dsb();
	return 0;
}

/* -------------------------------------------------------------------------
 * Splash partition BMP loader -> 0x9D400000 (240x536 XRGB8888)
 * ------------------------------------------------------------------------- */
static void draw_test_bars(void)
{
	static const u32 colors[4] = { 0x00ff0000, 0x0000ff00, 0x000000ff, 0x00ffffff };
	u32 *fb = (u32 *)FB_ADDR;
	u32 x, y;

	for (y = 0; y < FB_HEIGHT; y++) {
		u32 c = colors[(y * 4) / FB_HEIGHT];

		for (x = 0; x < FB_WIDTH; x++)
			fb[y * FB_WIDTH + x] = c;
	}
	flush_dcache_range(FB_ADDR, FB_ADDR + ALIGN(FB_SIZE, ARCH_DMA_MINALIGN));
}

static u32 le32_at(const u8 *p)
{
	return (u32)p[0] | ((u32)p[1] << 8) | ((u32)p[2] << 16) | ((u32)p[3] << 24);
}

static u16 le16_at(const u8 *p)
{
	return (u16)p[0] | ((u16)p[1] << 8);
}

static int load_splash_bmp(bool slot_b)
{
	u8 *buf = (u8 *)env_get_hex("loadaddr", 0);
	struct disk_partition part;
	struct blk_desc *desc = NULL;
	u32 off = slot_b ? SPLASH_SLOT_B_OFF : SPLASH_SLOT_A_OFF;
	u32 blks, bmp_off, comp, x, y, row_stride, dst_x0, dst_y0;
	s32 w, h;
	u16 bpp;
	int dev, bottom_up;
	const u8 *bmp, *pixels;
	u32 *fb = (u32 *)FB_ADDR;

	memset(fb, 0, FB_SIZE);

	if (!buf)
		return -ENOMEM;

	for (dev = 0; dev < 8; dev++) {
		struct blk_desc *d = blk_get_dev("scsi", dev);

		if (d && d->blksz && part_get_info_by_name(d, "splash", &part) >= 0) {
			desc = d;
			break;
		}
	}
	if (!desc) {
		printf("dwosplash: 'splash' partition not found\n");
		return -ENOENT;
	}

	blks = min_t(u32, part.size, SPLASH_MAX_READ / desc->blksz);
	if (blk_dread(desc, part.start, blks, buf) != blks) {
		printf("dwosplash: failed to read splash partition\n");
		return -EIO;
	}
	if (memcmp(buf, DDPH_MAGIC, 5)) {
		printf("dwosplash: missing DDPH v1 magic\n");
		return -EINVAL;
	}

	bmp = buf + off;
	if (bmp[0] != 'B' || bmp[1] != 'M') {
		/* Fallback to slot A if slot B is blank */
		if (slot_b && buf[SPLASH_SLOT_A_OFF] == 'B' && buf[SPLASH_SLOT_A_OFF + 1] == 'M') {
			bmp = buf + SPLASH_SLOT_A_OFF;
		} else {
			printf("dwosplash: no BMP at 0x%x\n", off);
			return -EINVAL;
		}
	}

	bmp_off = le32_at(bmp + 10);
	w = (s32)le32_at(bmp + 18);
	h = (s32)le32_at(bmp + 22);
	bpp = le16_at(bmp + 28);
	comp = le32_at(bmp + 30);
	bottom_up = h > 0;
	if (h < 0)
		h = -h;

	if (bpp != 24 || comp != 0 || w <= 0 || h <= 0 || w > FB_WIDTH || h > FB_HEIGHT) {
		printf("dwosplash: unsupported BMP %dx%d bpp=%u comp=%u\n", w, h, bpp, comp);
		return -EINVAL;
	}

	row_stride = ALIGN((u32)w * 3, 4);
	pixels = bmp + bmp_off;
	dst_x0 = (FB_WIDTH - (u32)w) / 2;
	dst_y0 = (FB_HEIGHT - (u32)h) / 2;

	for (y = 0; y < (u32)h; y++) {
		u32 src_y = bottom_up ? ((u32)h - 1 - y) : y;
		const u8 *src = pixels + src_y * row_stride;
		u32 *dst = fb + (dst_y0 + y) * FB_WIDTH + dst_x0;

		for (x = 0; x < (u32)w; x++) {
			/* BMP is B, G, R -> XRGB8888 (0x00RRGGBB) */
			dst[x] = ((u32)src[2] << 16) | ((u32)src[1] << 8) | (u32)src[0];
			src += 3;
		}
	}

	flush_dcache_range(FB_ADDR, FB_ADDR + ALIGN(FB_SIZE, ARCH_DMA_MINALIGN));
	printf("dwosplash: loaded %dx%d BMP from splash (slot_%c) to 0x%lx\n",
	       w, h, slot_b ? 'b' : 'a', FB_ADDR);
	return 0;
}

/* -------------------------------------------------------------------------
 * DPU 4.0 Single-Pipe Video Scanout (SSPP_DMA0 -> LM_0 -> PP_0 -> INTF_1, CTL_0)
 * ------------------------------------------------------------------------- */
static void start_dpu_scanout(void)
{
	u32 size = (FB_HEIGHT << 16) | FB_WIDTH;
	u32 hsync_start_x = PANEL_HBP + PANEL_HSW;			/* 60 */
	u32 hsync_end_x = PANEL_HTOTAL - PANEL_HFP - 1;			/* 299 */
	u32 display_v_start = (PANEL_VSW + PANEL_VBP) * PANEL_HTOTAL;	/* 5120 */
	u32 display_v_end = (PANEL_VTOTAL - PANEL_VFP) * PANEL_HTOTAL - 1;

	/* SSPP_DMA0 */
	writel(size, DPU_DMA0_BASE + SSPP_SRC_SIZE);
	writel(0, DPU_DMA0_BASE + SSPP_SRC_XY);
	writel(size, DPU_DMA0_BASE + SSPP_OUT_SIZE);
	writel(0, DPU_DMA0_BASE + SSPP_OUT_XY);
	writel((u32)FB_ADDR, DPU_DMA0_BASE + SSPP_SRC0_ADDR);
	writel(FB_STRIDE, DPU_DMA0_BASE + SSPP_SRC_YSTRIDE0);
	writel(0, DPU_DMA0_BASE + SSPP_SRC_YSTRIDE1);
	writel(SSPP_FMT_XRGB8888, DPU_DMA0_BASE + SSPP_SRC_FORMAT);
	writel(SSPP_UNPACK_XRGB8888, DPU_DMA0_BASE + SSPP_SRC_UNPACK_PATTERN);
	writel(0, DPU_DMA0_BASE + SSPP_SRC_OP_MODE);
	writel(0x87, DPU_DMA0_BASE + SSPP_FETCH_CONFIG);
	writel(0x0000000f, DPU_DMA0_BASE + SSPP_DANGER_LUT);
	writel(0x0000fff0, DPU_DMA0_BASE + SSPP_SAFE_LUT);
	writel(0x00000001, DPU_DMA0_BASE + SSPP_QOS_CTRL);

	/* LM_0 */
	writel(0, DPU_LM0_BASE + LM_OP_MODE);
	writel(size, DPU_LM0_BASE + LM_OUT_SIZE);
	writel(0, DPU_LM0_BASE + LM_BORDER_COLOR_0);
	writel(0, DPU_LM0_BASE + LM_BORDER_COLOR_1);
	writel(LM_ALPHA_OPAQUE_FG, DPU_LM0_BASE + LM_BLEND0_CONST_ALPHA);
	writel(LM_BLEND_OPAQUE_FG, DPU_LM0_BASE + LM_BLEND0_OP);

	/* INTF_1 video timing engine */
	writel((PANEL_HTOTAL << 16) | PANEL_HSW, DPU_INTF1_BASE + INTF_HSYNC_CTL);
	writel(PANEL_VTOTAL * PANEL_HTOTAL, DPU_INTF1_BASE + INTF_VSYNC_PERIOD_F0);
	writel(PANEL_VSW * PANEL_HTOTAL, DPU_INTF1_BASE + INTF_VSYNC_PULSE_W_F0);
	writel((hsync_end_x << 16) | hsync_start_x, DPU_INTF1_BASE + INTF_DISPLAY_HCTL);
	writel(display_v_start, DPU_INTF1_BASE + INTF_DISPLAY_V_START_F0);
	writel(display_v_end, DPU_INTF1_BASE + INTF_DISPLAY_V_END_F0);
	writel(0, DPU_INTF1_BASE + INTF_ACTIVE_HCTL);
	writel(0, DPU_INTF1_BASE + INTF_ACTIVE_V_START_F0);
	writel(0, DPU_INTF1_BASE + INTF_ACTIVE_V_END_F0);
	writel(0, DPU_INTF1_BASE + INTF_BORDER_COLOR);
	writel(0, DPU_INTF1_BASE + INTF_UNDERFLOW_COLOR);
	writel(0, DPU_INTF1_BASE + INTF_HSYNC_SKEW);
	writel(0, DPU_INTF1_BASE + INTF_POLARITY_CTL);
	writel(0x3, DPU_INTF1_BASE + INTF_FRAME_LINE_CNT_EN);
	writel(0, DPU_INTF1_BASE + INTF_CONFIG);
	writel(INTF_FMT_RGB888, DPU_INTF1_BASE + INTF_PANEL_FORMAT);

	/* CTL_0: attach DMA0 to LM_0 stage 0, bind INTF_1 video mode, flush, start */
	writel(CTL_MIXER_BORDER_OUT | CTL_DMA0_STAGE0, DPU_CTL0_BASE + CTL_LAYER_LM0);
	writel(0, DPU_CTL0_BASE + CTL_LAYER_EXT_LM0);
	writel(0, DPU_CTL0_BASE + CTL_LAYER_EXT2_LM0);
	writel(0, DPU_CTL0_BASE + CTL_LAYER_EXT3_LM0);
	writel(CTL_INTF1_VID, DPU_CTL0_BASE + CTL_TOP);
	writel(CTL_FLUSH_DMA0 | CTL_FLUSH_LM0 | CTL_FLUSH_CTL | CTL_FLUSH_INTF1,
	       DPU_CTL0_BASE + CTL_FLUSH);
	dsb();
	writel(1, DPU_INTF1_BASE + INTF_TIMING_ENGINE_EN);
	dsb();
}

static void show_status(void)
{
	printf("dwosplash: gdscr=0x%08x dsi_ctrl=0x%08x pll=0x%08x intf1_en=%u frame=%u line=%u\n",
	       readl(DISPCC_BASE + DISP_CC_MDSS_CFG_GDSCR),
	       readl(DSI0_BASE + DSI_CTRL),
	       readl(DSI0_PHY_PLL_BASE + PLL_COMMON_STATUS_1),
	       readl(DPU_INTF1_BASE + INTF_TIMING_ENGINE_EN),
	       readl(DPU_INTF1_BASE + INTF_FRAME_COUNT),
	       readl(DPU_INTF1_BASE + INTF_LINE_COUNT));
}

static int splash_start(bool use_bars, bool slot_b)
{
	struct dphy_timing t;
	int ret;

	splash_step(1);
	ret = enable_power_rails();
	if (ret)
		return ret;
	splash_step(2);
	ret = enable_mdss_clocks();
	if (ret)
		return ret;
	splash_step(3);
	ret = smmu_add_bypass(0x880, 0x8);
	if (!ret)
		ret = smmu_add_bypass(0xc80, 0x8);
	if (ret)
		return ret;
	record[R_DSI_VER] = readl(DSI0_HW_VERSION);
	if (record[R_DSI_VER] >> 28 != 2)
		return -ENODEV;
	splash_step(4);
	calc_dphy_v3_timings(&t);
	ret = enable_dsi_phy_and_pll(&t);
	record[R_PLL] = readl(DSI0_PHY_PLL_BASE + PLL_COMMON_STATUS_1);
	if (ret)
		return ret;
	splash_step(5);
	ret = enable_dsi_link_clocks();
	if (ret)
		return ret;
	splash_step(6);
	panel_reset_pulse();
	ret = dsi_init_and_send_panel_on(&t);
	if (ret)
		return ret;
	splash_step(7);
	if (!use_bars)
		record[R_BMP] = load_splash_bmp(slot_b);
	if (use_bars || record[R_BMP])
		draw_test_bars();
	splash_step(8);
	start_dpu_scanout();
	mdelay(25);		/* more than one frame at 60 Hz */
	record[R_FRAME1] = readl(DPU_INTF1_BASE + INTF_FRAME_COUNT);
	mdelay(40);
	record[R_FRAME2] = readl(DPU_INTF1_BASE + INTF_FRAME_COUNT);
	record[R_LINE] = readl(DPU_INTF1_BASE + INTF_LINE_COUNT);
	record[R_DSI_CTRL] = readl(DSI0_BASE + DSI_CTRL);
	record[R_DSI_ERR] = readl(DSI0_BASE + DSI_ACK_ERR_STATUS);
	record[R_DSI_STATUS] = readl(DSI0_BASE + DSI_FIFO_STATUS);
	return record[R_FRAME1] == record[R_FRAME2] ? -EIO : 0;
}

static int do_dwosplash(struct cmd_tbl *cmdtp, int flag, int argc, char *const argv[])
{
	ulong start_us = timer_get_us();
	bool use_bars = false, slot_b = false;
	int ret;

	if (!IS_ENABLED(CONFIG_ARCH_SNAPDRAGON))
		return CMD_RET_FAILURE;

	if (argc >= 2) {
		if (!strcmp(argv[1], "status")) {
			show_status();
			return CMD_RET_SUCCESS;
		} else if (!strcmp(argv[1], "bars")) {
			use_bars = true;
		} else if (!strcmp(argv[1], "slot_b")) {
			slot_b = true;
		} else if (strcmp(argv[1], "slot_a")) {
			return CMD_RET_USAGE;
		}
	}

	ret = splash_start(use_bars, slot_b);
	record[R_RET] = ret;
	record[R_GDSCR] = readl(DISPCC_BASE + DISP_CC_MDSS_CFG_GDSCR);
	record[R_US] = timer_get_us() - start_us;
	if (ret) {
		/*
		 * Linux takes over a running video stream only. Let it start the display from zero:
		 * no video, and the panel in reset (Linux reads that pin to find an active panel).
		 */
		if (record[R_STEP] >= 6) {
			writel(0, DPU_INTF1_BASE + INTF_TIMING_ENGINE_EN);
			writel(0, DSI0_BASE + DSI_CTRL);
			writel(0, TLMM_BASE + TLMM_NORTH_OFF +
			       TLMM_PANEL_RST_GPIO * TLMM_GPIO_STRIDE + TLMM_GPIO_IN_OUT);
		}
		printf("dwosplash: step %u failed: %d\n", record[R_STEP], ret);
		return CMD_RET_FAILURE;
	}
	show_status();
	return CMD_RET_SUCCESS;
}

U_BOOT_CMD(dwosplash, 2, 0, do_dwosplash,
	   "bring up SDM845 DPU+DSI0 and display comma4 splash BMP",
	   "[slot_a|slot_b|bars|status]");
