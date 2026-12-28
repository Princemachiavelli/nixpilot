// SPDX-License-Identifier: GPL-2.0+
/*
 * qupfw - load QUPv3 serial engine firmware before Linux starts (SDM845).
 *
 * Stock XBL_Core (GpiDxe) loads the "qupfw" partition. When U-Boot replaces XBL_Core,
 * nothing does it, and Linux then fails on SPI (panda), I2C (touch) and UART (Bluetooth)
 * with "firmware load failed ret: -22".
 *
 * drivers/misc/qcom_geni.c cannot do it on SDM845: it writes SE_GENI_CLK_CTRL (SE + 0x2000)
 * itself. TrustZone blocks that page for the non-secure world, and the write hangs the CPU.
 * The same is true for the "firmware-name" loader in Linux.
 *
 * GpiDxe gives the image to TrustZone with the normal PIL calls and peripheral ID 0x13.
 * TrustZone checks the signature and loads all serial engines. This command does the same.
 */

#include <blk.h>
#include <command.h>
#include <cpu_func.h>
#include <elf.h>
#include <env.h>
#include <part.h>
#include <dm/ofnode.h>
#include <asm/io.h>
#include <linux/arm-smccc.h>
#include <linux/delay.h>
#include <linux/sizes.h>
#include <linux/string.h>

#define PAS_QUPFW		0x13
#define SCM_PIL(cmd)		(0x42000200UL | (cmd))
#define PAS_INIT_IMAGE		SCM_PIL(1)
#define PAS_MEM_SETUP		SCM_PIL(2)
#define PAS_AUTH_AND_RESET	SCM_PIL(5)
#define PAS_SHUTDOWN		SCM_PIL(6)
#define ARGS_VAL_RW		0x82
#define SCM_INTERRUPTED		1

#define PF_TYPE_MASK		(7 << 24)
#define PF_TYPE_HASH		(2 << 24)

/* The image buffers. TrustZone can lock these pages, so keep them away from U-Boot. */
#define META_MAX		SZ_64K
#define IMG_MAX			SZ_128K

/* GCC clock votes, only for the check at the end. */
#define GCC_QUP_VOTE		0x0015200cUL
#define QUP_VOTES		GENMASK(29, 6)
#define SE_FW_REVISION_RO	0x68

static long pas_call(ulong fn, ulong arginfo, ulong a1, ulong a2)
{
	struct arm_smccc_quirk quirk = { .id = ARM_SMCCC_QUIRK_QCOM_A6 };
	struct arm_smccc_res res;
	ulong a0 = fn;

	quirk.state.a6 = 0;
	do {
		arm_smccc_smc_quirk(a0, arginfo, PAS_QUPFW, a1, a2, 0, quirk.state.a6, 0, &res,
				    &quirk);
		if (res.a0 == SCM_INTERRUPTED)
			a0 = res.a0;
	} while (res.a0 == SCM_INTERRUPTED);

	/* a1 is the result of the service when the call itself is good */
	return res.a0 ? (long)res.a0 : (long)res.a1;
}

static ulong read_qupfw(void *buf)
{
	static const char *const names[] = { "qupfw_a", "qupfw_b" };
	struct disk_partition part;
	struct blk_desc *desc;
	int dev, i;

	for (i = 0; i < ARRAY_SIZE(names); i++) {
		for (dev = 0; dev < 8; dev++) {
			desc = blk_get_dev("scsi", dev);
			if (!desc || part_get_info_by_name(desc, names[i], &part) < 0 ||
			    part.size * part.blksz > IMG_MAX)
				continue;
			if (blk_dread(desc, part.start, part.size, buf) == part.size &&
			    !memcmp(buf, ELFMAG, SELFMAG))
				return part.size * part.blksz;
		}
	}
	return 0;
}

/* Copy the ELF header and the hash segment to @meta. Returns the first LOAD offset. */
static ulong split_image(const void *img, ulong size, void *meta)
{
	const Elf32_Ehdr *eh = img;
	const Elf32_Phdr *ph = img + sizeof(*eh);
	const Elf32_Phdr *hash = NULL;
	ulong first = 0;
	int i;

	if (eh->e_ident[EI_CLASS] != ELFCLASS32 || eh->e_phoff != sizeof(*eh) ||
	    eh->e_phnum < 2 || eh->e_phnum > 100)
		return 0;
	for (i = 0; i < eh->e_phnum; i++) {
		if (ph[i].p_offset > size || ph[i].p_filesz > size - ph[i].p_offset)
			return 0;
		if ((ph[i].p_flags & PF_TYPE_MASK) == PF_TYPE_HASH)
			hash = &ph[i];
		else if (ph[i].p_type == PT_LOAD && !first)
			first = ph[i].p_offset;
	}
	if (!hash || !first || ph[0].p_filesz + hash->p_filesz > META_MAX)
		return 0;

	memset(meta, 0, META_MAX);
	memcpy(meta, img, ph[0].p_filesz);
	memcpy(meta + ph[0].p_filesz, img + hash->p_offset, hash->p_filesz);
	return first;
}

/* Print the protocol of each enabled serial engine. Returns how many are not loaded. */
static int check_engines(void)
{
	u32 votes = readl(GCC_QUP_VOTE), proto;
	ofnode wrap, node;
	int bad = 0;

	writel(votes | QUP_VOTES, GCC_QUP_VOTE);
	udelay(200);
	ofnode_for_each_compatible_node(wrap, "qcom,geni-se-qup") {
		if (!ofnode_is_enabled(wrap))
			continue;
		ofnode_for_each_subnode(node, wrap) {
			if (!ofnode_is_enabled(node))
				continue;
			proto = readl(ofnode_get_addr(node) + SE_FW_REVISION_RO) >> 8 & 0xff;
			printf("qupfw: %s protocol %u\n", ofnode_get_name(node), proto);
			if (proto == 0xff)
				bad++;
		}
	}
	writel(votes, GCC_QUP_VOTE);

	return bad;
}

static int do_qupfw(struct cmd_tbl *cmdtp, int flag, int argc, char *const argv[])
{
	ulong base = env_get_hex("loadaddr", 0);
	long init, setup = -1, auth = -1, down = -1;
	void *meta, *img;
	ulong size, first;

	if (!IS_ENABLED(CONFIG_ARCH_SNAPDRAGON) || !base)
		return CMD_RET_FAILURE;

	meta = (void *)ALIGN(base, SZ_64K);
	img = meta + META_MAX;
	size = read_qupfw(img);
	first = size ? split_image(img, size, meta) : 0;
	if (!first) {
		printf("qupfw: no usable qupfw partition\n");
		return CMD_RET_FAILURE;
	}
	flush_dcache_range((ulong)meta, (ulong)img + IMG_MAX);

	init = pas_call(PAS_INIT_IMAGE, ARGS_VAL_RW, (ulong)meta, 0);
	if (!init)
		setup = pas_call(PAS_MEM_SETUP, 3, (ulong)img + first, size - first);
	if (!setup)
		auth = pas_call(PAS_AUTH_AND_RESET, 1, 0, 0);
	/* The engines keep the firmware. This gives the memory back. */
	if (!init)
		down = pas_call(PAS_SHUTDOWN, 1, 0, 0);
	printf("qupfw: init %ld setup %ld auth %ld shutdown %ld\n", init, setup, auth, down);

	return check_engines() || auth ? CMD_RET_FAILURE : CMD_RET_SUCCESS;
}

U_BOOT_CMD(qupfw, 1, 0, do_qupfw, "load QUPv3 serial engine firmware", "");
