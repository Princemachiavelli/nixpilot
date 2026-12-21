#!/usr/bin/env python3
"""Regenerate StarPilot DSP runtime SHA-256 manifests after NixOS patchelf/fastrpc packaging
and adapt dsp_signs.supported() for NixOS AGNOS 4.9 (/dev/adsprpc-smd) & mainline (/dev/fastrpc-cdsp)."""

import hashlib
import json
import sys
from pathlib import Path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    root = Path(sys.argv[1])
    mode = sys.argv[2]
    assets = root / "starpilot/assets/vision_models"
    pyroot = root / "nixpilot_dsp/starpilot"

    # 0. Rewrite internal `openpilot.starpilot` imports to `nixpilot_dsp.starpilot` so the standalone
    #    package coexists cleanly with stock `openpilot` on the same PYTHONPATH.
    for pyfile in pyroot.rglob("*.py"):
        src = pyfile.read_text()
        if "openpilot.starpilot" in src:
            pyfile.write_text(
                src.replace("openpilot.starpilot", "nixpilot_dsp.starpilot")
            )

    # 1. Regenerate vasm/runtime.json digests for the NixOS-patched ARM64 binaries/libraries
    vasm_dir = assets / "vasm"
    rt_path = vasm_dir / "runtime.json"
    rt = json.loads(rt_path.read_text())
    rt["nixpilot_fastrpc_mode"] = mode
    rt["files"] = {name: sha256(vasm_dir / name) for name in sorted(rt["files"])}
    rt_path.write_text(json.dumps(rt, indent=2) + "\n")

    # 2. Regenerate speed_limits/vision/assets/dsp_manifest.json runtime digests & sync DSP_MANIFEST_SHA256
    dsp_manifest_path = pyroot / "speed_limits/vision/assets/dsp_manifest.json"
    dm = json.loads(dsp_manifest_path.read_text())
    dm["runtime"] = {name: sha256(assets / name) for name in dm["runtime"]}
    dsp_manifest_bytes = (json.dumps(dm, indent=2) + "\n").encode()
    dsp_manifest_path.write_bytes(dsp_manifest_bytes)
    new_manifest_sha = hashlib.sha256(dsp_manifest_bytes).hexdigest()

    ts_path = pyroot / "speed_limits/vision/traffic_signs.py"
    ts_src = ts_path.read_text()
    old_marker = '  DSP_MANIFEST_SHA256 = "'
    start = ts_src.index(old_marker) + len(old_marker)
    end = ts_src.index('"', start)
    ts_path.write_text(ts_src[:start] + new_manifest_sha + ts_src[end:])

    # 3. Replace hardcoded `/VERSION == '20.8.3'` check in dsp_signs.supported() with device-node detection
    ds_path = pyroot / "speed_limits/vision/dsp_signs.py"
    ds_src = ds_path.read_text()
    old_fn = (
        "def supported(is_metric: bool) -> bool:\n"
        "  if is_metric or os.environ.get('STARPILOT_SIGNS_DSP') == '0':\n"
        "    return False\n"
        "  try:\n"
        "    return (\n"
        "      Path('/AGNOS').is_file()\n"
        "      and Path('/VERSION').read_text().strip() == '20.8.3'\n"
        "      and Path('/sys/firmware/devicetree/base/model').read_text().strip('\\x00') in ('comma tici', 'comma tizi', 'comma mici')\n"
        "    )\n"
        "  except OSError:\n"
        "    return False"
    )
    new_fn = (
        "def supported(is_metric: bool) -> bool:\n"
        "  if is_metric or os.environ.get('STARPILOT_SIGNS_DSP') == '0':\n"
        "    return False\n"
        "  if os.environ.get('STARPILOT_SIGNS_DSP') == '1':\n"
        "    return True\n"
        "  return Path('/dev/adsprpc-smd').exists() or Path('/dev/fastrpc-cdsp').exists()"
    )
    assert old_fn in ds_src, "expected supported() signature not found in dsp_signs.py"
    ds_path.write_text(ds_src.replace(old_fn, new_fn, 1))


if __name__ == "__main__":
    main()
