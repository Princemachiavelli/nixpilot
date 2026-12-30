#!/usr/bin/env python3
"""Write one HTML file with the 3D model, the viewer and the part data. build_3d.sh uses this file.

make_viewer.py VIEWER_JS MODEL_GLB OUTPUT_HTML
"""

import base64
import gzip
import json
import sys
from pathlib import Path

B = str(Path(__file__).resolve().parent.parent)
js, glb, out = sys.argv[1:]
sys.path.insert(0, B)
import generate_board as g

lock = json.loads((Path(B) / "jlc_parts.json").read_text())
P = {}
main = {
    "J1": "Power / CAN",
    "J2": "Wheel / EyeSight",
    "J3": "USB-C",
    "JP1": "120R jumper",
    "K1": "Relay CR+",
    "K2": "Relay CRM",
    "U10": None,
    "U7": None,
    "U8": None,
    "U9": None,
    "SW1": "BOOT",
    "SW2": "RESET",
    "L1": None,
    "C1": None,
    "X1": None,
    "F1": None,
    "D2": None,
}
for c in g.COMPONENTS:
    if c.ref.startswith(("TP", "NT")):
        continue
    k = lock.get(c.lcsc or "", {})
    mfr = k.get("mfr", "")
    nets = []
    for n in c.pins.values():
        if n and n not in nets:
            nets.append(n)
    P[c.ref] = {
        "value": c.value,
        "lcsc": c.lcsc or "",
        "mfr": mfr,
        "pkg": k.get("package", "") if k.get("package", "").isascii() else "",
        "note": c.comment or "",
        "nets": ", ".join(nets) if len(nets) < 13 else "",
        "main": c.ref in main,
        "short": (main.get(c.ref) or c.value),
    }
h = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Cruise switch interposer Rev 2.3</title><style>
html,body{margin:0;height:100%;overflow:hidden;font:14px system-ui,sans-serif;color:#1c2430;background:linear-gradient(#f5f7f9,#c6cdd6)}#view canvas{display:block}
#bar{position:fixed;left:12px;top:12px;background:#ffffffe8;border-radius:8px;padding:8px 12px;box-shadow:0 1px 5px #0003}#bar label{margin-right:8px}#bar input[type=text]{width:150px}#bar small{display:block;color:#56606e;margin-top:5px}
#labels{position:fixed;inset:0;pointer-events:none;overflow:hidden}.lb{position:absolute;left:0;top:0;display:none;pointer-events:auto;cursor:pointer;white-space:nowrap;font-size:10px;line-height:12px;padding:0 3px;border-radius:3px;background:#ffffffd9;color:#1c2430}.lb.main{font-size:12px;line-height:16px;padding:0 5px;background:#14304fe6;color:#fff}.lb.sel{background:#e07a00;color:#fff;z-index:2}
#info{position:fixed;right:12px;top:12px;max-width:330px;display:none;background:#fffffff2;border-radius:8px;padding:10px 14px;box-shadow:0 1px 5px #0003}#info h3{margin:0 0 6px;font-size:16px}#info small{color:#56606e}#load{position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);font-size:18px}</style>
<div id="view"></div><div id="labels"></div><div id="load">Loading the model...</div><div id="info"></div>
<div id="bar">Labels: <label><input type="radio" name="l" value="main">main</label><label><input type="radio" name="l" value="all">all</label><label><input type="radio" name="l" value="off">off</label> <input type="text" id="find" placeholder="Find: R24, C703015"> <button id="top">Top</button> <button id="iso">Angle</button><small>Drag: rotate. Scroll: zoom. Right-drag: move. Click a part for its details. <span id="n"></span></small></div>
<script id="glb" type="text/plain">"""
Path(out).write_text(
    h
    + base64.b64encode(gzip.compress(Path(glb).read_bytes(), 9, mtime=0)).decode()
    + "</script><script>window.PARTS="
    + json.dumps(P).replace("<", "\\u003c")
    + "</script><script>"
    + Path(js).read_text(encoding="utf-8").replace("</script", "<\\/script")
    + "</script></html>",
    encoding="utf-8",
)
