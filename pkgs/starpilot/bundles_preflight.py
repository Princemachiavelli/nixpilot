#!/usr/bin/env python3
"""StarPilot's own checks of its vendored runtime programs (pkgs/starpilot/bundles.nix) on a device tree.

Usage: bundles_preflight.py <device tree>

- galaxy/frpc_asset.py: bundled_frpc_path() starts frpc only as a regular executable file with the pinned
  SHA-256 (the machine is the device's, linux aarch64).
- soloist/bluealsa_runtime.py: validate() (VERSION 5.0.0, SHA256SUMS, ARM64 ELF, executable).
- soloist/backend.py: bundle_ready() and can_switch() (pulseaudio, pactl, modules/), the four modules it loads.
- The libraries that programs of the OS load: the PulseAudio client libraries (Soloist, a foreign binary with the
  loader and glibc of the OS, loads them with LD_LIBRARY_PATH) and the BlueALSA ALSA plugins (arecord of the OS
  loads them), and everything they load through RUNPATH: no symbol versions newer than the OS has (AGNOS 20 is
  Ubuntu 24.04: glibc 2.39, libgcc_s of GCC 14). The libraries that the process already has by soname (glibc; for
  the plugins, libasound of the OS) are not loaded again.
"""

import platform
import sys
from pathlib import Path

from elftools.elf.dynamic import DynamicSection
from elftools.elf.elffile import ELFFile
from elftools.elf.gnuversions import GNUVerNeedSection

tree = Path(sys.argv[1])
sys.path.insert(0, str(tree))
platform.system = lambda: "Linux"
platform.machine = lambda: "aarch64"

from openpilot.starpilot.galaxy import frpc_asset
from openpilot.starpilot.soloist import backend, bluealsa_runtime

failed = []


def check(ok, what):
    print(("ok    " if ok else "FAIL  ") + what)
    if not ok:
        failed.append(what)


check(
    frpc_asset.bundled_frpc_path() is not None,
    f"frpc {frpc_asset.FRPC_VERSION}: bundled_frpc_path()",
)
try:
    bluealsa_runtime.validate()
    check(True, "BlueALSA: validate()")
except RuntimeError as e:
    check(False, f"BlueALSA: validate(): {e}")
root = backend.SERVER_ROOT
check(
    backend.bundle_ready(root) and backend.can_switch(root),
    "PulseAudio: bundle_ready(), can_switch()",
)
for m in ("alsa-sink", "native-protocol-unix", "null-sink", "pipe-sink"):
    check((root / "modules" / f"module-{m}.so").is_file(), f"PulseAudio: module-{m}")

GLIBC = {
    "libc.so.6",
    "libm.so.6",
    "libmvec.so.1",
    "libpthread.so.0",
    "libdl.so.2",
    "librt.so.1",
    "ld-linux-aarch64.so.1",
}
LIMITS = {"GLIBC": (2, 39), "GCC": (14,)}


def elf_info(path):
    with open(path, "rb") as f:
        elf = ELFFile(f)
        needed, runpath, versions = [], [], set()
        for section in elf.iter_sections():
            if isinstance(section, DynamicSection):
                for tag in section.iter_tags():
                    if tag.entry.d_tag == "DT_NEEDED":
                        needed.append(tag.needed)
                    elif tag.entry.d_tag in ("DT_RUNPATH", "DT_RPATH"):
                        runpath += (
                            tag.runpath
                            if tag.entry.d_tag == "DT_RUNPATH"
                            else tag.rpath
                        ).split(":")
            elif isinstance(section, GNUVerNeedSection):
                for _, aux in section.iter_versions():
                    versions |= {a.name for a in aux}
        return needed, runpath, versions


seen, worst = set(), {}
queue = [(p.resolve(), GLIBC) for p in (root / "lib").iterdir()]
queue += [
    (p.resolve(), GLIBC | {"libasound.so.2"})
    for p in (bluealsa_runtime.ROOT / "lib").iterdir()
]
while queue:
    path, provided = queue.pop()
    if path in seen:
        continue
    seen.add(path)
    needed, runpath, versions = elf_info(path)
    for v in versions:
        family, _, number = v.partition("_")
        if family in LIMITS and number[:1].isdigit():
            key = tuple(int(x) for x in number.split("."))
            if key > worst.get(family, ((0,), None))[0]:
                worst[family] = (key, path.name)
    for name in needed:
        if name in provided:
            continue
        found = next(
            (Path(d) / name for d in runpath if (Path(d) / name).exists()), None
        )
        check(found is not None, f"{path.name}: {name} in its RUNPATH")
        if found:
            queue.append((found.resolve(), provided))
for family, limit in LIMITS.items():
    key, lib = worst.get(family, ((0,), "-"))
    check(
        key <= limit,
        f"libraries for the OS ({len(seen)} files): newest {family}_{'.'.join(map(str, key))} ({lib}), "
        f"the OS has {family}_{'.'.join(map(str, limit))}",
    )

print("bundles preflight", "failed" if failed else "ok")
sys.exit(1 if failed else 0)
