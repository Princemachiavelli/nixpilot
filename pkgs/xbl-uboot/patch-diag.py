"""Add a DDR console log and DDR-only boot markers to a U-Boot source tree.

Run from the top of the tree: patch-diag.py
Kept in its own file: inside default.nix the C text at column 0 stops Nix from removing
the indent, and then neither Python nor the here-document end marker is valid.
"""

from pathlib import Path


def sub(path, pairs):
    p = Path(path)
    s = p.read_text()
    for old, new in pairs:
        assert s.count(old) == 1, f"{path}: anchor found {s.count(old)} times: {old!r}"
        s = s.replace(old, new)
    p.write_text(s)


def asm(*lines):
    return "".join(f'\t"\\t{line}\\n"\n' for line in lines)


# Record CurrentEL, SCTLR before the clear, x0 and SP at 0xB03FE020. Reset the console log.
sub(
    "arch/arm/lib/save_prev_bl_data.c",
    [
        (asm("mrs  x1, sctlr_el1"), asm("mrs  x1, sctlr_el1", "mov  x3, x1")),
        (asm("mrs  x1, sctlr_el2"), asm("mrs  x1, sctlr_el2", "mov  x3, x1")),
        (
            asm("str  xzr, [x1]"),
            asm(
                "str  xzr, [x1]",
                "movz x6, #0x8000, lsl #16",
                "add  x6, x6, #0x0ff8",
                "str  xzr, [x6, #0]",
                "str  xzr, [x6, #8]",
                "dc   cvac, x6",
                "movz x6, #0xb03f, lsl #16",
                "movk x6, #0xe020",
                "str  x2, [x6, #0]",
                "str  x3, [x6, #8]",
                "str  x0, [x6, #16]",
                "mov  x3, sp",
                "str  x3, [x6, #24]",
                "dc   cvac, x6",
                "dsb  sy",
            ),
        ),
    ],
)

# Console output goes to DDR at 0x80001000.
sub(
    "drivers/serial/serial_nulldev.c",
    [
        (
            "static int nulldev_serial_putc(struct udevice *dev, const char ch)\n{\n\treturn 0;\n}",
            """static int nulldev_serial_putc(struct udevice *dev, const char ch)
{
\tvolatile unsigned long *posp = (volatile unsigned long *)0x80000ff8UL;
\tunsigned long pos = *posp;

\tif (pos < 60000UL) {
\t\tvolatile char *buf = (volatile char *)0x80001000UL;

\t\tbuf[pos] = ch;
\t\tbuf[pos + 1] = 0;
\t\t*posp = pos + 1;
\t\t/* A watchdog reset loses dirty cache lines. */
\t\tasm volatile("dc civac, %0; dc civac, %1; dc civac, %2; dsb sy"
\t\t\t     : : "r" (&buf[pos]), "r" (&buf[pos + 1]), "r" (posp));
\t}
\treturn 0;
}""",
        )
    ],
)


def mark(stmt):
    return (
        "\t{\n\t\tvolatile u32 *st = (volatile u32 *)0xb03fe000UL;\n\n"
        f"\t\t{stmt}\n"
        "\t\tflush_dcache_range(0xb03fe000UL, 0xb03fe100UL);\n\t}\n"
    )


# No file writes while EFI runs: the Linux start path stays the same as in production.
start = (
    "\tif (!efi_search_obj(image_handle))\n\t\treturn EFI_EXIT(EFI_INVALID_PARAMETER);"
)
ebs = "\t/* Check if ExitBootServices has already been called */"
ret = "\treturn EFI_EXIT(ret);\n}\n\n/**\n * efi_get_next_monotonic_count()"
p = Path("lib/efi_loader/efi_boottime.c")
s = p.read_text()
i = s.index("efi_status_t EFIAPI efi_start_image(")
j = s.index(start, i) + len(start)
s = s[:j] + "\n" + mark("st[5]++;") + s[j:]
p.write_text(s)
sub(
    p,
    [
        ("#include <efi_loader.h>", "#include <cpu_func.h>\n#include <efi_loader.h>"),
        (ebs, mark("st[7] = 0xeb5e0001U;") + ebs),
        (ret, mark("st[6] = 0xeb500000U | ((u32)ret & 0xffffU);") + ret),
    ],
)
