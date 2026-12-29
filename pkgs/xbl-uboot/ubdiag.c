// SPDX-License-Identifier: GPL-2.0+
/*
 * ubdiag - headless boot diagnostic for direct XBL_SC -> U-Boot on comma four (SDM845).
 *
 * The board has no UART, no JTAG and no buttons, so each boot does one step of a fixed
 * plan. The step number is in /UBSTAGE.BIN on the ESP. It survives a cold reset, so a
 * power cycle always moves the plan forward and stage 2 always restores xbl_b.
 *
 *   stage 0: prove that a watchdog bite resets the board (hang on purpose).
 *   stage 1: start Linux.
 *   stage 2: save the ramoops logs, restore xbl_b from the ESP, reset to normal boot.
 *   stage 3+ or any error: go to EDL (9008).
 *
 * The EDL cookie is armed while this command runs, so a hang here ends in EDL.
 *
 * ubguard - automatic fallback for the installed U-Boot. Run it first in bootcmd.
 *
 *   Trial: while /UBTRIAL.BIN exists, each boot adds one to it. Linux deletes the file when
 *   the boot is good. The fourth boot without that restores xbl_b. This also finds a
 *   Linux panic loop, because a normal reset clears DDR but not the file.
 *   Hang: a count in DDR survives a watchdog bite. The fourth start in a row that does not
 *   get to the Linux start restores xbl_b. This needs no UFS writes on a normal boot. DDR
 *   sometimes also survives a normal reset, so the Linux start clears the count.
 *   Early hang: guard_early() runs before the driver model, when UFS is not usable. It arms
 *   the hardware watchdog, so a hang before ubguard resets the board and the start is tried
 *   again. The sixth early start in a row goes to EDL.
 */

#include <blk.h>
#include <command.h>
#include <cpu_func.h>
#include <bootstage.h>
#include <efi_loader.h>
#include <dm.h>
#include <elf.h>
#include <env.h>
#include <event.h>
#include <fs.h>
#include <irq_func.h>
#include <time.h>
#include <part.h>
#include <power/pmic.h>
#include <vsprintf.h>
#include <watchdog.h>
#include <asm/cache.h>
#include <asm/io.h>
#include <linux/arm-smccc.h>
#include <linux/compiler.h>
#include <linux/delay.h>
#include <linux/string.h>
#include <u-boot/crc.h>
#include <u-boot/sha256.h>
#include "../drivers/ufs/ufs.h"

#define ESP_DEV		"0:b"
#define STAGE_FILE	"/UBSTAGE.BIN"
#define IMG_FILE	"/XBLREST.IMG"
#define CRC_FILE	"/XBLREST.CRC"
#define REC_MAGIC	0x54534255U	/* "UBST" */
#define TRIAL_FILE	"/UBTRIAL.BIN"
#define CAP_FILE	"/EFI/UpdateCapsule/xbl-uboot.cap"
#define TRIAL_MAGIC	0x52544255U	/* "UBTR" */
#define MAX_TRIES	3

/* Last 4 KiB of the pmsg zone in ramoops@b0000000. Nothing writes pmsg on this device. */
#define DDR_STATE	0xb03fe000UL
#define DDR_MAGIC	0x55425354U
#define DDR_GUARD	(DDR_STATE + 0x100)
#define GUARD_MAGIC	0x44475542U
#define DDR_EARLY	(DDR_STATE + 0x200)
#define EARLY_MAGIC	0x4c524145U
#define MAX_EARLY	5
#define LOG_BUF		0x80001000UL
#define CONSOLE_ZONE	0xb017eff8UL
#define DMESG_ZONE	0xb0000000UL
#define CMD_DB		0x85fe0000UL

#define APPS_SMMU	0x15000000UL

#define XBL_BLKS	896
#define XBL_SIZE	(XBL_BLKS * 4096)
#define XBL_PHDRS	16
#define XBL_HASHES	0x1028		/* after the 40-byte header of the hash segment, PHDR[1] */

#define TCSR_DLOAD	0x01fd3000UL

#define APSS_WDT	0x17980000UL
#define WDT_RST		0x04
#define WDT_EN		0x08
#define WDT_STS		0x0c
#define WDT_BARK	0x10
#define WDT_BITE	0x14
#define WDT_HZ		32764
#define EARLY_WDT_S	10

/*
 * Start history in DDR: 16 records of 8 words, kept across a watchdog bite. ubguard writes it to
 * /UBGUARD.LOG before a restore. Words of a record: early start count, time of the early
 * start (us), hang count, trial count, progress, time of the last progress (us), watchdog status
 * before U-Boot armed it, last step of dwosplash.
 */
#define DDR_HIST	(DDR_STATE + 0x300)
#define HIST_MAGIC	0x54534948U
#define HIST_NUM	16
#define HIST_SIZE	(0x20 + HIST_NUM * 0x20)
#define LOG_FILE	"/UBGUARD.LOG"
#define CONSOLE_FILE	"/RAMOOPS.LOG"
#define CONSOLE_SIZE	0x40000
#define CONSOLE_MAGIC	0x43474244U	/* "DBGC", then two words: start and size of the ring buffer */
enum { H_EARLY, H_START_US, H_HANGS, H_TRIES, H_PROGRESS, H_LAST_US, H_WDT_STS, H_SPLASH };
#define DLOAD_EDL	0x01

/* Words of /UBSTAGE.BIN */
enum {
	R_MAGIC, R_STAGE, R_BOOTS, R_EDL_RC,
	R_SDI_RC0, R_SDI_RC1,		/* SDI disable result in stage 0 and 1 */
	R_BITE_DDR,			/* stage 1: 1 = DDR kept its data across the bite */
	R_CMDDB,			/* stage 1: command DB magic word, expect 0x0c0330db */
	R_LINUX_DDR,			/* stage 2: 1 = DDR kept its data across the Linux reset */
	R_IMAGES, R_EBS_RET, R_EBS_SEEN,	/* stage 2: EFI markers from DDR */
	R_RESTORE,			/* stage 2: 0x600d = restored, else error step */
	R_ENTRY = 16,			/* 8 words: CurrentEL, SCTLR, x0, SP (64-bit each) */
	R_WORDS = 64,
};

static u32 rec[R_WORDS] __aligned(ARCH_DMA_MINALIGN);

static long scm(u32 svc_cmd, ulong arginfo, ulong a, ulong b, ulong *val)
{
	struct arm_smccc_res res;

	arm_smccc_smc(0xc2000000UL | svc_cmd, arginfo, a, b, 0, 0, 0, 0, &res);
	if (res.a0)
		arm_smccc_smc(0x82000000UL | svc_cmd, arginfo, a, b, 0, 0, 0, 0, &res);
	if (val)
		*val = res.a1;
	return (long)res.a0;
}

/* Write the download-mode cookie and read it back. Returns 0 when it holds @val. */
static int set_cookie(u32 val)
{
	ulong got = ~0UL;
	long rc;

	rc = scm(0x0502, 2, TCSR_DLOAD, val, NULL);
	if (rc)
		return (int)rc;
	rc = scm(0x0501, 1, TCSR_DLOAD, 0, &got);
	if (rc)
		return (int)rc;
	return (u32)got == val ? 0 : -1000;
}

/* TZ debug mode (SDI) can hold the SoC after a watchdog bite. Linux also turns it off. */
static int disable_sdi(void)
{
	return (int)scm(0x0109, 2, 1, 0, NULL);
}

static void __noreturn psci_reset(void)
{
	struct arm_smccc_res res;

	mdelay(200);
	arm_smccc_smc(0x84000009UL, 0, 0, 0, 0, 0, 0, 0, &res);
	for (;;)
		;
}

static void __noreturn to_edl(const char *why)
{
	printf("ubdiag: EDL: %s\n", why);
	set_cookie(DLOAD_EDL);
	psci_reset();
}

static int esp_read(const char *name, void *buf, loff_t max, loff_t *len)
{
	*len = 0;
	if (fs_set_blk_dev("scsi", ESP_DEV, FS_TYPE_FAT))
		return -1;
	return fs_read(name, (ulong)buf, 0, max, len);
}

static int esp_write(const char *name, ulong addr, loff_t size)
{
	loff_t done = 0;

	if (fs_set_blk_dev("scsi", ESP_DEV, FS_TYPE_FAT))
		return -1;
	if (fs_write(name, addr, 0, size, &done) || done != size)
		return -2;
	return 0;
}

/* Save the record, then read it back. The plan must not go on with a stale stage. */
static int save_rec(void *tmp)
{
	loff_t len;

	if (esp_write(STAGE_FILE, (ulong)rec, sizeof(rec)))
		return -1;
	if (esp_read(STAGE_FILE, tmp, sizeof(rec), &len) || len != sizeof(rec))
		return -2;
	return memcmp(tmp, rec, sizeof(rec)) ? -3 : 0;
}

/* Read the fallback image and check it. Returns 0 when it is good. */
static u32 load_fallback(u8 *buf)
{
	loff_t len;
	u32 want;

	if (esp_read(CRC_FILE, buf, 4, &len) || len != 4)
		return 1;
	memcpy(&want, buf, 4);
	if (esp_read(IMG_FILE, buf, XBL_SIZE + 4096, &len) || len != XBL_SIZE)
		return 2;
	if (memcmp(buf, "\177ELF", 4) || crc32(0, buf, XBL_SIZE) != want)
		return 3;
	return 0;
}

/* Not in a header of U-Boot */
int ufshcd_query_attr_retry(struct ufs_hba *hba, enum query_opcode opcode, enum attr_idn idn,
			    u8 index, u8 selector, u32 *attr_val);

/*
 * The boot LUN that the UFS device gives to the boot ROM: 1 = xbl_a (LUN 1), 2 = xbl_b (LUN 2).
 * This U-Boot came from it. The "active" flag in the partition table can be different.
 * Returns 0 when it is not known.
 */
static int boot_lun(void)
{
	struct udevice *dev;
	u32 lun = 0;

	if (uclass_first_device_err(UCLASS_UFS, &dev) ||
	    ufshcd_query_attr_retry(dev_get_uclass_priv(dev), UPIU_QUERY_OPCODE_READ_ATTR,
				    QUERY_ATTR_IDN_BOOT_LU_EN, 0, 0, &lun))
		return 0;
	return lun == 1 || lun == 2 ? lun : 0;
}

/* The partition that this U-Boot came from. @partnum can be NULL. */
static struct blk_desc *find_xbl(struct disk_partition *part, int *partnum, u32 *err)
{
	int lun = boot_lun(), n;
	struct blk_desc *desc = lun ? blk_get_dev("scsi", lun) : NULL;

	*err = 4;
	if (!desc || desc->lun != lun || desc->blksz != 4096)
		return NULL;
	*err = 5;
	n = part_get_info_by_name(desc, lun == 1 ? "xbl_a" : "xbl_b", part);
	if (n < 0 || part->size != XBL_BLKS)
		return NULL;
	if (partnum)
		*partnum = n;
	return desc;
}

/*
 * Check each segment of an XBL image against the SHA-256 table in the image, as XBL_SC and
 * pack-xbl-uboot.py do. The boot ROM does not start a damaged image, and only EDL helps then.
 */
static int xbl_is_intact(const u8 *img)
{
	const Elf64_Ehdr *eh = (const void *)img;
	const Elf64_Phdr *ph = (const void *)(img + sizeof(*eh));
	u8 sum[SHA256_SUM_LEN];
	int i;

	if (memcmp(img, "\177ELF", 4) || eh->e_ident[EI_CLASS] != ELFCLASS64 ||
	    eh->e_phoff != sizeof(*eh) || eh->e_phnum != XBL_PHDRS)
		return 0;
	for (i = 0; i < XBL_PHDRS; i++) {
		if (ph[i].p_offset > XBL_SIZE || ph[i].p_filesz > XBL_SIZE - ph[i].p_offset)
			return 0;
		/* The table has zeros for itself (PHDR[1]) and for empty segments. */
		memset(sum, 0, sizeof(sum));
		if (i != 1 && ph[i].p_filesz)
			sha256_csum_wd(img + ph[i].p_offset, ph[i].p_filesz, sum, CHUNKSZ_SHA256);
		if (memcmp(sum, img + XBL_HASHES + i * SHA256_SUM_LEN, SHA256_SUM_LEN))
			return 0;
	}
	return 1;
}

static u32 restore_xbl(u8 *buf)
{
	u8 *back = buf + 2 * XBL_SIZE;
	struct disk_partition part;
	struct blk_desc *desc;
	u32 rc, i;

	rc = load_fallback(buf);
	if (rc)
		return rc;
	desc = find_xbl(&part, NULL, &rc);
	if (!desc)
		return rc;

	/* 64 KiB writes: the size already proven on this UFS path. FUA is always set. */
	for (i = 0; i < XBL_BLKS; i += 16) {
		schedule();
		if (blk_dwrite(desc, part.start + i, 16, buf + i * 4096) != 16)
			return 6;
	}
	if (blk_dread(desc, part.start, XBL_BLKS, back) != XBL_BLKS)
		return 7;
	return memcmp(buf, back, XBL_SIZE) ? 8 : 0x600d;
}

static void esp_remove(const char *name)
{
	if (fs_set_blk_dev("scsi", ESP_DEV, FS_TYPE_FAT) || fs_unlink(name))
		printf("ubguard: cannot remove %s\n", name);
}

/* 1: the XBL partition already has the fallback image, so a restore cannot help. */
static int fallback_is_installed(u8 *buf)
{
	u8 *back = buf + 2 * XBL_SIZE;
	struct disk_partition part;
	struct blk_desc *desc;
	u32 rc;

	if (load_fallback(buf))
		return 0;
	desc = find_xbl(&part, NULL, &rc);
	return desc && blk_dread(desc, part.start, XBL_BLKS, back) == XBL_BLKS &&
	       !memcmp(buf, back, XBL_SIZE);
}

/* List the stream entries that Linux will find. Read-only. */
static void show_smrs(void)
{
	int i, n;

	if (!IS_ENABLED(CONFIG_ARCH_SNAPDRAGON))
		return;
	n = readl(APPS_SMMU + 0x20) & 0xff;
	for (i = 0; i < n; i++) {
		u32 smr = readl(APPS_SMMU + 0x800 + 4 * i);

		if (smr & BIT(31))
			printf("ubdiag: SMR%d id 0x%04x mask 0x%04x s2cr 0x%08x\n", i,
			       smr & 0xffff, (smr >> 16) & 0x7fff,
			       readl(APPS_SMMU + 0xc00 + 4 * i));
	}
}

static int do_ubdiag(struct cmd_tbl *cmdtp, int flag, int argc, char *const argv[])
{
	volatile u32 *st = (volatile u32 *)DDR_STATE;
	u8 *buf = (u8 *)env_get_hex("loadaddr", 0);
	int edl_rc, ddr_ok, i;
	loff_t len;

	edl_rc = set_cookie(DLOAD_EDL);

	if (!buf || !blk_get_dev("scsi", 0))
		to_edl("no load address or no UFS");
	if (esp_read(STAGE_FILE, buf, sizeof(rec), &len) || len != sizeof(rec))
		to_edl("cannot read " STAGE_FILE);
	memcpy(rec, buf, sizeof(rec));
	if (rec[R_MAGIC] != REC_MAGIC)
		to_edl("bad " STAGE_FILE);

	ddr_ok = st[0] == DDR_MAGIC && st[1] == rec[R_STAGE];
	rec[R_BOOTS]++;
	rec[R_EDL_RC] = edl_rc;
	for (i = 0; i < 8; i++)
		rec[R_ENTRY + i] = st[8 + i];
	printf("ubdiag: stage %u boot %u ddr_ok %d edl_rc %d\n",
	       rec[R_STAGE], rec[R_BOOTS], ddr_ok, edl_rc);

	switch (rec[R_STAGE]) {
	case 0:
		rec[R_SDI_RC0] = disable_sdi();
		rec[R_STAGE] = 1;
		if (save_rec(buf))
			to_edl("cannot save stage 1");
		esp_write("/UB_S0.LOG", LOG_BUF, 0x4000);
		st[0] = DDR_MAGIC;
		st[1] = 1;
		flush_dcache_range(DDR_STATE, DDR_STATE + 0x100);
		set_cookie(0);
		printf("ubdiag: hang on purpose, wait for watchdog bite\n");
		disable_interrupts();
		for (;;)
			;
	case 1:
		rec[R_BITE_DDR] = ddr_ok;
		rec[R_SDI_RC1] = disable_sdi();
		rec[R_STAGE] = 2;
		if (save_rec(buf))
			to_edl("cannot save stage 2");
		/* After the save, so a fault here cannot repeat this stage. */
		rec[R_CMDDB] = *(volatile u32 *)(CMD_DB + 4);
		printf("ubdiag: cmd-db magic 0x%08x sdi_rc %d\n",
		       rec[R_CMDDB], (int)rec[R_SDI_RC1]);
		if (save_rec(buf))
			to_edl("cannot save cmd-db result");
		show_smrs();
		esp_write("/UB_S1.LOG", LOG_BUF, 0x4000);
		st[0] = DDR_MAGIC;
		st[1] = 2;
		st[5] = 0;
		st[6] = 0xdeadbeefU;
		st[7] = 0;
		flush_dcache_range(DDR_STATE, DDR_STATE + 0x100);
		set_cookie(0);
		return 0;
	case 2:
		rec[R_LINUX_DDR] = ddr_ok;
		rec[R_IMAGES] = st[5];
		rec[R_EBS_RET] = st[6];
		rec[R_EBS_SEEN] = st[7];
		esp_write("/RAMOOPS_CON.LOG", CONSOLE_ZONE, 0x40000);
		esp_write("/RAMOOPS_DMESG.LOG", DMESG_ZONE, 0x4c998);
		rec[R_RESTORE] = restore_xbl(buf);
		printf("ubdiag: restore result 0x%x\n", rec[R_RESTORE]);
		if (rec[R_RESTORE] == 0x600d)
			rec[R_STAGE] = 3;
		i = save_rec(buf);
		esp_write("/UB_S2.LOG", LOG_BUF, 0x4000);
		if (rec[R_RESTORE] != 0x600d || i)
			to_edl("restore failed");
		set_cookie(0);
		psci_reset();
	default:
		to_edl("plan is complete, xbl_b restore did not take effect");
	}
	return 0;
}

static void set_hangs(u32 n)
{
	volatile u32 *g = (volatile u32 *)DDR_GUARD;

	g[0] = GUARD_MAGIC;
	g[1] = n;
	g[2] = ~n;
	flush_dcache_range(DDR_GUARD, DDR_GUARD + 0x40);
}

/* Early starts that ended in a watchdog bite before ubguard. In the device tree for Linux. */
u32 ubguard_early_failures;

/* Hang count of this start. In the device tree for Linux. */
u32 ubguard_hangs;

void ubcache_enable(void);

static volatile u32 *hist_rec(void)
{
	volatile u32 *h = (volatile u32 *)DDR_HIST;

	return h + 8 + 8 * ((h[1] - 1) % HIST_NUM);
}

/*
 * Reset reason, raw. In the device tree for Linux.
 * Watchdog status before U-Boot armed the watchdog, and PM8998 PON registers 0x8c0 to 0x8cf.
 */
u32 ubguard_wdt_sts;
u8 ubguard_pon[16];

static void read_reset_reason(void)
{
	struct udevice *pmic;
	int i, v;

	ubguard_wdt_sts = hist_rec()[H_WDT_STS];
	if (!IS_ENABLED(CONFIG_DM_PMIC) || pmic_get("pmic@0", &pmic))
		return;
	for (i = 0; i < sizeof(ubguard_pon); i++) {
		v = pmic_reg_read(pmic, 0x8c0 + i);
		ubguard_pon[i] = v < 0 ? 0 : v;
	}
}

/*
 * 1: the last start ended in a warm reset (watchdog bite), so DDR kept its data. A normal reboot
 * is a hard reset: 0x8c2 = 00 and 0x8c4 = 80. Measured on comma4, see UBOOT2.md.
 */
static int was_warm_reset(void)
{
	return (ubguard_pon[2] & 0x02) && (ubguard_pon[4] & 0x40);
}

/*
 * Save the kernel console of the start that hung. Linux also does this (systemd-pstore), but only
 * when the next start gets to the root file system.
 */
static void save_console(u8 *buf)
{
	const u32 *head = (const u32 *)buf;

	if (!was_warm_reset())
		return;
	memcpy(buf, (void *)CONSOLE_ZONE, CONSOLE_SIZE);
	if (head[0] != CONSOLE_MAGIC || !head[2] || head[2] > CONSOLE_SIZE - 12 || head[1] > head[2])
		return;
	printf("ubguard: save the kernel console after a watchdog bite: %s\n",
	       esp_write(CONSOLE_FILE, (ulong)buf, CONSOLE_SIZE) ? "failed" : "ok");
}

/* Progress bits: 1 ubguard, 2 trial file read, 4 trial file written, 8 board, 16 dtb */
void ubguard_progress(u32 bit)
{
	volatile u32 *r = hist_rec();

	if (*(volatile u32 *)DDR_HIST != HIST_MAGIC)
		return;
	r[H_PROGRESS] |= bit;
	r[H_LAST_US] = timer_get_boot_us();
	flush_dcache_range(DDR_HIST, DDR_HIST + ALIGN(HIST_SIZE, ARCH_DMA_MINALIGN));
}

/* The step of dwosplash that starts now. After a hang, /UBGUARD.LOG shows where it stopped. */
void ubguard_splash_step(u32 step)
{
	if (*(volatile u32 *)DDR_HIST == HIST_MAGIC)
		hist_rec()[H_SPLASH] = step;
	ubguard_progress(0);
}

static void set_early(volatile u32 *e, u32 n)
{
	e[0] = EARLY_MAGIC;
	e[1] = n;
	e[2] = ~n;
}

/*
 * Runs before relocation with the MMU and the data cache off: no writes to static data here.
 * The watchdog driver arms the watchdog again (30 s) at the end of the U-Boot init.
 */
static int guard_early(void)
{
	volatile u32 *e = (volatile u32 *)DDR_EARLY;
	volatile u32 *h = (volatile u32 *)DDR_HIST;
	volatile u32 *r;
	u32 n = 1, sts;
	int i;

	disable_sdi();
	sts = readl(APSS_WDT + WDT_STS);
	writel(0, APSS_WDT + WDT_EN);
	writel(1, APSS_WDT + WDT_RST);
	writel((EARLY_WDT_S - 1) * WDT_HZ, APSS_WDT + WDT_BARK);
	writel(EARLY_WDT_S * WDT_HZ, APSS_WDT + WDT_BITE);
	writel(1, APSS_WDT + WDT_EN);

	if (e[0] == EARLY_MAGIC && e[1] == ~e[2])
		n = e[1] + 1;
	set_early(e, n);
	if (h[0] != HIST_MAGIC || h[2] != ~h[1]) {
		for (i = 0; i < HIST_SIZE / 4; i++)
			h[i] = 0;
		h[0] = HIST_MAGIC;
	}
	h[1]++;
	h[2] = ~h[1];
	r = hist_rec();
	for (i = 0; i < 8; i++)
		r[i] = 0;
	r[H_EARLY] = n;
	r[H_START_US] = timer_get_boot_us();
	r[H_WDT_STS] = sts;
	if (n > MAX_EARLY) {
		set_early(e, 0);
		set_cookie(DLOAD_EDL);
		psci_reset();
	}
	/* After all uncached writes. The driver model init is slow without caches. */
	ubcache_enable();
#ifdef UBGUARD_TEST_EARLY_CRASH
	asm volatile("brk #0");
#endif
#ifdef UBGUARD_TEST_EARLY_HANG
	/* The watchdog must end this. If it does not, the boot goes on after 40 s. */
	if (n == 1) {
		u64 end = get_ticks() + 40ULL * get_tbclk();

		while (get_ticks() < end)
			;
	}
#endif
	return 0;
}
EVENT_SPY_SIMPLE(EVT_FSP_INIT_F, guard_early);

/* systemd-boot starts Linux next: this start did not hang. */
void ubguard_linux_start(void)
{
	set_hangs(0);
	ubguard_progress(16);
}

static int do_ubguard(struct cmd_tbl *cmdtp, int flag, int argc, char *const argv[])
{
	volatile u32 *g = (volatile u32 *)DDR_GUARD;
	volatile u32 *e = (volatile u32 *)DDR_EARLY;
	u32 *trial = (u32 *)rec;
	u8 *buf = (u8 *)env_get_hex("loadaddr", 0);
	u32 hangs = 1, tries = 0, rc;
	loff_t len;

	/* A bite must reset the SoC, also when a later step hangs. */
	disable_sdi();
	if (e[0] == EARLY_MAGIC && e[1] == ~e[2] && e[1])
		ubguard_early_failures = e[1] - 1;
	set_early(e, 0);
	flush_dcache_range(DDR_EARLY, DDR_EARLY + 0x40);
	if (g[0] == GUARD_MAGIC && g[1] == ~g[2])
		hangs = g[1] + 1;
	set_hangs(hangs);
	ubguard_hangs = hangs;
	hist_rec()[H_HANGS] = hangs;
	ubguard_progress(1);
	read_reset_reason();

	if (!buf)
		return CMD_RET_FAILURE;
	if (!esp_read(TRIAL_FILE, buf, 64, &len) && len == 64) {
		ubguard_progress(2);
		memcpy(trial, buf, 64);
		if (trial[0] == TRIAL_MAGIC) {
			tries = ++trial[1];
			if (esp_write(TRIAL_FILE, (ulong)trial, 64))
				printf("ubguard: cannot save the trial count\n");
			else
				ubguard_progress(4);
			hist_rec()[H_TRIES] = tries;
			ubguard_progress(0);
		}
	}
	save_console(buf);
	printf("ubguard: start %u, trial boot %u\n", hangs, tries);
	if (hangs <= MAX_TRIES && tries <= MAX_TRIES)
		return CMD_RET_SUCCESS;

	/* A copy: the DMA buffer must be cache aligned and stable. */
	memcpy(buf, (void *)DDR_HIST, HIST_SIZE);
	if (esp_write(LOG_FILE, (ulong)buf, HIST_SIZE))
		printf("ubguard: cannot save the start history\n");
	if (fallback_is_installed(buf)) {
		printf("ubguard: the fallback is already installed\n");
		if (tries)
			esp_remove(TRIAL_FILE);
		if (hangs > 2 * MAX_TRIES)
			to_edl("the fallback hangs too");
		return CMD_RET_SUCCESS;
	}
	rc = restore_xbl(buf);
	printf("ubguard: restore result 0x%x\n", rc);
	if (rc == 0x600d) {
		/* The fallback is also a U-Boot with ubguard: the trial must end here. */
		esp_remove(TRIAL_FILE);
		set_hangs(0);
		psci_reset();
	}
	/* Errors 1 to 5 come before the first write, so the partition still has this U-Boot. */
	if (rc >= 6 || hangs > 2 * MAX_TRIES || tries > 2 * MAX_TRIES)
		to_edl("cannot restore the fallback");
	return CMD_RET_FAILURE;
}

#if IS_ENABLED(CONFIG_EFI_CAPSULE_ON_DISK)
extern struct efi_fw_image fw_images[];

static void drop_capsule(const char *why)
{
	printf("ubcap: capsule removed: %s\n", why);
	esp_remove(CAP_FILE);
}

/*
 * Make @cur (the image in the boot LUN now) the fallback. It runs, and no trial is open, so it works.
 * After a power cut in the middle, the CRC is wrong and the boot LUN still has this image.
 */
static int save_fallback(u8 *buf, u8 *cur)
{
	if (!load_fallback(buf) && !memcmp(buf, cur, XBL_SIZE))
		return 0;
	rec[0] = crc32(0, cur, XBL_SIZE);
	if (esp_write(IMG_FILE, (ulong)cur, XBL_SIZE) || esp_write(CRC_FILE, (ulong)rec, 4))
		return -1;
	if (load_fallback(buf) || memcmp(buf, cur, XBL_SIZE))
		return -2;
	printf("ubcap: saved this image as the fallback\n");
	return 0;
}

/*
 * NixOS writes a capsule with the complete XBL image to the ESP at each switch. bootefi installs it
 * (the EFI capsule-on-disk code of U-Boot) in the active boot LUN, then resets. Decide here if it
 * must: remove it when the LUN already has this image, when it is damaged (the EFI code does not
 * check that), or when there is no usable fallback.
 * Before an update, save the installed image as the fallback (the last working U-Boot) and start a
 * trial, so that ubguard can restore it. While a trial is open, the installed image is not proven:
 * keep the older fallback.
 */
static int do_ubcap(struct cmd_tbl *cmdtp, int flag, int argc, char *const argv[])
{
	u8 *buf = (u8 *)env_get_hex("loadaddr", 0);
	u8 *back = buf + 2 * XBL_SIZE;
	static char target[32];
	struct disk_partition part;
	struct blk_desc *desc;
	int partnum;
	loff_t len;
	u32 rc;

	fw_images[0].fw_name = u"UBOOT_XBL_PARTITION";
	if (!buf || esp_read(CAP_FILE, buf, 2 * XBL_SIZE, &len))
		return CMD_RET_SUCCESS;

	/* The image is the last part of the capsule. */
	if (len <= XBL_SIZE || len > XBL_SIZE + 4096 ||
	    memcmp(buf + len - XBL_SIZE, "\177ELF", 4)) {
		drop_capsule("not a complete xbl_b image");
		return CMD_RET_SUCCESS;
	}
	desc = find_xbl(&part, &partnum, &rc);
	if (!desc || blk_dread(desc, part.start, XBL_BLKS, back) != XBL_BLKS) {
		drop_capsule("cannot read the installed image");
		return CMD_RET_SUCCESS;
	}
	if (!memcmp(buf + len - XBL_SIZE, back, XBL_SIZE)) {
		drop_capsule("already installed");
		return CMD_RET_SUCCESS;
	}
	if (!xbl_is_intact(buf + len - XBL_SIZE)) {
		drop_capsule("damaged image");
		return CMD_RET_SUCCESS;
	}
	if (!esp_read(TRIAL_FILE, rec, 64, &len) && len == 64 && rec[0] == TRIAL_MAGIC)
		rc = load_fallback(buf);
	else
		rc = save_fallback(buf, back);
	if (rc) {
		drop_capsule("no good fallback image");
		return CMD_RET_SUCCESS;
	}
	memset(rec, 0, 64);
	rec[0] = TRIAL_MAGIC;
	if (esp_write(TRIAL_FILE, (ulong)rec, 64)) {
		drop_capsule("cannot start a trial");
		return CMD_RET_SUCCESS;
	}
	/* qcom_configure_capsule_updates() uses the "active" flag, which can be the other slot. */
	snprintf(target, sizeof(target), "scsi %d=u-boot.bin part %d", desc->devnum, partnum);
	update_info.dfu_string = target;
	printf("ubcap: install the capsule in %s\n", part.name);
	return CMD_RET_SUCCESS;
}

U_BOOT_CMD(ubcap, 1, 0, do_ubcap, "check the U-Boot update capsule on the ESP", "");
#endif

#if IS_ENABLED(CONFIG_CMD_USB_MASS_STORAGE)
#define UMS_LIMIT_MS	(5 * 60 * 1000)

/*
 * `ums` asks this while it waits for the host. It has no time limit of its own and it feeds the
 * watchdog, so without a host only a power cut would end it. 0 ends `ums`, then bootcmd resets.
 */
int g_dnl_board_usb_cable_connected(void)
{
	static ulong start;

	if (!start)
		start = get_timer(0);
	return get_timer(start) < UMS_LIMIT_MS;
}
#endif

U_BOOT_CMD(ubdiag, 1, 0, do_ubdiag, "staged headless boot diagnostic", "");
U_BOOT_CMD(ubguard, 1, 0, do_ubguard, "restore the last working U-Boot after repeated failed boots", "");
