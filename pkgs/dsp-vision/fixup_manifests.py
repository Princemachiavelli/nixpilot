#!/usr/bin/env python3
"""Regenerate StarPilot DSP runtime SHA-256 manifests after NixOS patchelf/fastrpc packaging
and rewrite internal `openpilot.starpilot` imports to `nixpilot_dsp.starpilot`."""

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
    rewritten = 0
    for pyfile in sorted(pyroot.rglob("*.py")):
        src = pyfile.read_text()
        if "openpilot.starpilot" in src:
            pyfile.write_text(
                src.replace("openpilot.starpilot", "nixpilot_dsp.starpilot")
            )
            rewritten += 1
    assert rewritten >= 1, (
        f"expected >=1 openpilot.starpilot import rewrite under {pyroot}"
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


if __name__ == "__main__":
    main()
