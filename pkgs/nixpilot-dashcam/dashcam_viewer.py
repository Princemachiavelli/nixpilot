#!/usr/bin/env python3
"""Wayland GTK3 + GStreamer Dashcam Live Stream & Recordings Viewer for Sway (Front / Rear tabs).

Connects to a VIOFO / Novatek Wi-Fi dashcam (e.g. A229 Plus at 192.168.1.254):
  - Displays the live RTSP H.264 stream using Jetson hardware NVDEC (nvv4l2decoder)
    with automatic software decode (avdec_h264) fallback inside a headless Sway workspace.
  - Supports dedicated Forward ('front') and Rear ('rear') Sway tabs: on single-RTSP
    Novatek cameras, switching tabs pauses the inactive viewer and issues the Novatek
    channel-select CGI (/?custom=1&cmd=3028&par=...) before playing the active tab.
    On dual-RTSP setups (distinct forward/rear URLs), both tabs stream independently.
  - Includes a built-in touch Recordings browser for /DCIM/Movie/ and /DCIM/Movie/RO/
    filtered by camera direction (*F.MP4 vs *R.MP4) with one-tap playback or download.
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import logging
import os
import re
import signal
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

logging.basicConfig(
    level=os.environ.get("DASHCAM_LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("nixpilot-dashcam-viewer")


@dataclass(frozen=True)
class DashcamClip:
    name: str
    url: str
    size_bytes: int | None
    size_label: str
    timestamp: str
    locked: bool
    camera: str  # "front", "rear", "interior", or "unknown"


def classify_clip_camera(filename: str) -> str:
    """Classify VIOFO/Novatek clip filenames like 2026_1220_175919_006417F.MP4 -> front/rear."""
    stem = Path(filename).stem.upper()
    if stem.endswith("F"):
        return "front"
    if stem.endswith("R"):
        return "rear"
    if stem.endswith("I"):
        return "interior"
    return "unknown"


def format_size_bytes(num_bytes: int | None) -> str:
    if num_bytes is None or num_bytes < 0:
        return "?"
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{num_bytes / (1024**3):.2f} GB"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024**2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{num_bytes} B"


def sanitize_clip_name(raw_name: str) -> str:
    """Return a safe single-component filename, or '' if invalid/traversal."""
    cleaned = raw_name.replace("\\", "/").strip().strip("\x00")
    base = Path(cleaned).name
    if not base or base in (".", "..") or "/" in base or "\x00" in base:
        return ""
    return base


def parse_novatek_xml_file_list(xml_text: str, camera_host: str) -> list[DashcamClip]:
    """Parse VIOFO/Novatek cmd=3015 XML file listing into sorted DashcamClip entries (newest first)."""
    clips: list[DashcamClip] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return clips

    for file_el in root.findall(".//File"):
        name = sanitize_clip_name(file_el.findtext("NAME") or "")
        fpath = (file_el.findtext("FPATH") or "").strip()
        if not name or not name.upper().endswith((".MP4", ".MOV", ".TS")):
            continue
        size_raw = (file_el.findtext("SIZE") or "").strip()
        size_bytes = int(size_raw) if size_raw.isdigit() else None
        timestamp = (file_el.findtext("TIME") or "").strip()
        # FPATH is like A:\DCIM\Movie\RO\2026_1024_182550_000366R.MP4
        rel = fpath.replace("\\", "/")
        if ":" in rel:
            rel = rel.split(":", 1)[1]
        if not rel.startswith("/"):
            rel = f"/DCIM/Movie/{name}"
        locked = "/RO/" in rel.upper()
        url = f"http://{camera_host}{rel}"
        clips.append(
            DashcamClip(
                name=name,
                url=url,
                size_bytes=size_bytes,
                size_label=format_size_bytes(size_bytes),
                timestamp=timestamp,
                locked=locked,
                camera=classify_clip_camera(name),
            )
        )
    clips.sort(key=lambda c: (c.timestamp, c.name), reverse=True)
    return clips


def parse_novatek_html_dir(
    html_text: str, camera_host: str, locked: bool = False
) -> list[DashcamClip]:
    """Parse VIOFO HTTP directory listing (/DCIM/Movie/ or /DCIM/Movie/RO/) as fallback."""
    clips: list[DashcamClip] = []
    pattern = re.compile(
        r'href="([^"]+\.(?:MP4|MOV|TS))"[^>]*>\s*<b>([^<]+)</b>\s*</a>\s*'
        r"<td[^>]*>([^<]*)<td[^>]*>([^<\r\n]*)",
        re.IGNORECASE,
    )
    for href, name, size_lbl, ts in pattern.findall(html_text):
        clean_name = sanitize_clip_name(html_lib.unescape(name))
        if not clean_name:
            continue
        clean_href = href if href.startswith("/") else f"/DCIM/Movie/{href}"
        clips.append(
            DashcamClip(
                name=clean_name,
                url=f"http://{camera_host}{clean_href}",
                size_bytes=None,
                size_label=size_lbl.strip() or "?",
                timestamp=ts.strip(),
                locked=locked or ("/RO/" in clean_href.upper()),
                camera=classify_clip_camera(clean_name),
            )
        )
    clips.sort(key=lambda c: (c.timestamp, c.name), reverse=True)
    return clips


def build_rtsp_pipeline_desc(
    rtsp_url: str,
    use_nvdec: bool,
    latency_ms: int = 80,
) -> str:
    """Build GStreamer RTSP-over-TCP H.264 pipeline targeting gtksink.

    Callers should set the ``location`` property on element ``src`` via GObject
    ``set_property`` rather than relying on shell-like string interpolation.
    """
    _ = rtsp_url  # set via src.set_property("location", rtsp_url) in _start_pipeline
    dec = (
        "nvv4l2decoder enable-max-performance=1 ! nvvidconv ! video/x-raw,format=BGRx"
        if use_nvdec
        else "avdec_h264 ! videoconvert"
    )
    return (
        f"rtspsrc name=src protocols=tcp latency={int(latency_ms)} "
        f"drop-on-latency=true retry=3 timeout=5000000 "
        f"! rtph264depay ! h264parse ! {dec} "
        f"! gtksink name=sink sync=false force-aspect-ratio=true"
    )


def build_http_playback_pipeline_desc(clip_url: str, use_nvdec: bool) -> str:
    """Build GStreamer HTTP MP4 clip playback pipeline targeting gtksink."""
    _ = clip_url  # set via src.set_property("location", clip_url) in _start_pipeline
    dec = (
        "nvv4l2decoder ! nvvidconv ! video/x-raw,format=BGRx"
        if use_nvdec
        else "avdec_h264 ! videoconvert"
    )
    return (
        f"souphttpsrc name=src ! qtdemux name=demux "
        f"demux.video_0 ! queue ! h264parse ! {dec} "
        f"! gtksink name=sink sync=true force-aspect-ratio=true"
    )


def novatek_cgi_get(camera_host: str, query: str, timeout: float = 3.0) -> str:
    url = f"http://{camera_host}/?custom=1&{query}"
    req = urllib.request.Request(url, headers={"Connection": "close"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def fetch_dashcam_info(camera_host: str) -> dict[str, str]:
    """Read-only camera status (firmware + SD free space)."""
    info: dict[str, str] = {"online": "0", "fw": "", "free_label": "?"}
    try:
        fw_xml = novatek_cgi_get(camera_host, "cmd=3012", timeout=2.0)
        root = ET.fromstring(fw_xml)
        info["fw"] = (root.findtext("String") or "").strip()
        info["online"] = "1"
    except (OSError, urllib.error.URLError, ET.ParseError):
        return info

    try:
        free_xml = novatek_cgi_get(camera_host, "cmd=3017", timeout=2.0)
        root = ET.fromstring(free_xml)
        val = (root.findtext("Value") or "").strip()
        if val.isdigit():
            info["free_label"] = format_size_bytes(int(val))
    except (OSError, urllib.error.URLError, ET.ParseError) as e:
        log.debug("cmd=3017 free-space query failed: %s", e)
    return info


def fetch_clips(camera_host: str, camera_filter: str) -> list[DashcamClip]:
    """Fetch clips via cmd=3015 XML (falling back to HTML directory listing)."""
    clips: list[DashcamClip] = []
    try:
        xml_text = novatek_cgi_get(camera_host, "cmd=3015", timeout=5.0)
        clips = parse_novatek_xml_file_list(xml_text, camera_host)
    except (OSError, urllib.error.URLError, ET.ParseError) as e:
        log.debug("cmd=3015 failed (%s), falling back to HTML dir listing", e)
        for path, locked in (("/DCIM/Movie/", False), ("/DCIM/Movie/RO/", True)):
            try:
                req = urllib.request.Request(
                    f"http://{camera_host}{path}", headers={"Connection": "close"}
                )
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    clips.extend(
                        parse_novatek_html_dir(
                            resp.read().decode("utf-8", "replace"),
                            camera_host,
                            locked=locked,
                        )
                    )
            except (OSError, urllib.error.URLError) as err:
                log.debug("HTML dir listing %s failed: %s", path, err)
    if camera_filter in ("front", "rear", "interior"):
        filtered = [c for c in clips if c.camera == camera_filter]
        if filtered:
            return filtered
    return clips


def run_gtk_viewer(args: argparse.Namespace) -> int:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gst", "1.0")
    from gi.repository import Gdk, GLib, Gst, Gtk

    GLib.set_prgname(args.app_id)
    Gst.init(None)

    class DashcamViewerWindow(Gtk.Window):
        def __init__(self) -> None:
            title = f"Dashcam {args.label}"
            super().__init__(title=title)
            self.set_wmclass(args.app_id, args.app_id)
            self.set_default_size(994, 1026)

            css = Gtk.CssProvider()
            css.load_from_data(
                b"""
                window, .dc-bg { background-color: #0b1120; color: #f8fafc; }
                .dc-bar {
                  background-color: #0f172a;
                  border-top: 1px solid #1e293b;
                  padding: 10px 14px;
                }
                .dc-card {
                  background-color: #111827;
                  border: 1px solid #1e293b;
                  border-radius: 16px;
                  padding: 24px;
                }
                .dc-title { font-size: 24px; font-weight: 700; color: #f8fafc; }
                .dc-sub { font-size: 14px; color: #94a3b8; }
                .dc-badge {
                  background-color: #0f766e;
                  color: #f0fdfa;
                  border-radius: 999px;
                  padding: 4px 12px;
                  font-size: 12px;
                  font-weight: 700;
                }
                .dc-badge-rear {
                  background-color: #9f1239;
                  color: #fff1f2;
                }
                .dc-btn {
                  background-color: #1e293b;
                  color: #f8fafc;
                  border: 1px solid #334155;
                  border-radius: 10px;
                  padding: 10px 16px;
                  font-size: 15px;
                  font-weight: 700;
                }
                .dc-btn-primary {
                  background-color: #2563eb;
                  border-color: #3b82f6;
                  color: #ffffff;
                }
                .dc-clip-row {
                  background-color: #111827;
                  border: 1px solid #1e293b;
                  border-radius: 10px;
                  padding: 10px 12px;
                }
                """
            )
            Gtk.StyleContext.add_provider_for_screen(
                Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

            self.stop_event = threading.Event()
            self.pipeline: Gst.Element | None = None
            self.video_widget: Gtk.Widget | None = None
            self.active_mode = "live"  # "live" | "recordings" | "clip"
            self.streaming_enabled = bool(args.autostart)
            self.current_clip_url: str | None = None
            self.use_nvdec = (
                os.environ.get("DASHCAM_DECODER", "auto").lower() != "sw"
                and Gst.ElementFactory.find("nvv4l2decoder") is not None
                and Gst.ElementFactory.find("nvvidconv") is not None
            )

            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            root.get_style_context().add_class("dc-bg")
            self.add(root)

            # Main content stack (waiting card, live/clip video container, recordings browser)
            self.stack = Gtk.Stack()
            self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
            self.stack.set_transition_duration(120)
            root.pack_start(self.stack, True, True, 0)

            # Page 1: Waiting / Standby card
            wait_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            wait_wrap.set_valign(Gtk.Align.CENTER)
            wait_wrap.set_halign(Gtk.Align.CENTER)
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            card.get_style_context().add_class("dc-card")
            card.set_size_request(620, -1)

            badge = Gtk.Label(
                label=f"DASHCAM {args.label.upper()} ({args.camera_host})"
            )
            badge.get_style_context().add_class("dc-badge")
            if args.role == "rear":
                badge.get_style_context().add_class("dc-badge-rear")
            badge.set_halign(Gtk.Align.START)
            card.pack_start(badge, False, False, 0)

            self.wait_title = Gtk.Label(label=f"{args.label} Dashcam Stream")
            self.wait_title.get_style_context().add_class("dc-title")
            self.wait_title.set_halign(Gtk.Align.START)
            card.pack_start(self.wait_title, False, False, 0)

            self.wait_sub = Gtk.Label(
                label=f"Waiting for RTSP stream at {args.rtsp_url}..."
            )
            self.wait_sub.get_style_context().add_class("dc-sub")
            self.wait_sub.set_line_wrap(True)
            self.wait_sub.set_halign(Gtk.Align.START)
            card.pack_start(self.wait_sub, False, False, 0)

            start_btn = Gtk.Button(label=f"Start {args.label} Live View")
            start_btn.get_style_context().add_class("dc-btn")
            start_btn.get_style_context().add_class("dc-btn-primary")
            start_btn.connect("clicked", lambda *_: self.activate_live(force=True))
            card.pack_start(start_btn, False, False, 4)

            wait_wrap.pack_start(card, False, False, 0)
            self.stack.add_named(wait_wrap, "waiting")

            # Page 2: Live / Playback GStreamer video container
            self.video_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.video_box.get_style_context().add_class("dc-bg")
            self.stack.add_named(self.video_box, "video")

            # Page 3: Touch-friendly Recordings Browser
            rec_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            rec_wrap.set_border_width(14)
            rec_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            self.rec_title = Gtk.Label(label=f"{args.label} Recordings")
            self.rec_title.get_style_context().add_class("dc-title")
            self.rec_title.set_halign(Gtk.Align.START)
            rec_hdr.pack_start(self.rec_title, True, True, 0)

            refresh_btn = Gtk.Button(label="Refresh")
            refresh_btn.get_style_context().add_class("dc-btn")
            refresh_btn.connect("clicked", lambda *_: self._refresh_recordings_async())
            rec_hdr.pack_end(refresh_btn, False, False, 0)
            rec_wrap.pack_start(rec_hdr, False, False, 0)

            self.rec_status = Gtk.Label(label="Tap Refresh to load clips...")
            self.rec_status.get_style_context().add_class("dc-sub")
            self.rec_status.set_halign(Gtk.Align.START)
            rec_wrap.pack_start(self.rec_status, False, False, 0)

            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            self.rec_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            scroll.add(self.rec_list_box)
            rec_wrap.pack_start(scroll, True, True, 0)
            self.stack.add_named(rec_wrap, "recordings")

            # Bottom touch control bar
            bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            bar.get_style_context().add_class("dc-bar")

            self.live_btn = Gtk.Button(label=f"Live ({args.label})")
            self.live_btn.get_style_context().add_class("dc-btn")
            self.live_btn.get_style_context().add_class("dc-btn-primary")
            self.live_btn.connect("clicked", lambda *_: self.activate_live(force=True))
            bar.pack_start(self.live_btn, False, False, 0)

            self.rec_btn = Gtk.Button(label="Recordings")
            self.rec_btn.get_style_context().add_class("dc-btn")
            self.rec_btn.connect("clicked", lambda *_: self._open_recordings())
            bar.pack_start(self.rec_btn, False, False, 0)

            pip_btn = Gtk.Button(label="PiP")
            pip_btn.get_style_context().add_class("dc-btn")
            pip_btn.connect(
                "clicked", lambda *_: self._switch_cam_par_async(args.pip_par)
            )
            bar.pack_start(pip_btn, False, False, 0)

            reconn_btn = Gtk.Button(label="Reconnect")
            reconn_btn.get_style_context().add_class("dc-btn")
            reconn_btn.connect("clicked", lambda *_: self.activate_live(force=True))
            bar.pack_start(reconn_btn, False, False, 0)

            self.status_lbl = Gtk.Label(label="Standby")
            self.status_lbl.get_style_context().add_class("dc-sub")
            self.status_lbl.set_halign(Gtk.Align.END)
            bar.pack_end(self.status_lbl, True, True, 4)

            root.pack_end(bar, False, False, 0)
            self.stack.set_visible_child_name("waiting")

            self.connect("destroy", self._on_destroy)
            if args.control_sock:
                threading.Thread(target=self._control_server_loop, daemon=True).start()
            GLib.timeout_add(4000, self._poll_camera_health)

            if self.streaming_enabled:
                GLib.idle_add(self.activate_live, True)

        def _stop_pipeline(self) -> None:
            if self.pipeline is not None:
                try:
                    self.pipeline.set_state(Gst.State.NULL)
                except (GLib.Error, RuntimeError, AttributeError) as e:
                    log.debug("pipeline stop error: %s", e)
                self.pipeline = None
            if self.video_widget is not None:
                try:
                    self.video_box.remove(self.video_widget)
                    self.video_widget.destroy()
                except (GLib.Error, RuntimeError, AttributeError) as e:
                    log.debug("widget teardown error: %s", e)
                self.video_widget = None

        def _start_pipeline(
            self, desc: str, status_text: str, location: str | None = None
        ) -> None:
            self._stop_pipeline()
            log.info("[%s] Starting GStreamer pipeline: %s", args.role, desc)
            try:
                pipe = Gst.parse_launch(desc)
                if location is not None:
                    src = pipe.get_by_name("src")
                    if src is None:
                        raise RuntimeError("GStreamer pipeline missing 'src' element")
                    src.set_property("location", location)
                sink = pipe.get_by_name("sink")
                widget = sink.get_property("widget")
                self.video_box.pack_start(widget, True, True, 0)
                widget.show()
                self.video_widget = widget
                self.pipeline = pipe
                bus = pipe.get_bus()
                bus.add_signal_watch()
                bus.connect("message::error", self._on_gst_error)
                bus.connect("message::eos", self._on_gst_eos)
                pipe.set_state(Gst.State.PLAYING)
                self.stack.set_visible_child_name("video")
                self.status_lbl.set_text(status_text)
            except (GLib.Error, RuntimeError, AttributeError) as e:
                log.error("[%s] GStreamer start failed: %s", args.role, e)
                self.wait_sub.set_text(f"Stream error: {e}")
                self.status_lbl.set_text("Offline")
                self.stack.set_visible_child_name("waiting")

        def _on_gst_error(self, _bus, msg) -> None:
            err, _dbg = msg.parse_error()
            log.warning("[%s] GStreamer error: %s", args.role, err)
            self._stop_pipeline()
            self.wait_sub.set_text(
                f"Camera stream unavailable ({err.message}). Will retry when tab is active."
            )
            self.status_lbl.set_text("Disconnected")
            self.stack.set_visible_child_name("waiting")

        def _on_gst_eos(self, _bus, _msg) -> None:
            log.info("[%s] Stream EOS", args.role)
            self._stop_pipeline()
            if self.active_mode == "clip":
                self.stack.set_visible_child_name("recordings")
                self.status_lbl.set_text("Clip finished")
            elif self.streaming_enabled:
                GLib.timeout_add(1500, self._retry_live_once)

        def _retry_live_once(self) -> bool:
            if (
                self.streaming_enabled
                and self.active_mode == "live"
                and self.pipeline is None
            ):
                self.activate_live(force=False)
            return False

        def _switch_cam_par_async(self, par: int) -> None:
            def _worker() -> None:
                try:
                    novatek_cgi_get(
                        args.camera_host, f"cmd=3028&par={par}", timeout=2.5
                    )
                    time.sleep(0.25)
                except (OSError, urllib.error.URLError) as e:
                    log.debug("cmd=3028&par=%d failed: %s", par, e)
                GLib.idle_add(self._launch_live_pipeline, par)

            threading.Thread(target=_worker, daemon=True).start()

        def _launch_live_pipeline(self, par: int | None = None) -> bool:
            if not self.streaming_enabled or self.active_mode != "live":
                return False
            desc = build_rtsp_pipeline_desc(
                args.rtsp_url, use_nvdec=self.use_nvdec, latency_ms=args.latency_ms
            )
            tag = f"Live {args.label}" + (f" (ch {par})" if par is not None else "")
            self._start_pipeline(desc, tag, location=args.rtsp_url)
            return False

        def activate_live(self, force: bool = False) -> bool:
            self.streaming_enabled = True
            self.active_mode = "live"
            self.current_clip_url = None
            if args.channel_par is not None and args.channel_par >= 0:
                self.status_lbl.set_text(f"Switching to {args.label}...")
                self._switch_cam_par_async(args.channel_par)
            elif force or self.pipeline is None:
                self._launch_live_pipeline(None)
            return False

        def pause_stream(self) -> bool:
            self.streaming_enabled = False
            self._stop_pipeline()
            self.wait_sub.set_text(
                f"{args.label} stream paused (another dashcam tab is active). Tap {args.label} to resume."
            )
            self.status_lbl.set_text("Paused")
            if self.active_mode != "recordings":
                self.stack.set_visible_child_name("waiting")
            return False

        def _open_recordings(self) -> None:
            self.active_mode = "recordings"
            self._stop_pipeline()
            self.stack.set_visible_child_name("recordings")
            self._refresh_recordings_async()

        def _refresh_recordings_async(self) -> None:
            self.rec_status.set_text(
                f"Loading {args.label} clips from {args.camera_host}..."
            )

            def _worker() -> None:
                clips = fetch_clips(args.camera_host, args.role)
                GLib.idle_add(self._populate_recordings, clips)

            threading.Thread(target=_worker, daemon=True).start()

        def _populate_recordings(self, clips: list[DashcamClip]) -> bool:
            for child in list(self.rec_list_box.get_children()):
                self.rec_list_box.remove(child)
                child.destroy()

            if not clips:
                self.rec_status.set_text(
                    f"No clips found (is dashcam Wi-Fi connected to {args.camera_host}?)"
                )
                return False

            self.rec_status.set_text(
                f"Showing newest {min(40, len(clips))} of {len(clips)} {args.label} clips"
            )
            for clip in clips[:40]:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                row.get_style_context().add_class("dc-clip-row")
                tag = "[RO] " if clip.locked else ""
                lbl = Gtk.Label(
                    label=f"{tag}{clip.name}\n{clip.timestamp}  •  {clip.size_label}"
                )
                lbl.set_halign(Gtk.Align.START)
                row.pack_start(lbl, True, True, 0)

                play_b = Gtk.Button(label="Play")
                play_b.get_style_context().add_class("dc-btn")
                play_b.get_style_context().add_class("dc-btn-primary")
                play_b.connect("clicked", lambda _b, c=clip: self._play_clip(c))
                row.pack_end(play_b, False, False, 0)

                dl_b = Gtk.Button(label="Save")
                dl_b.get_style_context().add_class("dc-btn")
                dl_b.connect("clicked", lambda _b, c=clip: self._download_clip_async(c))
                row.pack_end(dl_b, False, False, 0)

                self.rec_list_box.pack_start(row, False, False, 0)
            self.rec_list_box.show_all()
            return False

        def _play_clip(self, clip: DashcamClip) -> None:
            self.active_mode = "clip"
            self.streaming_enabled = False
            self.current_clip_url = clip.url
            desc = build_http_playback_pipeline_desc(clip.url, use_nvdec=self.use_nvdec)
            self._start_pipeline(desc, f"Playing {clip.name}", location=clip.url)

        def _download_clip_async(self, clip: DashcamClip) -> None:
            out_dir = Path(args.recordings_dir).resolve()
            safe_name = sanitize_clip_name(clip.name)
            if not safe_name:
                self.rec_status.set_text(
                    f"Rejected unsafe clip filename: {clip.name!r}"
                )
                return
            self.rec_status.set_text(f"Downloading {safe_name} -> {out_dir}...")

            def _worker() -> None:
                try:
                    out_dir.mkdir(parents=True, exist_ok=True)
                    dest = (out_dir / safe_name).resolve()
                    if not dest.is_relative_to(out_dir):
                        raise ValueError(f"Unsafe clip destination: {safe_name!r}")
                    req = urllib.request.Request(
                        clip.url, headers={"Connection": "close"}
                    )
                    with (
                        urllib.request.urlopen(req, timeout=30) as resp,
                        open(dest, "wb") as f,
                    ):
                        while True:
                            chunk = resp.read(262144)
                            if not chunk:
                                break
                            f.write(chunk)
                    GLib.idle_add(
                        self.rec_status.set_text,
                        f"Saved {safe_name} ({format_size_bytes(dest.stat().st_size)})",
                    )
                except (OSError, ValueError, urllib.error.URLError) as e:
                    GLib.idle_add(
                        self.rec_status.set_text, f"Download failed ({safe_name}): {e}"
                    )

            threading.Thread(target=_worker, daemon=True).start()

        def _poll_camera_health(self) -> bool:
            if self.stop_event.is_set():
                return False
            if getattr(self, "_health_polling", False):
                return True
            self._health_polling = True

            def _worker() -> None:
                try:
                    info = fetch_dashcam_info(args.camera_host)
                    GLib.idle_add(self._apply_camera_health, info)
                finally:
                    self._health_polling = False

            threading.Thread(target=_worker, daemon=True).start()
            return True

        def _apply_camera_health(self, info: dict[str, str]) -> bool:
            if info["online"] == "1":
                if self.streaming_enabled and self.active_mode == "live":
                    if self.pipeline is None:
                        self.activate_live(False)
                else:
                    self.status_lbl.set_text(f"Online • SD free {info['free_label']}")
            elif self.pipeline is None:
                self.status_lbl.set_text(f"Offline ({args.camera_host})")
            return False

        def _control_server_loop(self) -> None:
            sock_path = Path(args.control_sock)
            sock_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                sock_path.unlink(missing_ok=True)
            except OSError:
                pass
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            os.chmod(sock_path, 0o660)
            srv.listen(4)
            srv.settimeout(1.0)
            while not self.stop_event.is_set():
                try:
                    conn, _ = srv.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                conn.settimeout(2.0)
                try:
                    raw = conn.recv(4096).decode("utf-8", "replace").strip()
                    cmd = json.loads(raw) if raw else {}
                    action = cmd.get("cmd")
                    if action == "activate":
                        GLib.idle_add(self.activate_live, True)
                        conn.sendall(b'{"ok":true,"state":"active"}\n')
                    elif action == "pause":
                        GLib.idle_add(self.pause_stream)
                        conn.sendall(b'{"ok":true,"state":"paused"}\n')
                    elif action == "recordings":
                        GLib.idle_add(self._open_recordings)
                        conn.sendall(b'{"ok":true,"state":"recordings"}\n')
                    else:
                        conn.sendall(
                            json.dumps(
                                {
                                    "ok": True,
                                    "role": args.role,
                                    "mode": self.active_mode,
                                    "streaming": self.streaming_enabled,
                                }
                            ).encode()
                            + b"\n"
                        )
                except (OSError, ValueError) as e:
                    try:
                        conn.sendall(
                            json.dumps({"ok": False, "error": str(e)}).encode() + b"\n"
                        )
                    except OSError:
                        pass
                finally:
                    conn.close()
            srv.close()

        def _on_destroy(self, *_args) -> None:
            self.stop_event.set()
            self._stop_pipeline()
            Gtk.main_quit()

    win = DashcamViewerWindow()
    win.show_all()
    signal.signal(signal.SIGINT, lambda *_: Gtk.main_quit())
    signal.signal(signal.SIGTERM, lambda *_: Gtk.main_quit())
    Gtk.main()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="nixpilot Dashcam GTK3 + GStreamer Viewer")
    p.add_argument("--role", choices=("front", "rear"), required=True)
    p.add_argument("--label", default="Front")
    p.add_argument("--app-id", default="aa-dash-front")
    p.add_argument("--camera-host", default="192.168.1.254")
    p.add_argument("--rtsp-url", default="rtsp://192.168.1.254/xxx.mov")
    p.add_argument("--channel-par", type=int, default=-1)
    p.add_argument("--pip-par", type=int, default=2)
    p.add_argument("--latency-ms", type=int, default=80)
    p.add_argument("--recordings-dir", default="/var/lib/nixpilot-dashcam/recordings")
    p.add_argument("--control-sock", default="")
    p.add_argument("--autostart", action="store_true")
    args = p.parse_args(argv)
    return run_gtk_viewer(args)


if __name__ == "__main__":
    raise SystemExit(main())
