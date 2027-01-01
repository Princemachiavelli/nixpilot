#!/usr/bin/env python3
"""Compare the design with the manufacturer data sheets.

datasheets.json was written from the data sheet drawings of each LCSC part, without the pin map of
the board: pin names, the position of each metal terminal in TOP view, the polarity mark and the
ratings. It does not come from KiCad or EasyEDA, so this check finds an error that the other checks
cannot find (a wrong or mirrored library footprint, or a wrong pin map in generate_board.py).

  1. Each BOM part has an entry, the part number is the one in the JLCPCB catalog, and the value in
     generate_board.py is the value in the data sheet.
  2. All terminals of the part are on the KiCad pads with the correct number, in one of the four
     rotations. A part that fits only as a mirror image is an error.
  3. Each terminal function of the data sheet is on the intended net (INTENT below).
  4. The EasyEDA footprint has the same terminals at the same positions, and the EasyEDA pin names
     agree with the data sheet. The CPL rotation is for this footprint, so this confirms the
     orientation that JLCPCB uses. The names are necessary for a part with two terminals: EasyEDA
     can give number 1 to the anode and KiCad to the cathode.

After a change of a part: read its data sheet, and write the new entry by hand.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_board as gb
from checks import Report
from verify_jlc import PAD_ALIAS

DATASHEETS = gb.OUT_DIR / "datasheets.json"

# Terminal function in the data sheet -> net. This is the circuit that we want, written with
# function names and not with pin numbers. "" = not connected.
DIODE = ("cathode", "anode")
FET = ("G", "S", "D")
INTENT: dict[str, dict[str, str]] = {
    "U8": {
        "CB": "BUCK_BOOT",
        "GND": "GND",
        "FB": "BUCK_FB",
        "SHDN": "",  # open = on (internal pull-up)
        "VIN": "+12V_PROT",
        "SW": "BUCK_SW",
    },
    "U9": {"VSS": "GND", "VOUT": "+3V3", "VIN": "+5V"},
    "U7": {
        "TXD": "CAN_TX",
        "GND": "GND",
        "VCC": "+5V",
        "RXD": "CAN_RX",
        "VIO": "+3V3",
        "CANL": "CAN_L",
        "CANH": "CAN_H",
        "STB": "CAN_STB",
    },
    "D7": {"line 1": "CAN_H", "line 2": "CAN_L", "common (GND)": "GND"},
    "U10": {
        "VBAT": "+3V3",
        "VREF+": "+3V3",
        "VDD/VDDA": "+3V3",
        "VSS/VSSA": "GND",
        "PF0-OSC_IN": "OSC_IN",
        "PF1-OSC_OUT": "OSC_OUT",
        "PF2-NRST": "NRST",
        "PA0": "ADC_WHL_CRM",
        "PA1": "ADC_ES_CRM",
        "PA4": "ADC_ES_CR_P",
        "PA5": "ADC_WHL_CR_P",
        "PA11[PA9]": "USB_DM",
        "PA12[PA10]": "USB_DP",
        "PA13": "SWDIO",
        "PA14-BOOT0": "SWCLK_BOOT0",
        "PB0": "CH_SET",
        "PB1": "CH_DIST_DN",
        "PB2": "CH_RES",
        "PB5": "CAN_STB",
        "PB8": "CAN_RX",
        "PB9": "CAN_TX",
        "PC3": "CH_LKAS",
        "PC4": "CH_DIST_UP",
        "PC5": "CH_MAIN",
        "PC6": "RELAY_EN",
        "PC7": "CH_IDLE",
        "PC12": "LED_CAN",
        "PD6": "LED_STAT",
    },
    "K1": {
        "coil +": "+5V",
        "coil -": "RELAY_COIL_N",
        "COM pole A": "WHL_CR_P",
        "NC pole A": "ES_CR_P",
        "NO pole A": "SENSE_WHL_CR_P",
        "COM pole B": "WHL_CRM",
        "NC pole B": "ES_CRM",
        "NO pole B": "SENSE_WHL_CRM",
    },
    "D1": dict(zip(DIODE, ("+12V_PROT", "+12V_FUSED"), strict=True)),
    "D2": dict(zip(DIODE, ("+12V_FUSED", "GND"), strict=True)),
    "D3": dict(zip(DIODE, ("BUCK_SW", "GND"), strict=True)),
    "D4": dict(zip(DIODE, ("+5V", "+5V_BUCK"), strict=True)),
    "D5": dict(zip(DIODE, ("+5V", "USB_VBUS"), strict=True)),
    "D6": dict(zip(DIODE, ("+5V", "RELAY_COIL_N"), strict=True)),
    "LED1": dict(zip(DIODE, ("GND", "LED1_A"), strict=True)),
    "LED2": dict(zip(DIODE, ("GND", "LED2_A"), strict=True)),
    "C1": {"+": "+12V_PROT", "-": "GND"},
    "Q1": dict(zip(FET, ("RELAY_GATE", "GND", "RELAY_COIL_N"), strict=True)),
    "Q2": dict(zip(FET, ("CH_IDLE", "CRG", "SW_IDLE_CRP"), strict=True)),
    "Q3": dict(zip(FET, ("CH_RES", "CRG", "SW_RES"), strict=True)),
    "Q4": dict(zip(FET, ("CH_SET", "CRG", "SW_SET"), strict=True)),
    "Q5": dict(zip(FET, ("CH_DIST_UP", "CRG", "SW_DIST_UP"), strict=True)),
    "Q6": dict(zip(FET, ("CH_DIST_DN", "CRG", "ES_CR_P"), strict=True)),
    "Q7": dict(zip(FET, ("CH_MAIN", "CRG", "ES_CRM"), strict=True)),
    "Q8": dict(zip(FET, ("CH_LKAS", "CRG", "SW_LKAS"), strict=True)),
    "Q9": dict(zip(FET, ("CH_IDLE", "CRG", "SW_IDLE_CRM"), strict=True)),
    "J1": {
        "circuit 1": "+12V_IGN",
        "circuit 2": "GND",
        "circuit 3": "CAN_H",
        "circuit 4": "CAN_L",
    },
    "J2": {
        "circuit 1": "WHL_CR_P",
        "circuit 2": "WHL_CRM",
        "circuit 3": "CRG",
        "circuit 4": "ES_CR_P",
        "circuit 5": "ES_CRM",
        "circuit 6": "CRG",
    },
    "J3": {
        "GND": "GND",
        "VBUS": "USB_VBUS",
        "CC1": "USB_CC1",
        "CC2": "USB_CC2",
        "DP1 (D+)": "USB_DP",
        "DP2 (D+)": "USB_DP",
        "DN1 (D-)": "USB_DM",
        "DN2 (D-)": "USB_DM",
        "SBU1": "",
        "SBU2": "",
        "SHELL": "GND",
    },
}
# Values that a data sheet or a standard gives: (minimum, maximum, reason). The function of the other
# values is checked with these values in verify_spice.py and verify_design.py.
K, N, P = 1e3, 1e-9, 1e-12
REQUIRED = {
    ("R22", "R23"): (4.6 * K, 5.6 * K, "USB-C: Rd 5.1 kohm +/-10 % on each CC pin"),
    ("R24",): (118, 122, "ISO 11898-2: 120 ohm termination"),
    ("C8", "C9"): (10 * P, 14 * P, "X1: load 9 pF = C/2 + approx. 3 pF"),
    ("C7", "C14", "C19"): (100 * N, 1000 * N, "U10 and U7: 100 nF at each supply pin"),
    ("C15",): (100 * N, 100 * N, "U10 NRST: 100 nF"),
    ("C16", "C17", "C18", "C21"): (
        100 * N,
        100 * N,
        "ADC filter: time constants in cosim.py",
    ),
    ("C20",): (100 * N, 470 * N, "U8: 0.1 uF or more between CB and SW"),
    ("R1", "R2", "R3", "R4", "R5", "R6", "R21", "R39"): (
        4.7 * K,
        22 * K,
        "gate pull-down: off when the MCU is in reset, and 0.3 mA load only",
    ),
    ("R34",): (4.7 * K, 47 * K, "U7 STB pull-up: standby until the firmware starts"),
}
# A crystal, resistor, capacitor (except C1), inductor, fuse, switch or jumper has no polarity
NO_POLARITY = r"(R|C|L|F|SW|JP)\d+|X1"

# Data sheet terminal name or number -> KiCad pad name, where they are not the same
PAD_OF: dict[str, dict[str, str]] = {
    "cathode": {"*": "1"},
    "anode": {"*": "2"},
    "+": {"C1": "1"},
    "-": {"C1": "2"},
    "SHELL": {"J3": "SH"},
    "coil +": {"K1": "A1"},
    "coil -": {"K1": "A2"},
    "COM pole A": {"K1": "11"},
    "NC pole A": {"K1": "12"},
    "NO pole A": {"K1": "14"},
    "COM pole B": {"K1": "21"},
    "NC pole B": {"K1": "22"},
    "NO pole B": {"K1": "24"},
}
# Different names for the same terminal (after norm())
SAME_NAME = {
    "K": "CATHODE",
    "C": "CATHODE",
    "A": "ANODE",
    "VSS": "GND",
    "EH": "SHELL",
    "OSC1": "CRYSTAL",
    "OSC2": "CRYSTAL",
}
MIN_ON_PAD = 0.60  # part of the terminal area that must be on the pad
ROTATIONS = {
    0: (1, 0, 0, 1),
    90: (0, 1, -1, 0),
    180: (-1, 0, 0, -1),
    270: (0, -1, 1, 0),
}

Box = tuple[float, float, float, float]  # center x, center y, width, height


def on_pad(terminal: Box, pad: Box) -> float:
    (ax, ay, aw, ah), (bx, by, bw, bh) = terminal, pad
    w = min(ax + aw / 2, bx + bw / 2) - max(ax - aw / 2, bx - bw / 2)
    h = min(ay + ah / 2, by + bh / 2) - max(ay - ah / 2, by - bh / 2)
    return max(w, 0.0) * max(h, 0.0) / (aw * ah)


def turned(box: Box, rot: int, mirror: bool) -> Box:
    x, y, w, h = box
    a, b, c, d = ROTATIONS[rot]
    x = -x if mirror else x
    return (a * x + b * y, c * x + d * y, *((h, w) if rot in (90, 270) else (w, h)))


def center(boxes: list[Box]) -> tuple[float, float]:
    """Middle of the area that the terminals cover."""
    xs, ys = [b[0] for b in boxes], [b[1] for b in boxes]
    return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2


def fits(
    pins: list[tuple[str, Box]], pads: list[tuple[str, Box]], mirror: bool
) -> list[int]:
    """Rotations in which each terminal is on a pad with its name, and each pad has a terminal."""
    good = []
    px, py = center([b for _, b in pads])
    for rot in ROTATIONS:
        boxes = [(name, turned(b, rot, mirror)) for name, b in pins]
        cx, cy = center([b for _, b in boxes])
        used = set()
        for name, (x, y, w, h) in boxes:
            at = (x - cx + px, y - cy + py, w, h)
            hit = next(
                (
                    i
                    for i, (pad, box) in enumerate(pads)
                    if pad == name and on_pad(at, box) >= MIN_ON_PAD
                ),
                None,
            )
            if hit is None:
                break
            used.add(hit)
        else:
            if {pads[i][1] for i in used} == {b for _, b in pads}:
                good.append(rot)
    return good


def pad_name(ref: str, number: str, pin: dict) -> str:
    names = PAD_OF.get(pin["name"], {})
    return names.get(ref) or names.get("*") or number


def kicad_pads(comp: gb.Comp) -> list[tuple[str, Box]]:
    """Pads in the frame of the footprint (rotation 0), y down."""
    saved = comp.x, comp.y, comp.rot
    comp.x = comp.y = comp.rot = 0.0
    pads = gb.parse_footprint_pads(comp)[1]
    comp.x, comp.y, comp.rot = saved
    return [(p.pad_num, (p.wx, p.wy, p.sx, p.sy)) for p in pads if not p.is_npth]


def norm(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def quantity(text: str) -> float | None:
    """First resistance (ohm), capacitance, inductance or frequency in a text, in base units."""
    m = re.search(r"([\d.]+) ?(ohm\b|[pnu]F|uH|MHz|[Rk](?![a-z]))", text)
    if not m:
        return None
    scale = {"k": 1e3, "p": 1e-12, "n": 1e-9, "u": 1e-6, "M": 1e6}.get(m[2][0], 1.0)
    return float(f"{float(m[1]) * scale:.6g}")


def same_terminal(a: str, b: str) -> bool:
    a, b = (SAME_NAME.get(norm(s), norm(s)) for s in (a, b))
    return a.startswith(b) or b.startswith(a)


def check_value(rep: Report, comp: gb.Comp, part: dict) -> None:
    if re.fullmatch(r"([RCL]|X)\d+", comp.ref):
        value = quantity(part["ratings"].get("R") or part["description"])
        if value is None or {quantity(comp.value), quantity(comp.comment)} != {value}:
            rep.error(
                f"{comp.ref}: value {comp.value!r} ({comp.comment}), but {comp.lcsc} is "
                f"{part['description']}"
            )


def check_terminals(rep: Report, comp: gb.Comp, part: dict, easyeda: dict) -> None:
    """The terminals of the data sheet are on the KiCad pads and on the EasyEDA pads."""
    # Data sheet frame: y up. KiCad frame: y down.
    pins = [
        (
            pad_name(comp.ref, num, p),
            # No terminal size in the data sheet of J1 and J2: use the center
            (p["x"], -p["y"], p["w"] or 0.01, p["h"] or 0.01),
        )
        for num, p in part["pins"].items()
    ]
    pads = kicad_pads(comp)
    if not fits(pins, pads, mirror=False):
        mirrored = " It fits only as a MIRROR IMAGE." if fits(pins, pads, True) else ""
        rep.error(
            f"{comp.ref} ({comp.lcsc}): the terminals are not on the KiCad pads.{mirrored}"
        )
    alias = PAD_ALIAS.get(comp.lcsc, {})
    jlc = [
        (name, (x, y, w, h))
        for num, x, y, w, h in easyeda["pads"]
        for name in alias.get(num, {num})
    ]
    if not fits(pins, jlc, mirror=False):
        rep.error(
            f"{comp.ref} ({comp.lcsc}): the terminals are not on the EasyEDA pads"
        )


def check_easyeda_names(rep: Report, comp: gb.Comp, part: dict, easyeda: dict) -> None:
    """The EasyEDA pin names agree with the data sheet."""
    on_kicad = {
        pad_name(comp.ref, num, p): p["name"] for num, p in part["pins"].items()
    }
    alias = PAD_ALIAS.get(comp.lcsc, {})
    names = easyeda["pins"]
    for num, name in names.items():
        for pad in alias.get(num, {num}):
            if not name.isdigit() and not same_terminal(name, on_kicad[pad]):
                rep.error(
                    f"{comp.ref} ({comp.lcsc}): EasyEDA pad {num} is {name!r}, but KiCad pad {pad} "
                    f"is {on_kicad[pad]!r}. Correct jlc_rot_offset and PAD_ALIAS"
                )
    if (
        comp.ref in INTENT
        and len(names) == 2
        and all(n.isdigit() for n in names.values())
        and "easyeda_polarity" not in part
    ):
        rep.error(
            f"{comp.ref} ({comp.lcsc}): no evidence for the polarity of the EasyEDA pads"
        )


def check_functions(rep: Report, comp: gb.Comp, part: dict) -> None:
    """Each terminal function is on the intended net."""
    want = INTENT.get(comp.ref)
    if want is None:
        if not re.fullmatch(NO_POLARITY, comp.ref):
            rep.error(f"{comp.ref}: no entry in INTENT")
        return
    for name in sorted(set(want) - {p["name"] for p in part["pins"].values()}):
        rep.error(f"{comp.ref}: the data sheet has no terminal {name!r}")
    for num, p in part["pins"].items():
        net = comp.pins.get(pad_name(comp.ref, num, p), "")
        if net != want.get(p["name"], ""):
            rep.error(
                f"{comp.ref} pin {num} ({p['name']}): net {net or 'open'!r}, "
                f"intended {want.get(p['name'], '') or 'open'!r}"
            )


def check_required_values(rep: Report, placed: list[gb.Comp]) -> None:
    values = {c.ref: quantity(c.value) for c in placed}
    for refs, (low, high, why) in REQUIRED.items():
        for ref in refs:
            if not low * 0.999 <= (values.get(ref) or 0.0) <= high * 1.001:
                rep.error(
                    f"{ref} = {values.get(ref)}: must be {low:g} to {high:g} ({why})"
                )


def main() -> int:
    rep = Report()
    facts = json.loads(DATASHEETS.read_text(encoding="utf-8"))
    catalog = gb.load_jlc_parts()
    placed = [c for c in gb.COMPONENTS if c.lcsc and not c.dnp]
    codes = {c.lcsc for c in placed}
    for code in sorted(codes ^ set(facts)):
        rep.error(
            f"{code} is {'not ' if code in codes else 'only '}in {DATASHEETS.name}"
        )
    for code in sorted(codes & set(facts), key=lambda s: int(s[1:])):
        part, easyeda = facts[code], catalog[code]
        if not norm(easyeda["mfr"]).startswith(norm(part["mpn"])):
            rep.error(
                f"{code}: data sheet of {part['mpn']}, but the catalog has {easyeda['mfr']}"
            )
        for comp in (c for c in placed if c.lcsc == code):
            check_value(rep, comp, part)
            check_terminals(rep, comp, part, easyeda)
            check_easyeda_names(rep, comp, part, easyeda)
            check_functions(rep, comp, part)
    check_required_values(rep, placed)
    if not rep.errors:
        rep.check(
            True,
            f"{len(placed)} parts ({len(codes)} data sheets): terminals on the correct KiCad "
            f"and EasyEDA pads, not mirrored; {sum(len(v) for v in INTENT.values())} pin functions "
            "on the intended nets",
        )
    return rep.end("DATA SHEET CHECK")


if __name__ == "__main__":
    raise SystemExit(main())
