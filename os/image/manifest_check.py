"""Install an agnos-manifest with openpilot's own updater code, on files in place of the partitions.

Usage: manifest_check.py <agnos.py> <manifest dir> <boot.img> <system ext4 image> <stock images: name=path ...>

The steps of an OS update on the device (system/updated handle_agnos_update, then launch_chffrplus.sh):
flash_agnos_update to the inactive slot, verify_agnos_update, swap (abctl --set_active). The .img.xz files come
from a local HTTP server at the URLs of the manifest. The firmware partitions of slot b have the stock images
already, as on a device: agnos.py must skip them. Then each partition of slot b must hold its image.
"""

import hashlib
import http.server
import importlib.util
import json
import logging
import os
import shutil
import stat
import sys
import tempfile
import threading
from functools import partial
from pathlib import Path


def sha256(path: Path | None, size: int) -> str:
    # path None: size zero bytes
    h = hashlib.sha256()
    with open(path or "/dev/zero", "rb") as f:
        left = size
        while left:
            b = f.read(min(left, 1 << 20))
            h.update(b)
            left -= len(b)
    return h.hexdigest()


def main():
    agnos_py, manifest_dir, boot_img, system_img = map(Path, sys.argv[1:5])
    stock_images = dict(a.split("=", 1) for a in sys.argv[5:])
    logging.basicConfig(level=logging.INFO)
    log = logging.getLogger("agnos")

    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        # the files at the manifest URLs
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(http.server.SimpleHTTPRequestHandler, directory=str(manifest_dir)),
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            manifest = json.loads((manifest_dir / "agnos.json").read_text())
            for p in manifest:
                if p["name"] in ("boot", "system"):
                    p["url"] = f"{base}/{p['url'].rsplit('/', 1)[1]}"
            manifest_path = work / "agnos.json"
            manifest_path.write_text(json.dumps(manifest))

            # abctl: slot a is booted; log the calls
            calls = work / "abctl.log"
            abctl = work / "bin/abctl"
            abctl.parent.mkdir()
            # an absolute interpreter: the build sandbox has no /usr/bin/env
            abctl.write_text(f"""#!{shutil.which("bash")}
echo "$*" >> {calls}
case "$1" in
  --boot_slot) echo _a ;;
  --set_active) echo "set slot $2 lun as boot lun" ;;
esac
""")
            abctl.chmod(abctl.stat().st_mode | stat.S_IXUSR)
            os.environ["PATH"] = f"{abctl.parent}:{os.environ['PATH']}"

            # the partitions: zero files of the partition size (the image plus the 64 bytes for hash_raw). Firmware of slot
            # b: the stock images.
            parts = work / "by-partlabel"
            parts.mkdir()
            for p in manifest:
                for slot in ("_a", "_b"):
                    path = parts / (p["name"] + slot)
                    with open(path, "wb") as f:
                        f.truncate(p["size"] + 4096)
                    if slot == "_b" and p["name"] in stock_images:
                        with (
                            open(stock_images[p["name"]], "rb") as src,
                            open(path, "r+b") as f,
                        ):
                            f.write(src.read())

            spec = importlib.util.spec_from_file_location("agnos", agnos_py)
            agnos = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(agnos)
            # agnos.py opens the partitions with "wb+": a block device keeps its size and data, a regular file is
            # truncated. Open the partition files as a block device behaves.
            agnos.open = lambda path, mode="r", *a, **k: open(  # noqa: SIM115
                path,
                "r+b" if mode == "wb+" and str(path).startswith(str(parts)) else mode,
                *a,
                **k,
            )
            agnos.get_partition_path = lambda slot, p: str(
                parts
                / (
                    p["name"]
                    + (
                        agnos.slot_number_to_suffix(slot)
                        if p.get("has_ab", True)
                        else ""
                    )
                )
            )

            target = agnos.get_target_slot_number()
            assert target == 1, target
            assert not agnos.verify_agnos_update(str(manifest_path), target), (
                "slot b verifies before the update"
            )
            agnos.flash_agnos_update(str(manifest_path), target, log)
            assert agnos.verify_agnos_update(str(manifest_path), target), (
                "slot b does not verify after the update"
            )
            agnos.swap(str(manifest_path), target, log)

            # each partition of slot b holds its image
            expected = {"boot": boot_img, "system": system_img} | {
                k: Path(v) for k, v in stock_images.items()
            }
            for p in manifest:
                got = sha256(parts / (p["name"] + "_b"), p["size"])
                want = sha256(expected[p["name"]], p["size"])
                assert got == want == p["hash_raw"], (
                    p["name"],
                    got,
                    want,
                    p["hash_raw"],
                )
                # slot a is not written
                assert sha256(parts / (p["name"] + "_a"), p["size"]) == sha256(
                    None, p["size"]
                ), p["name"]
            abctl_calls = calls.read_text().split("\n")
            assert (
                "--set_unbootable 1" in abctl_calls and "--set_active 1" in abctl_calls
            ), abctl_calls
            print(
                "ok: agnos.py flashed slot b; boot and system match the images, the firmware was skipped (stock); "
                f"abctl calls: {[c for c in abctl_calls if c]}"
            )
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    main()
