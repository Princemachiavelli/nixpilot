#!/usr/bin/env python3
"""Wayland GTK3 + GStreamer Android Auto Phone Viewer for Sway (AA & Split tabs).

Displays the live H.264 stream from a connected Android phone (via AAPhoneBridge at
/run/nixpilot-aa/phone-video.sock) inside Sway so you can use full Android Auto right
below the always-visible Waybar (or split-screen with openpilot HUD), while forwarding
touch & pointer input back to /run/nixpilot-aa/phone-input.sock.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import socket
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, GLib, Gst, Gtk

logging.basicConfig(
    level=os.environ.get("AA_LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("nixpilot-aa-viewer")

VIDEO_SOCK = os.environ.get("AA_PHONE_VIDEO_SOCK", "/run/nixpilot-aa/phone-video.sock")
INPUT_SOCK = os.environ.get("AA_PHONE_INPUT_SOCK", "/run/nixpilot-aa/phone-input.sock")
CONTROL_SOCK = os.environ.get("AA_CONTROL_SOCK", "/run/nixpilot-aa/control.sock")


def _control_rpc(payload: dict) -> dict:
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2.0)
        s.connect(CONTROL_SOCK)
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        chunks = []
        while True:
            b = s.recv(16384)
            if not b:
                break
            chunks.append(b)
        s.close()
        return json.loads(b"".join(chunks).decode("utf-8"))
    except (OSError, ValueError) as e:
        return {"ok": False, "error": str(e)}


class AAPhoneViewerWindow(Gtk.Window):
    def __init__(self) -> None:
        super().__init__(title="Android Auto Phone")
        self.set_wmclass("aa-phone", "aa-phone")
        self.set_default_size(994, 1026)

        css = Gtk.CssProvider()
        css.load_from_data(
            b"""
            window, .aa-bg { background-color: #0b1120; color: #f8fafc; }
            .aa-card {
              background-color: #111827;
              border: 1px solid #1e293b;
              border-radius: 16px;
              padding: 24px;
            }
            .aa-title { font-size: 24px; font-weight: 700; color: #f8fafc; }
            .aa-sub { font-size: 15px; color: #94a3b8; }
            .aa-badge {
              background-color: #1d4ed8;
              color: #eff6ff;
              border-radius: 999px;
              padding: 4px 12px;
              font-size: 12px;
              font-weight: 700;
            }
            .aa-btn {
              background-color: #2563eb;
              color: #ffffff;
              border-radius: 10px;
              padding: 12px 20px;
              font-size: 16px;
              font-weight: 700;
            }
            .aa-btn-sec {
              background-color: #1e293b;
              color: #f8fafc;
              border: 1px solid #334155;
              border-radius: 10px;
              padding: 12px 20px;
              font-size: 15px;
              font-weight: 600;
            }
            """
        )
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        self.stop_event = threading.Event()
        self.input_sock: socket.socket | None = None
        self.input_lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._dragging = False
        self.pipeline: Gst.Element | None = None
        self.appsrc: Gst.Element | None = None
        self._stream_active = False

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(150)
        self.add(self.stack)

        # Page 1: Waiting / Connection Status Card
        wait_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        wait_box.get_style_context().add_class("aa-bg")
        wait_box.set_valign(Gtk.Align.CENTER)
        wait_box.set_halign(Gtk.Align.CENTER)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        card.get_style_context().add_class("aa-card")
        card.set_size_request(560, -1)

        badge = Gtk.Label(label="ANDROID AUTO 1.7 + CARPLAY RECEIVER")
        badge.get_style_context().add_class("aa-badge")
        badge.set_halign(Gtk.Align.START)
        card.pack_start(badge, False, False, 0)

        title = Gtk.Label(label="Connect Android or iPhone")
        title.get_style_context().add_class("aa-title")
        title.set_halign(Gtk.Align.START)
        card.pack_start(title, False, False, 0)

        self.status_label = Gtk.Label(
            label="Waiting for Android Auto (Wireless/USB-A) or Apple CarPlay (CPC200-CCPA)..."
        )
        self.status_label.get_style_context().add_class("aa-sub")
        self.status_label.set_line_wrap(True)
        self.status_label.set_halign(Gtk.Align.START)
        card.pack_start(self.status_label, False, False, 0)

        self.info_label = Gtk.Label(label="")
        self.info_label.get_style_context().add_class("aa-sub")
        self.info_label.set_line_wrap(True)
        self.info_label.set_halign(Gtk.Align.START)
        card.pack_start(self.info_label, False, False, 0)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.pass_btn = Gtk.Button(label="Native Passthrough")
        self.pass_btn.get_style_context().add_class("aa-btn")
        self.pass_btn.connect("clicked", self._on_passthrough_clicked)
        btn_row.pack_start(self.pass_btn, True, True, 0)

        self.disc_btn = Gtk.Button(label="Reset Phone Link")
        self.disc_btn.get_style_context().add_class("aa-btn-sec")
        self.disc_btn.connect("clicked", self._on_disconnect_clicked)
        btn_row.pack_start(self.disc_btn, True, True, 0)
        card.pack_start(btn_row, False, False, 6)

        wait_box.pack_start(card, False, False, 0)
        self.stack.add_named(wait_box, "waiting")

        # Page 2: Live Video Widget inside EventBox for touch/pointer capture
        self.video_event_box = Gtk.EventBox()
        self.video_event_box.get_style_context().add_class("aa-bg")
        self.video_event_box.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.TOUCH_MASK
        )
        self.video_event_box.connect("button-press-event", self._on_button_press)
        self.video_event_box.connect("button-release-event", self._on_button_release)
        self.video_event_box.connect("motion-notify-event", self._on_motion)
        self.video_event_box.connect("touch-event", self._on_touch)

        self._init_gstreamer()
        self.stack.add_named(self.video_event_box, "video")
        self.stack.set_visible_child_name("waiting")

        self.connect("destroy", self._on_destroy)
        threading.Thread(target=self._video_reader_loop, daemon=True).start()
        threading.Thread(target=self._status_poll_loop, daemon=True).start()

    def _init_gstreamer(self) -> None:
        use_nvdec = (
            os.environ.get("AA_VIEWER_DECODER", "auto").lower() != "sw"
            and Gst.ElementFactory.find("nvv4l2decoder") is not None
            and Gst.ElementFactory.find("nvvidconv") is not None
        )
        if use_nvdec:
            dec = "nvv4l2decoder ! nvvidconv ! video/x-raw,format=BGRx"
        else:
            dec = "avdec_h264 ! videoconvert"
        pipe_desc = (
            "appsrc name=src is-live=true format=time block=false "
            "caps=video/x-h264,stream-format=byte-stream,alignment=nal "
            f"! h264parse ! {dec} ! gtksink name=sink sync=false force-aspect-ratio=true"
        )
        log.info("Initializing GStreamer viewer pipeline: %s", pipe_desc)
        try:
            self.pipeline = Gst.parse_launch(pipe_desc)
            self.appsrc = self.pipeline.get_by_name("src") if self.pipeline else None
            sink = self.pipeline.get_by_name("sink") if self.pipeline else None
            if sink is None:
                raise RuntimeError("GStreamer pipeline missing gtksink element")
            widget = sink.get_property("widget")
            self.video_event_box.add(widget)
            self.pipeline.set_state(Gst.State.PLAYING)
        except (GLib.Error, RuntimeError, AttributeError) as e:
            log.error("Failed to initialize GStreamer gtksink pipeline: %s", e)
            fallback = Gtk.Label(
                label="Phone video stream active (use Native Passthrough for direct HW display)"
            )
            fallback.get_style_context().add_class("aa-title")
            self.video_event_box.add(fallback)

    def _send_input_event(self, ev: dict) -> None:
        raw = (json.dumps(ev) + "\n").encode("utf-8")
        with self.input_lock:
            if self.input_sock is None:
                try:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.connect(INPUT_SOCK)
                    self.input_sock = s
                except OSError:
                    return
            try:
                self.input_sock.sendall(raw)
            except OSError:
                try:
                    self.input_sock.close()
                except OSError:
                    pass
                self.input_sock = None

    def _emit_pointer(self, x: float, y: float, action: int, pid: int = 0) -> None:
        alloc = self.video_event_box.get_allocation()
        nx = max(0.0, min(1.0, x / max(1, alloc.width)))
        ny = max(0.0, min(1.0, y / max(1, alloc.height)))
        self._send_input_event(
            {"type": "touch", "nx": nx, "ny": ny, "action": action, "pointer_id": pid}
        )

    def _on_button_press(self, _widget, event) -> bool:
        self._dragging = True
        self._emit_pointer(event.x, event.y, 0)
        return True

    def _on_button_release(self, _widget, event) -> bool:
        self._dragging = False
        self._emit_pointer(event.x, event.y, 1)
        return True

    def _on_motion(self, _widget, event) -> bool:
        if self._dragging:
            self._emit_pointer(event.x, event.y, 2)
        return True

    def _on_touch(self, _widget, event) -> bool:
        etype = event.type
        action = {
            Gdk.EventType.TOUCH_BEGIN: 0,
            Gdk.EventType.TOUCH_END: 1,
            Gdk.EventType.TOUCH_CANCEL: 1,
            Gdk.EventType.TOUCH_UPDATE: 2,
        }.get(etype)
        if action is not None:
            self._emit_pointer(event.x, event.y, action)
            return True
        return False

    def _on_passthrough_clicked(self, _btn) -> None:
        def _worker() -> None:
            res = _control_rpc({"cmd": "set_mode", "mode": "passthrough"})
            if not res.get("ok"):
                msg = (
                    f"Cannot enter Passthrough yet: "
                    f"{res.get('error', 'no phone connected')}"
                )
                GLib.idle_add(self.status_label.set_text, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_disconnect_clicked(self, _btn) -> None:
        threading.Thread(
            target=_control_rpc, args=({"cmd": "phone_disconnect"},), daemon=True
        ).start()

    def _status_poll_loop(self) -> None:
        while not self.stop_event.is_set():
            res = _control_rpc({"cmd": "phone_status"})
            if not self.stop_event.is_set():
                GLib.idle_add(self._apply_status, res)
            self.stop_event.wait(1.5)

    def _apply_status(self, res: dict) -> bool:
        if self.stop_event.is_set():
            return False
        phone = res.get("phone") if isinstance(res, dict) else None
        carplay = res.get("carplay") if isinstance(res, dict) else None
        if isinstance(phone, dict) or isinstance(carplay, dict):
            aa_conn = bool(isinstance(phone, dict) and phone.get("connected"))
            cp_conn = bool(isinstance(carplay, dict) and carplay.get("connected"))
            mode = res.get("display_mode", "sway")
            w = (phone.get("wireless") or {}) if isinstance(phone, dict) else {}
            if aa_conn and isinstance(phone, dict):
                dev = phone.get("device_name") or "Android Phone"
                tr = phone.get("transport") or "unknown"
                ver = phone.get("protocol_version") or "1.7"
                frames = phone.get("video_frames_rx", 0)
                self.status_label.set_text(
                    f"Android Auto: {dev} via {tr} (AAP {ver}, mode={mode}, frames={frames})"
                )
                if frames > 0:
                    with self._stream_lock:
                        activate = not self._stream_active
                        self._stream_active = True
                    if activate:
                        self.stack.set_visible_child_name("video")
            elif cp_conn and isinstance(carplay, dict):
                ptype = carplay.get("phone_type") or "CarPlay"
                fw = carplay.get("sw_version") or "CPC200"
                frames = carplay.get("video_frames_rx", 0)
                self.status_label.set_text(
                    f"Apple {ptype}: {fw} ({carplay.get('video_width')}x{carplay.get('video_height')}, mode={mode}, frames={frames})"
                )
                if frames > 0:
                    with self._stream_lock:
                        activate = not self._stream_active
                        self._stream_active = True
                    if activate:
                        self.stack.set_visible_child_name("video")
            else:
                with self._stream_lock:
                    self._stream_active = False
                self.stack.set_visible_child_name("waiting")
                self.status_label.set_text(
                    "Waiting: pair Android (Wireless/USB-A) or plug CarlinKit CPC200-CCPA for Apple CarPlay."
                )
            cp_dongle = f"CarPlay dongle: {'attached (' + str(carplay.get('sw_version') or 'ready') + ')' if (isinstance(carplay, dict) and carplay.get('dongle_attached')) else 'not plugged'}"
            self.info_label.set_text(
                f"Wireless AA: SSID={w.get('ssid', 'nixpilot-orin-aa')} | "
                f"TCP={w.get('ip', '10.43.0.1')}:{w.get('port', 5288)} | "
                f"{cp_dongle}"
            )
        return False

    def _video_reader_loop(self) -> None:
        while not self.stop_event.is_set():
            if not os.path.exists(VIDEO_SOCK):
                time.sleep(0.5)
                continue
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.connect(VIDEO_SOCK)
                s.settimeout(2.0)
                log.info("Connected to phone video socket %s", VIDEO_SOCK)
                while not self.stop_event.is_set():
                    try:
                        chunk = s.recv(32768)
                    except TimeoutError:
                        continue
                    if not chunk:
                        break
                    if self.appsrc is not None:
                        buf = Gst.Buffer.new_allocate(None, len(chunk), None)
                        buf.fill(0, chunk)
                        self.appsrc.emit("push-buffer", buf)
                    with self._stream_lock:
                        activate = not self._stream_active
                        self._stream_active = True
                    if activate:
                        GLib.idle_add(self.stack.set_visible_child_name, "video")
            except OSError:
                time.sleep(1.0)
            finally:
                try:
                    s.close()
                except OSError:
                    pass

    def _on_destroy(self, _win) -> None:
        self.stop_event.set()
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
        Gtk.main_quit()


def main() -> int:
    Gst.init(None)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    win = AAPhoneViewerWindow()
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
