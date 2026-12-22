"""Static comparison of AGNOS (the release of the openpilot pin) with the NixOS replacement. Writes Markdown.

Usage: compare.py <json with the paths and config values>
"""

import json
import os
import subprocess
import sys
from pathlib import Path

A = json.loads(Path(sys.argv[1]).read_text())
ref = Path(A["reference"])
GiB, MiB = 2**30, 2**20


def du_store(path):
    return int(
        subprocess.run(
            ["du", "-sb", path], capture_output=True, text=True, check=True
        ).stdout.split()[0]
    )


closure = {
    p: du_store(p) for p in Path(A["closureInfo"], "store-paths").read_text().split()
}
A["closureSize"] = sum(closure.values())
A["largest"] = sorted(closure.items(), key=lambda x: -x[1])[:15]


def bootimg(path):
    out = subprocess.run(
        ["unpack_bootimg", "--boot_img", path, "--out", os.environ["TMPDIR"] + "/b"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {
        k.strip(): v.strip()
        for k, _, v in (l.partition(":") for l in out.splitlines())
        if v
    }


def du(path):
    return int(
        subprocess.run(
            ["du", "-sbL", path], capture_output=True, text=True, check=True
        ).stdout.split()[0]
    )


def row(*cells):
    print("| " + " | ".join(str(c) for c in cells) + " |")


def table(header, rows):
    row(*header)
    row(*["---"] * len(header))
    for r in rows:
        row(*r)
    print()


print(f"# AGNOS {(ref / 'VERSION').read_text().strip()} and NixOS: static comparison\n")
print(
    "Made by `nix build .#agnos-compare-<patchset>` from the AGNOS images in openpilot's `agnos.json` and the NixOS "
    "build. Nothing in this report was run on a device.\n"
)

# --- sizes
fs = {
    k.strip(): v.strip()
    for k, _, v in (
        l.partition(":") for l in (ref / "dumpe2fs.txt").read_text().splitlines()
    )
}
agnos_fs = int(fs["Block count"]) * int(fs["Block size"])
agnos_used = agnos_fs - int(fs["Free blocks"]) * int(fs["Block size"])
nix_img = os.path.getsize(A["systemImg"])
print("## System partition\n")
table(
    ["", "AGNOS", "NixOS"],
    [
        [
            "partition (system_a, system_b)",
            f"{A['partition'] / GiB:.1f} GiB",
            f"{A['partition'] / GiB:.1f} GiB",
        ],
        ["file system image", f"{agnos_fs / GiB:.2f} GiB", f"{nix_img / GiB:.2f} GiB"],
        [
            "used",
            f"{agnos_used / GiB:.2f} GiB",
            f"{A['closureSize'] / GiB:.2f} GiB (Nix closure)",
        ],
        [
            "fits in the partition",
            "yes",
            "yes" if nix_img < A["partition"] else "**no**",
        ],
    ],
)

print("Largest parts:\n")
venv = sum(
    int(l.split("\t")[2])
    for l in (ref / "manifest.tsv").read_text().splitlines()
    if l.split("\t")[3].startswith("./usr/local/venv/") and l[0] == "f"
)
table(
    ["AGNOS", "size", "NixOS", "size"],
    [
        [
            "/usr/local/venv (openpilot Python)",
            f"{venv / MiB:.0f} MiB",
            "openpilot-device-python",
            f"{du(A['python']) / MiB:.0f} MiB",
        ],
        [
            "(openpilot: installed to /data at setup)",
            "-",
            "openpilot-device (in the image)",
            f"{du(A['openpilot']) / MiB:.0f} MiB",
        ],
        [
            "Qualcomm userspace and firmware",
            "",
            "agnos-vendor",
            f"{(du(A['vendor']) + du(A.get('vendorBin', A['vendor']))) / MiB:.0f} MiB",
        ],
        [
            "kernel (boot.img)",
            f"{os.path.getsize(A['agnosBoot']) / MiB:.1f} MiB",
            "boot.img",
            f"{os.path.getsize(A['nixBoot']) / MiB:.1f} MiB",
        ],
    ],
)
print("Largest store paths of the NixOS system:\n")
table(
    ["store path", "size"],
    [[f"`{p.split('-', 1)[1]}`", f"{s / MiB:.0f} MiB"] for p, s in A["largest"]],
)

# --- boot.img
a, n = bootimg(A["agnosBoot"]), bootimg(A["nixBoot"])
print("## boot.img\n")
keys = [
    "boot image header version",
    "page size",
    "kernel load address",
    "kernel tags load address",
    "ramdisk size",
    "kernel_size",
    "command line args",
]
table(
    ["field", "AGNOS", "NixOS", "same"],
    [
        [
            k,
            f"`{a.get(k)}`",
            f"`{n.get(k)}`",
            "yes" if a.get(k) == n.get(k) else "**no**",
        ]
        for k in keys
    ],
)
print(
    f"Kernel: the same source and `tici_defconfig` (agnos-kernel-sdm845 {A['kernelRev'][:8]}). AGNOS builds it "
    f"with comma's aarch64 GCC; Nix with `{A['kernelCompiler']}`.\n"
)

# --- units
agnos_units = sorted(
    {l.split("\t")[1] for l in (ref / "enabled-units.tsv").read_text().splitlines()}
)
nix_units = set()
for wants in Path(A["toplevel"], "etc/systemd/system").glob("*.wants"):
    nix_units |= {u.name for u in wants.iterdir()}
print("## Enabled units\n")
table(
    ["AGNOS unit", "NixOS"],
    [
        [u, "yes" if u in nix_units else A["unitNotes"].get(u, "**missing**")]
        for u in agnos_units
    ],
)

# --- vendor blobs
print("## Qualcomm userspace (from the AGNOS image)\n")
vendor = Path(A["vendor"])
rows = []
for p in sorted((ref / "rootfs/usr/lib/aarch64-linux-gnu").iterdir()):
    rows.append(
        [f"`{p.name}`", "yes" if (vendor / "lib" / p.name).exists() else "**missing**"]
    )
for d in ("usr/sbin", "usr/bin"):
    vendor_bin = Path(A.get("vendorBin", A["vendor"]))
    for p in sorted((ref / "rootfs" / d).iterdir()):
        rows.append(
            [
                f"`/{d}/{p.name}`",
                "yes" if (vendor_bin / "bin" / p.name).exists() else "**missing**",
            ]
        )
fw = sorted(
    str(p.relative_to(ref / "rootfs/usr/lib/firmware"))
    for p in (ref / "rootfs/usr/lib/firmware").rglob("*")
    if p.is_file()
)
rows.append(
    [
        f"firmware ({len(fw)} files)",
        "yes"
        if all((vendor / "lib/firmware" / f).exists() for f in fw)
        else "**missing**",
    ]
)
table(["AGNOS file", "in agnos-vendor (patched for the Nix glibc)"], rows)
print(
    "`libEGL_adreno.so` exports no `__egl_Main`: it is not a glvnd vendor library. As in AGNOS, `libEGL.so.1` and "
    "`libGLESv2.so.2` point to the Adreno libraries; NixOS puts them in `/run/opengl-driver/lib` "
    "(`hardware.graphics.package`).\n"
)

# --- python
venv_pkgs = {
    l.rsplit("-", 1)[0].lower().replace("_", "-")
    for l in (ref / "venv-packages.txt").read_text().split()
}
nix_pkgs = {
    p.name.rsplit("-", 1)[0].lower().replace("_", "-")
    for p in Path(A["python"]).glob("lib/python3.*/site-packages/*.dist-info")
}
print("## Python packages\n")
print(
    f"AGNOS venv: {len(venv_pkgs)}, openpilot-device-python: {len(nix_pkgs)}, in both: {len(venv_pkgs & nix_pkgs)}.\n"
)
print(
    "Only in the AGNOS venv: "
    + ", ".join(f"`{p}`" for p in sorted(venv_pkgs - nix_pkgs))
    + "\n"
)
print(
    "Only in openpilot-device-python: "
    + ", ".join(f"`{p}`" for p in sorted(nix_pkgs - venv_pkgs))
    + "\n"
)

# --- system settings
print("## Users, limits, kernel settings\n")
table(["setting", "AGNOS (base_setup.sh)", "NixOS"], A["settings"])

print("## Not verified without the device\n")
for item in A["unverified"]:
    print(f"- {item}")
