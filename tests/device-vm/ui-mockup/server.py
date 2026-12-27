#!/usr/bin/env python3
"""Interactive comma four (mici) QEMU + noVNC mockup server.

Starts QEMU paused (-S) on the real aarch64 NixOS system.img with virtio-gpu (536x240)
and virtio-tablet touch input, serves a comma four hardware bezel + embedded noVNC web UI
plus live ttyAMA0 serial boot stream, and waits for the user to click "Boot Device" in the
browser before releasing the VM via QMP so the entire boot sequence is visible from t=0.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import re
import select
import shutil
import signal
import socket
import socketserver
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
ANSI_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1bP[^\x1b]*\x1b\\|\x1b\[[0-9;?=:]*[ -/]*[@-~]|\x1b[78]|\r"
)


def pick_free_port() -> int:
    for port in range(5910, 5999):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def create_userdata_gpt_image(
    work_dir: Path,
    *,
    git_branch: str = "nixpilot-vm",
    version: str = "1.0.1",
) -> Path:
    """Create a 64 MiB GPT disk with userdata, persist, modem_a, and dsp_a partitions so
    stage2-init.c mounts all four before systemd starts (zero 90s mount timeouts)."""
    seed = work_dir / "userdata-seed"
    params_d = seed / "params" / "d"
    params_d.mkdir(parents=True, exist_ok=True)
    (seed / "nixpilot").mkdir(parents=True, exist_ok=True)
    (seed / "etc" / "ssh").mkdir(parents=True, exist_ok=True)

    defaults = {
        "CompletedTrainingVersion": "0.2.0",
        "HasAcceptedTerms": "2",
        "OpenpilotEnabledToggle": "1",
        "IsMetric": "0",
        "Passive": "0",
        "RecordFront": "0",
        "DisengageOnAccelerator": "0",
        "LongitudinalPersonality": "1",
        "DongleId": "0nixpilotvm00000",
        "SshEnabled": "1",
        "ShowDebugInfo": "1",
        "Version": version,
        "GitBranch": git_branch,
    }
    for k, v in defaults.items():
        (params_d / k).write_text(v, encoding="utf-8")

    empty_dir = work_dir / "empty-dir"
    empty_dir.mkdir(exist_ok=True)

    part_userdata = work_dir / "userdata.ext4"
    part_persist = work_dir / "persist.ext4"
    part_dsp = work_dir / "dsp_a.ext4"
    part_modem = work_dir / "modem_a.vfat"

    subprocess.run(
        [
            "make2fs",
            "-q",
            "-t",
            "ext4",
            "-L",
            "userdata",
            "-d",
            str(seed),
            str(part_userdata),
            "48M",
        ],
        check=True,
    )
    subprocess.run(
        [
            "make2fs",
            "-q",
            "-t",
            "ext4",
            "-L",
            "persist",
            "-d",
            str(empty_dir),
            str(part_persist),
            "2M",
        ],
        check=True,
    )
    subprocess.run(
        [
            "make2fs",
            "-q",
            "-t",
            "ext4",
            "-L",
            "dsp_a",
            "-d",
            str(empty_dir),
            str(part_dsp),
            "2M",
        ],
        check=True,
    )
    with open(part_modem, "wb") as f:
        f.truncate(2 * 1024 * 1024)
    subprocess.run(
        ["mkfs.vfat", "-n", "MODEM_A", str(part_modem)],
        stdout=subprocess.DEVNULL,
        check=True,
    )

    disk_img = work_dir / "userdata-gpt.img"
    with open(disk_img, "wb") as f:
        f.truncate(60 * 1024 * 1024)

    # Sector layout (512B sectors):
    #   p1 userdata: 2048    .. +98304 (48 MiB)
    #   p2 persist:  100352  .. +4096  (2 MiB)
    #   p3 dsp_a:    104448  .. +4096  (2 MiB)
    #   p4 modem_a:  108544  .. +4096  (2 MiB)
    sfdisk_script = (
        "label: gpt\n"
        "start=2048, size=98304, name=userdata\n"
        "start=100352, size=4096, name=persist\n"
        "start=104448, size=4096, name=dsp_a\n"
        "start=108544, size=4096, name=modem_a\n"
    )
    subprocess.run(
        ["sfdisk", "--quiet", str(disk_img)],
        input=sfdisk_script.encode("utf-8"),
        check=True,
    )

    with open(disk_img, "r+b") as dst:
        for lba, img in (
            (2048, part_userdata),
            (100352, part_persist),
            (104448, part_dsp),
            (108544, part_modem),
        ):
            dst.seek(lba * 512)
            with open(img, "rb") as src:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            img.unlink(missing_ok=True)

    return disk_img


class VmController:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.work_dir = Path(tempfile.mkdtemp(prefix="nixpilot-vm-ui-"))
        self.vnc_port = pick_free_port()
        self.qmp_path = self.work_dir / "qmp.sock"
        self.serial_path = self.work_dir / "serial.sock"
        self.proc: subprocess.Popen[bytes] | None = None
        self.state = "paused"
        self.lock = threading.Lock()
        self.serial_lines: list[str] = []
        self.serial_cond = threading.Condition()
        self._stop = threading.Event()

    def _prepare_kvm_dtb(
        self, smp: int, memory: int, model: str = "comma mici"
    ) -> Path:
        """Dump and patch the KVM virt DTB with the comma device model (mirrors tests/device-vm/kvm.nix)."""
        dtb_path = self.work_dir / "virt.dtb"
        subprocess.run(
            [
                "qemu-system-aarch64",
                "-M",
                f"virt,gic-version=host,dumpdtb={dtb_path}",
                "-accel",
                "kvm",
                "-cpu",
                "host",
                "-smp",
                str(smp),
                "-m",
                str(memory),
                "-nographic",
            ],
            check=True,
        )
        subprocess.run(
            ["fdtput", "-t", "s", str(dtb_path), "/", "model", model], check=True
        )
        return dtb_path

    def start_qemu(self) -> None:
        userdata_img = create_userdata_gpt_image(
            self.work_dir,
            git_branch=self.args.git_branch,
            version=self.args.version,
        )
        if self.args.tfa_dir:
            for f in ("bl1.bin", "bl2.bin", "bl31.bin"):
                shutil.copy2(Path(self.args.tfa_dir) / f, self.work_dir / f)

        cmdline = (
            "root=/dev/vda rootfstype=ext4 rw console=tty0 console=ttyAMA0 "
            "fbcon=font:MINI4x6 init=/sbin/init loglevel=6 irqaffinity=0-1 "
            "androidboot.slot_suffix=_a androidboot.serialno=0nixpilotvm "
            "systemd.show_status=true systemd.tty.term.console=dumb "
            "systemd.tty.term.ttyAMA0=dumb"
        )

        vnc_display = self.vnc_port - 5900
        if vnc_display < 0:
            raise RuntimeError(f"unexpected VNC port {self.vnc_port}")

        cmd = ["qemu-system-aarch64"]
        if self.args.accel == "kvm":
            kvm_dtb = (
                Path(self.args.dtb)
                if self.args.dtb and Path(self.args.dtb).is_file()
                else self._prepare_kvm_dtb(self.args.smp, self.args.memory)
            )
            cmd += [
                "-M",
                "virt,gic-version=host",
                "-accel",
                "kvm",
                "-cpu",
                "host",
                "-smp",
                str(self.args.smp),
                "-m",
                str(self.args.memory),
                "-dtb",
                str(kvm_dtb),
            ]
        else:
            cmd += [
                "-M",
                "virt,secure=on,gic-version=3",
                "-cpu",
                "cortex-a57",
                "-smp",
                str(self.args.smp),
                "-m",
                str(self.args.memory),
                "-bios",
                "bl1.bin",
                "-semihosting-config",
                "enable=on,target=native",
                "-device",
                f"loader,file={self.args.kernel},addr={self.args.kernel_base},force-raw=on",
                "-dtb",
                self.args.dtb,
            ]

        # virtio-gpu and virtio-input require VirtIO 1.0 modern (QEMU virt defaults mmio to legacy 0.9!).
        # Note: in virtio-mmio, the LAST virtio-blk device becomes /dev/vda (root=/dev/vda).
        cmd += [
            "-global",
            "virtio-mmio.force-legacy=false",
            "-kernel",
            self.args.kernel,
            "-append",
            cmdline,
            "-device",
            "virtio-gpu-device,xres=536,yres=240",
            "-device",
            "virtio-tablet-device",
            "-device",
            "virtio-rng-device",
            "-drive",
            f"file={userdata_img},if=none,id=userdata,format=raw",
            "-device",
            "virtio-blk-device,drive=userdata",
            "-drive",
            f"file={self.args.system_img},if=none,id=root,format=raw,snapshot=on,readonly=off",
            "-device",
            "virtio-blk-device,drive=root",
            "-display",
            "none",
            "-vnc",
            f"127.0.0.1:{vnc_display}",
            "-qmp",
            f"unix:{self.qmp_path},server=on,wait=off",
            "-serial",
            f"unix:{self.serial_path},server=on,wait=off",
            "-no-reboot",
        ]
        if not self.args.auto_boot:
            cmd.append("-S")
            self.state = "paused"
        else:
            self.state = "running"

        self.proc = subprocess.Popen(cmd, cwd=self.work_dir)

        # Wait for QMP + serial sockets to come up
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self.qmp_path.exists() and self.serial_path.exists():
                break
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"QEMU exited early with code {self.proc.returncode}"
                )
            time.sleep(0.05)

        threading.Thread(target=self._serial_reader_loop, daemon=True).start()

    def _serial_reader_loop(self) -> None:
        while not self._stop.is_set():
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.connect(str(self.serial_path))
                buf = b""
                while not self._stop.is_set():
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        text = ANSI_RE.sub(
                            "", raw_line.decode("utf-8", errors="replace")
                        )
                        with self.serial_cond:
                            self.serial_lines.append(text)
                            if len(self.serial_lines) > 4000:
                                self.serial_lines = self.serial_lines[-3000:]
                            self.serial_cond.notify_all()
                sock.close()
            except OSError:
                time.sleep(0.2)

    def qmp_execute(self, command: str) -> dict:
        with self.lock:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(5.0)
            s.connect(str(self.qmp_path))
            f = s.makefile("rwb", buffering=0)
            _greeting = f.readline()
            f.write(b'{"execute":"qmp_capabilities"}\n')
            _caps = f.readline()
            f.write((json.dumps({"execute": command}) + "\n").encode("utf-8"))
            resp_line = f.readline()
            s.close()
            return json.loads(resp_line.decode("utf-8")) if resp_line else {}

    def boot(self) -> None:
        self.qmp_execute("cont")
        self.state = "running"

    def pause(self) -> None:
        self.qmp_execute("stop")
        self.state = "paused"

    def reset(self) -> None:
        with self.serial_cond:
            self.serial_lines.clear()
        self.qmp_execute("system_reset")
        self.qmp_execute("cont")
        self.state = "running"

    def cleanup(self) -> None:
        self._stop.set()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self.work_dir, ignore_errors=True)


def ws_recv_frame(sock: socket.socket) -> tuple[int, bytes] | None:
    def read_exact(n: int) -> bytes | None:
        out = bytearray()
        while len(out) < n:
            chunk = sock.recv(n - len(out))
            if not chunk:
                return None
            out.extend(chunk)
        return bytes(out)

    hdr = read_exact(2)
    if not hdr:
        return None
    opcode = hdr[0] & 0x0F
    masked = (hdr[1] & 0x80) != 0
    length = hdr[1] & 0x7F
    if length == 126:
        ext = read_exact(2)
        if not ext:
            return None
        length = struct.unpack("!H", ext)[0]
    elif length == 127:
        ext = read_exact(8)
        if not ext:
            return None
        length = struct.unpack("!Q", ext)[0]
    mask = read_exact(4) if masked else b""
    payload = read_exact(length) if length > 0 else b""
    if payload is None:
        return None
    if masked and mask:
        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return opcode, payload


def ws_send_frame(sock: socket.socket, opcode: int, data: bytes) -> None:
    n = len(data)
    if n < 126:
        hdr = bytes([0x80 | opcode, n])
    elif n < 65536:
        hdr = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        hdr = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    sock.sendall(hdr + data)


class ThreadingHttpServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_handler(vm: VmController, novnc_dir: Path, ui_dir: Path):
    novnc_root = novnc_dir.resolve()
    novnc_files: dict[str, Path] = {
        p.relative_to(novnc_root).as_posix(): p
        for p in novnc_root.rglob("*")
        if p.is_file() and p.resolve().is_relative_to(novnc_root)
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            pass

        def _send_json(self, obj: dict, status: int = 200) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _serve_file(self, path: Path) -> None:
            if not path.is_file():
                self.send_error(404)
                return
            ext = path.suffix.lower()
            ctype = {
                ".html": "text/html; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".mjs": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml",
                ".png": "image/png",
                ".ico": "image/x-icon",
                ".json": "application/json",
                ".ttf": "font/ttf",
                ".woff": "font/woff",
                ".woff2": "font/woff2",
            }.get(ext, "application/octet-stream")
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _handle_websockify(self) -> None:
            key = self.headers.get("Sec-WebSocket-Key")
            if not key:
                self.send_error(400, "Missing Sec-WebSocket-Key")
                return
            accept = base64.b64encode(
                hashlib.sha1((key.strip() + WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            proto = self.headers.get("Sec-WebSocket-Protocol", "")
            proto_hdr = (
                "Sec-WebSocket-Protocol: binary\r\n" if "binary" in proto else ""
            )
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n"
                f"{proto_hdr}\r\n"
            )
            self.connection.sendall(resp.encode("ascii"))

            vnc = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                vnc.connect(("127.0.0.1", vm.vnc_port))
                vnc.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                vnc.close()
                return

            ws = self.connection
            stop = threading.Event()

            def vnc_to_ws() -> None:
                try:
                    while not stop.is_set():
                        r, _, _ = select.select([vnc], [], [], 0.5)
                        if not r:
                            continue
                        data = vnc.recv(65536)
                        if not data:
                            break
                        ws_send_frame(ws, 0x2, data)
                except OSError:
                    pass
                finally:
                    stop.set()

            t = threading.Thread(target=vnc_to_ws, daemon=True)
            t.start()
            try:
                while not stop.is_set():
                    frame = ws_recv_frame(ws)
                    if frame is None:
                        break
                    opcode, payload = frame
                    if opcode == 0x8:  # close
                        break
                    if opcode == 0x9:  # ping
                        ws_send_frame(ws, 0xA, payload)
                    elif opcode in (0x1, 0x2) and payload:
                        vnc.sendall(payload)
            except OSError:
                pass
            finally:
                stop.set()
                try:
                    vnc.close()
                except OSError:
                    pass

        def _handle_serial_sse(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            idx = 0
            try:
                while True:
                    with vm.serial_cond:
                        if idx >= len(vm.serial_lines):
                            vm.serial_cond.wait(timeout=1.0)
                        batch = vm.serial_lines[idx:]
                        idx = len(vm.serial_lines)
                    if batch:
                        for line in batch:
                            msg = f"data: {json.dumps(line)}\n\n".encode()
                            self.wfile.write(msg)
                        self.wfile.flush()
                    else:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/websockify":
                self._handle_websockify()
                return
            if path == "/api/status":
                self._send_json({"state": vm.state, "vnc_port": vm.vnc_port})
                return
            if path == "/api/serial":
                self._handle_serial_sse()
                return
            if path in ("/", "/index.html"):
                self._serve_file(ui_dir / "index.html")
                return
            if path.startswith("/novnc/"):
                rel_key = path[len("/novnc/") :].lstrip("/")
                target = novnc_files.get(rel_key)
                if target is not None:
                    self._serve_file(target)
                    return
            self.send_error(404)

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/boot":
                    vm.boot()
                    self._send_json({"ok": True, "state": vm.state})
                    return
                if path == "/api/pause":
                    vm.pause()
                    self._send_json({"ok": True, "state": vm.state})
                    return
                if path == "/api/reset":
                    vm.reset()
                    self._send_json({"ok": True, "state": vm.state})
                    return
            except (OSError, ValueError, RuntimeError) as e:
                self._send_json({"ok": False, "error": str(e)}, status=500)
                return
            self.send_error(404)

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Interactive comma four (mici) QEMU + noVNC mockup"
    )
    ap.add_argument("--kernel", required=True)
    ap.add_argument("--system-img", required=True)
    ap.add_argument("--tfa-dir", default="")
    ap.add_argument("--dtb", default="")
    ap.add_argument("--kernel-base", default="0x40280000")
    ap.add_argument("--accel", choices=("tcg", "kvm"), default="tcg")
    ap.add_argument("--smp", type=int, default=4)
    ap.add_argument("--memory", type=int, default=3072)
    ap.add_argument(
        "--git-branch",
        default=os.environ.get("NIXPILOT_GIT_BRANCH", "nixpilot-vm"),
        help="GitBranch param written to userdata seed",
    )
    ap.add_argument(
        "--version",
        default=os.environ.get("NIXPILOT_VERSION", "1.0.1"),
        help="Version param written to userdata seed",
    )
    ap.add_argument("--novnc-dir", required=True)
    ap.add_argument("--ui-dir", required=True)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=6080)
    ap.add_argument(
        "--auto-boot",
        action="store_true",
        help="Start booting immediately instead of waiting for GUI click",
    )
    args = ap.parse_args()

    vm = VmController(args)
    httpd: ThreadingHttpServer | None = None

    def handle_sig(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    try:
        vm.start_qemu()
        handler = make_handler(vm, Path(args.novnc_dir), Path(args.ui_dir))
        httpd = ThreadingHttpServer((args.bind, args.port), handler)
        host_show = "127.0.0.1" if args.bind == "0.0.0.0" else args.bind
        print("\n  comma four (mici) interactive VM ready!")
        print(f"  Open in browser:  http://{host_show}:{args.port}/")
        if not args.auto_boot:
            print(
                "  VM is PAUSED at t=0 — click 'Start Full Boot' in the browser GUI to watch the entire boot sequence."
            )
        print("  Press Ctrl+C to stop.\n", flush=True)
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down comma four VM...", flush=True)
    finally:
        if httpd is not None:
            httpd.server_close()
        vm.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
