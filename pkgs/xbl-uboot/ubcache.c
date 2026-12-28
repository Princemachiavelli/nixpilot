// SPDX-License-Identifier: GPL-2.0+
/*
 * ubcache - data cache for the U-Boot init before relocation on comma four (SDM845).
 *
 * U-Boot turns the MMU and the data cache on only after relocation. Before that, the driver
 * model reads the full device tree from uncached memory, which takes about 0.5 s.
 *
 * ubcache_enable() uses a small temporary memory map. enable_caches() of mach-snapdragon calls
 * ubcache_disable() first, and then makes the normal map as before.
 *
 * guard_early() (ubdiag.c) arms the hardware watchdog before it calls ubcache_enable().
 */

#include <cpu_func.h>
#include <asm/armv8/mmu.h>
#include <asm/cache.h>
#include <asm/system.h>
#include <linux/compiler.h>
#include <linux/sizes.h>

#define FIRST_RAM_GB	2UL		/* 0x80000000 */
#define LAST_RAM_GB	5UL
#define RAM_END		0x17dfa0000UL	/* do not map more: the CPU can read ahead */
#define ENTRIES		512

/* In .data, because .bss is not usable before relocation. */
static u64 l1[ENTRIES] __aligned(SZ_4K) __section(".data");
static u64 l2[ENTRIES] __aligned(SZ_4K) __section(".data");
static u64 l3[ENTRIES] __aligned(SZ_4K) __section(".data");

void ubcache_enable(void)
{
	const u64 ram = PTE_BLOCK_MEMTYPE(MT_NORMAL) | PTE_BLOCK_INNER_SHARE | PTE_BLOCK_AF;
	const u64 dev = PTE_BLOCK_MEMTYPE(MT_DEVICE_NGNRNE) | PTE_BLOCK_NON_SHARE |
			PTE_BLOCK_AF | PTE_BLOCK_PXN | PTE_BLOCK_UXN;
	const u64 l2_base = LAST_RAM_GB * SZ_1G;
	const u64 l3_base = RAM_END & ~(SZ_2M - 1UL);
	int el = current_el();
	u64 i, a, tcr;

	for (i = 0; i < ENTRIES; i++) {
		a = i * SZ_1G;
		l1[i] = i < FIRST_RAM_GB ? a | dev | PTE_TYPE_BLOCK :
			i < LAST_RAM_GB ? a | ram | PTE_TYPE_BLOCK : 0;
		a = l2_base + i * SZ_2M;
		l2[i] = a < l3_base ? a | ram | PTE_TYPE_BLOCK : 0;
		a = l3_base + i * SZ_4K;
		l3[i] = a < RAM_END ? a | ram | PTE_TYPE_PAGE : 0;
	}
	l1[LAST_RAM_GB] = (ulong)l2 | PTE_TYPE_TABLE;
	l2[(l3_base - l2_base) / SZ_2M] = (ulong)l3 | PTE_TYPE_TABLE;

	/* 36-bit addresses, same as the normal map of this board */
	tcr = TCR_TG0_4K | TCR_SHARED_INNER | TCR_ORGN_WBWA | TCR_IRGN_WBWA | TCR_T0SZ(36);
	if (el == 1)
		tcr |= TCR_EL1_RSVD | (1UL << 32) | TCR_EPD1_DISABLE;
	else
		tcr |= TCR_EL2_RSVD | (1UL << 16);

	invalidate_dcache_all();
	__asm_invalidate_tlb_all();
	set_ttbr_tcr_mair(el, (ulong)l1, tcr, MEMORY_ATTRIBUTES);
	set_sctlr(get_sctlr() | CR_M | CR_C | CR_I);
}

/* Also writes the cache back to memory. */
void ubcache_disable(void)
{
	dcache_disable();
}
