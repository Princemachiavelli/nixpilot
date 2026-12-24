"""Unit tests for pkgs/nixpilot-dashcam/dashcam_viewer.py (Novatek XML/HTML parsing, camera filter, GStreamer pipelines, sanitization)."""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from dashcam_viewer import (
    build_http_playback_pipeline_desc,
    build_rtsp_pipeline_desc,
    classify_clip_camera,
    format_size_bytes,
    parse_novatek_html_dir,
    parse_novatek_xml_file_list,
    sanitize_clip_name,
)


def test_classify_clip_camera():
    assert classify_clip_camera("2026_1220_175919_006417F.MP4") == "front"
    assert classify_clip_camera("2026_1220_175919_006417R.MP4") == "rear"
    assert classify_clip_camera("2026_1220_175919_006417I.MP4") == "interior"
    assert classify_clip_camera("clip_001.mp4") == "unknown"


def test_parse_novatek_xml_file_list():
    sample = """<?xml version="1.0" encoding="UTF-8" ?>
<LIST>
<ALLFile><File>
<NAME>2026_1024_182550_000366R.MP4</NAME>
<FPATH>A:\\DCIM\\Movie\\RO\\2026_1024_182550_000366R.MP4</FPATH>
<SIZE>75497472</SIZE>
<TIME>2026/10/24 18:26:22</TIME>
</File></ALLFile>
<ALLFile><File>
<NAME>2026_1220_175919_006418F.MP4</NAME>
<FPATH>A:\\DCIM\\Movie\\2026_1220_175919_006418F.MP4</FPATH>
<SIZE>299892736</SIZE>
<TIME>2026/12/20 18:01:19</TIME>
</File></ALLFile>
</LIST>"""
    clips = parse_novatek_xml_file_list(sample, "192.168.1.254")
    assert len(clips) == 2
    # Newest first
    assert clips[0].name == "2026_1220_175919_006418F.MP4"
    assert clips[0].camera == "front"
    assert clips[0].locked is False
    assert (
        clips[0].url == "http://192.168.1.254/DCIM/Movie/2026_1220_175919_006418F.MP4"
    )
    assert clips[1].name == "2026_1024_182550_000366R.MP4"
    assert clips[1].camera == "rear"
    assert clips[1].locked is True
    assert (
        clips[1].url
        == "http://192.168.1.254/DCIM/Movie/RO/2026_1024_182550_000366R.MP4"
    )


def test_parse_novatek_html_dir():
    html = (
        '<tr><td><a href="/DCIM/Movie/2026_1214_201617_005453R.MP4"><b>2026_1214_201617_005453R.MP4</b></a>'
        "<td align=right> 274.00 MB<td align=right>2026/12/14 20:18:18"
        '<tr><td><a href="/DCIM/Movie/2026_1214_201617_005452F.MP4"><b>2026_1214_201617_005452F.MP4</b></a>'
        "<td align=right> 286.00 MB<td align=right>2026/12/14 20:18:18"
    )
    clips = parse_novatek_html_dir(html, "192.168.1.254")
    assert len(clips) == 2
    by_cam = {c.camera: c for c in clips}
    assert by_cam["front"].size_label == "286.00 MB"
    assert (
        by_cam["rear"].url
        == "http://192.168.1.254/DCIM/Movie/2026_1214_201617_005453R.MP4"
    )


def test_pipeline_builders_and_size_format():
    nv = build_rtsp_pipeline_desc("rtsp://192.168.1.254/xxx.mov", use_nvdec=True)
    sw = build_rtsp_pipeline_desc("rtsp://192.168.1.254/xxx.mov", use_nvdec=False)
    assert "nvv4l2decoder" in nv and "protocols=tcp" in nv and "gtksink" in nv
    assert "avdec_h264" in sw and "gtksink" in sw

    clip_pipe = build_http_playback_pipeline_desc(
        "http://192.168.1.254/DCIM/Movie/clip.MP4", use_nvdec=True
    )
    assert "souphttpsrc" in clip_pipe and "qtdemux" in clip_pipe
    assert format_size_bytes(1109786624) == "1.03 GB"
    assert format_size_bytes(274 * 1024 * 1024) == "274.0 MB"


def test_clip_name_sanitization_and_no_pipeline_url_interpolation():
    assert sanitize_clip_name("../../etc/passwd") == "passwd"
    assert sanitize_clip_name("..") == ""
    assert (
        sanitize_clip_name("2026_1220_175919_006418F.MP4")
        == "2026_1220_175919_006418F.MP4"
    )
    # Untrusted URLs must never be interpolated into Gst.parse_launch pipeline strings
    evil = 'http://192.168.1.254/a" ! filesink location=/tmp/pwn ! "'
    assert "filesink" not in build_http_playback_pipeline_desc(evil, use_nvdec=False)
    assert "filesink" not in build_rtsp_pipeline_desc(evil, use_nvdec=False)
