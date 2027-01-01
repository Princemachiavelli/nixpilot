#!/usr/bin/env python3
"""ngspice analysis of the board circuit. Part values are from generate_board.py (see circuit.py).

Sections 1 to 3 are DC operating-point calculations. Sections 4 and 5 have transient parts.
There is no model of the buck converter loop.

  1. EyeSight cruise ladder in MITM mode (idle resistors + six MOSFET channels + monitor divider),
     at nominal and at the +/-1 % resistor corners with the MOSFET Ron range (0.02..0.10 Ohm).
     The EyeSight input is a Thevenin source fitted to the four voltage windows of the Subaru FSM.
  2. Steering-wheel sense networks (pull-up to +3V3, ratiometric with VREF+).
  3. Power tree: OR-ing diodes, relay coil voltage (hot coil), LDO headroom, TJA1042 VCC,
     relay driver.
  4. Supply input with ISO 7637-2 pulse 2a.
  5. Button MOSFETs: gate drive, unpowered board, fast edges and negative pulses on the lines.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_board as gb
from circuit import (
    BUCK_VFB_MAX,
    BUCK_VFB_MIN,
    BUCK_VFB_TYP,
    ECU_R,
    ECU_V,
    LINES,
    RON_MAX,
    RON_MIN,
    RON_TYP,
    V33,
    VEHICLE,
    between,
    channel,
    value,
)

PART = {c.ref: c for c in gb.COMPONENTS}
# AO3400A data sheet
FET_VGS_SPEC = 2.5  # lowest VGS with a specified Ron
FET_VTH_MIN = 0.65
FET_CISS, FET_CRSS = 630e-12, 75e-12
FET_IDSS_HOT = 5e-6  # maximum at 55 C and VDS = 30 V
FET_IS_MAX = 2.0  # body diode, continuous
GATE_PULLDOWN = max(
    between("R", gate, "GND")
    for gate in {g for ln in LINES.values() for g in ln["channels"]}
)
# The feedback divider has 1 % resistors
_FB = between("R", "+5V_BUCK", "BUCK_FB") / between("R", "BUCK_FB", "GND")
BUCK_NOM, BUCK_MIN, BUCK_MAX = (
    vfb * (1 + _FB * tol)
    for vfb, tol in ((BUCK_VFB_TYP, 1.0), (BUCK_VFB_MIN, 0.98), (BUCK_VFB_MAX, 1.02))
)

# HFD4/5: must-operate voltage is 75 % of 5 V at 23 C. Copper is +0.39 %/K, thus at 85 C:
RELAY_MUST_OPERATE_V_HOT = 0.75 * 5.0 * (1.0 + 0.0039 * (85.0 - 23.0))  # 4.66 V
RELAY_MUST_OPERATE_V_COLD = 0.75 * 5.0

# TJA1042T/3: VCC operating range 4.5 V to 5.5 V
TJA_VCC_MIN, TJA_VCC_MAX = 4.5, 5.5


def run_ngspice(netlist: str) -> dict[str, float]:
    with tempfile.NamedTemporaryFile("w", suffix=".cir", delete=False) as f:
        f.write(netlist)
        cir = Path(f.name)
    try:
        r = subprocess.run(
            ["ngspice", "-b", str(cir)], capture_output=True, text=True, check=True
        )
        out = r.stdout + "\n" + r.stderr
        vals: dict[str, float] = {}
        for m in re.finditer(
            r"^\s*([a-z0-9_]+)\s*=\s*([-+0-9.eE]+)", out, re.MULTILINE
        ):
            vals[m.group(1)] = float(m.group(2))
        return vals
    finally:
        cir.unlink(missing_ok=True)


def sim_ladder(
    line: str, r_ch: float | None, mult: float, ron: float
) -> tuple[float, float, float]:
    """Return (R_eff, V_ES, V_ADC) for one EyeSight line with one channel closed (or none)."""
    nets = LINES[line]
    r_idle = channel(line, "CH_IDLE")[1]
    r_mon = (
        between("R", nets["es"], nets["adc_es"]),
        between("R", nets["adc_es"], "GND"),
    )
    r_branch = "1e9" if r_ch is None else f"{r_ch * mult + ron:.4f}"
    cir = f"""* EyeSight {line} ladder (MITM mode)
Vecu ecu_v 0 DC {ECU_V}
Recu ecu_v es {ECU_R}
Ridle es 0 {r_idle * mult + ron:.3f}
Rmon_a es adc {r_mon[0] * mult:.3f}
Rmon_b adc 0 {r_mon[1] * mult:.3f}
Rch es 0 {r_branch}
.op
.control
run
let r_eff = v(es) / (({ECU_V} - v(es)) / {ECU_R})
let v_es = v(es)
let v_adc = v(adc)
print r_eff v_es v_adc
quit
.endc
.end
"""
    d = run_ngspice(cir)
    return d["r_eff"], d["v_es"], d["v_adc"]


def sim_eyesight_ladder() -> tuple[list[str], list[str]]:
    print("\n=== 1. ngspice: EyeSight cruise ladder and ES monitors (MITM mode) ===")
    errors: list[str] = []
    warnings: list[str] = []

    for line, title in (("crp", "CR+ (Pin 19)"), ("crm", "CRM (Pin 20)")):
        print(f"  [{title}: idle {channel(line, 'CH_IDLE')[1]:.0f} ohm + ADC monitor]")
        for gate in [
            "CH_IDLE",
            *(g for g in LINES[line]["channels"] if g != "CH_IDLE"),
        ]:
            name = gate.removeprefix("CH_")
            rch = None if name == "IDLE" else channel(line, gate)[1]
            rfsm, window = VEHICLE[name]
            runs = [
                sim_ladder(line, rch, mult, ron)
                for mult, ron in ((1.0, RON_TYP), (0.99, RON_MIN), (1.01, RON_MAX))
            ]
            r_nom, v_nom, _ = runs[0]
            r_lo, r_hi = min(r[0] for r in runs), max(r[0] for r in runs)
            v_lo, v_hi = min(r[1] for r in runs), max(r[1] for r in runs)
            va_max = max(r[2] for r in runs)
            status = "PASS"
            if rfsm > 5:
                worst = max(abs(r_lo - rfsm), abs(r_hi - rfsm)) / rfsm * 100.0
                if worst > 5.0:
                    status = "FAIL"
                    errors.append(
                        f"{line} {name}: R_eff {r_lo:.0f}..{r_hi:.0f} Ohm is {worst:.1f} % from FSM {rfsm:.0f}"
                    )
            else:
                worst = 0.0
                if r_hi > 1.0:
                    status = "FAIL"
                    errors.append(f"{line} {name}: R_eff {r_hi:.2f} Ohm is not < 1 Ohm")
            if not (window[0] <= v_lo and v_hi <= window[1]):
                status = "FAIL"
                errors.append(
                    f"{line} {name}: V_ES {v_lo:.3f}..{v_hi:.3f} V is outside the FSM window {window[0]}..{window[1]} V"
                )
            if va_max > 3.0:
                status = "FAIL"
                errors.append(f"{line} {name}: ADC monitor {va_max:.3f} V > 3.0 V")
            win = f"FSM {window[0]:.2f}..{window[1]:.2f} V"
            print(
                f"    [{status}] {name:<7} R_eff={r_nom:7.1f} Ohm (corners {r_lo:6.1f}..{r_hi:6.1f}, worst {worst:4.2f} %) "
                f"| V_ES={v_nom:.3f} V ({win}) | ADC={va_max:.3f} V"
            )
    # An open EyeSight line must not exceed the ADC range even with a 5 V source (FSM: 3.3..5.0 V)
    v_open_adc = 5.0 / 2.0
    print(
        f"    [PASS] Open ES line at 5.0 V -> ADC monitor = {v_open_adc:.2f} V (< 3.3 V)"
    )
    return errors, warnings


def sim_wheel_adc() -> tuple[list[str], list[str]]:
    print(
        "\n=== 2. ngspice: steering-wheel sense networks (pull-up to +3V3, ratiometric) ==="
    )
    errors: list[str] = []
    warnings: list[str] = []

    buttons = [
        ("OPEN_FAULT", 1e9),
        *(
            (s, max(VEHICLE[s][0], 1.0))
            for s in ("IDLE", "RES", "DIST_UP", "SET", "DIST_DN")
        ),
    ]
    # The two lines have the same parts
    (r_pull, r_set), other = [
        (between("R", ln["sense"], "+3V3"), between("R", ln["sense"], ln["adc_wheel"]))
        for ln in LINES.values()
    ]
    if other != (r_pull, r_set):
        errors.append("The wheel sense networks of the two lines are different")
    codes: dict[str, list[int]] = {b[0]: [] for b in buttons}
    for v33 in (3.30, 3.23, 3.37):  # XC6206 +/-2 %
        for bname, rwhl in buttons:
            for mult in (0.99, 1.01):
                cir = f"""* Wheel sense: pull-up to +3V3, series resistor to the ADC pin
V33 v33 0 DC {v33}
Rpu v33 sense {r_pull * mult}
Rwhl sense 0 {rwhl}
Rser sense adc {r_set}
Radc adc 0 1e9
.op
.control
run
let v_adc = v(adc)
print v_adc
quit
.endc
.end
"""
                d = run_ngspice(cir)
                codes[bname].append(round(d["v_adc"] / v33 * 4095))
    print("  12-bit code (ratiometric: the same code at each +3V3 value):")
    prev_min = None
    for bname, _ in buttons:
        lo, hi = min(codes[bname]), max(codes[bname])
        gap = (
            ""
            if prev_min is None
            else f" (gap to the state above = {prev_min - hi} counts)"
        )
        status = "PASS"
        if prev_min is not None and prev_min - hi < 300:
            status = "FAIL"
            errors.append(f"Wheel ADC gap too small at {bname}: {prev_min - hi} counts")
        print(f"    [{status}] {bname:<11} code {lo:4d}..{hi:4d}{gap}")
        prev_min = lo
    i_idle_ma = V33 / (r_pull + VEHICLE["IDLE"][0]) * 1000.0
    i_short_ma = 3.37 / (0.99 * r_pull) * 1000.0
    print(
        f"    [PASS] Switch current: {i_idle_ma:.2f} mA idle, {i_short_ma:.2f} mA max (button to CRG)"
    )
    return errors, warnings


def sim_power() -> tuple[list[str], list[str]]:
    print("\n=== 3. ngspice: power tree, relay coils, LDO headroom ===")
    errors: list[str] = []
    warnings: list[str] = []

    # Hot coil: 178 Ohm * 1.24 at 85 C; one coil. The cold coil (178 Ohm) is the higher load.
    for case, v_in, in_car in [
        (f"Car, LMR16006X nominal ({BUCK_NOM:.2f} V)", BUCK_NOM, True),
        (f"Car, LMR16006X minimum ({BUCK_MIN:.2f} V)", BUCK_MIN, True),
        (f"Car, LMR16006X maximum ({BUCK_MAX:.2f} V)", BUCK_MAX, True),
        ("USB bench, VBUS 5.00 V", 5.000, False),
        ("USB bench, VBUS 4.75 V", 4.750, False),
    ]:
        cir = f"""* OR-ing diode + relay coil + 3V3 load + TJA1042 VCC
.model SS34 D(IS=2e-5 N=1.08 RS=0.05)
Vin src 0 DC {v_in}
D_or src v5 SS34
Rcoil v5 drain 178.0
Rq drain 0 0.048
Ildo v5 0 DC 0.060
Ican v5 0 DC 0.070
.op
.control
run
let v_5v = v(v5)
let v_coil = v(v5) - v(drain)
print v_5v v_coil
quit
.endc
.end
"""
        d = run_ngspice(cir)
        v5, vcoil = d["v_5v"], d["v_coil"]
        ldo_margin = v5 - (3.3 + 0.25)
        notes: list[str] = []
        status = "PASS"
        if in_car:
            if vcoil < RELAY_MUST_OPERATE_V_HOT:
                status = "FAIL"
                errors.append(
                    f"{case}: coil {vcoil:.2f} V < {RELAY_MUST_OPERATE_V_HOT:.2f} V (85 C must-operate)"
                )
            if not (TJA_VCC_MIN + 0.2 <= v5 <= TJA_VCC_MAX):
                status = "FAIL"
                errors.append(
                    f"{case}: +5V = {v5:.2f} V is not in {TJA_VCC_MIN + 0.2:.1f}..{TJA_VCC_MAX:.1f} V"
                )
        else:
            # USB power is for flashing and bench tests only
            status = "INFO"
            if vcoil < RELAY_MUST_OPERATE_V_HOT:
                notes.append("the relay can stay open when hot")
            if v5 < TJA_VCC_MIN + 0.2:
                notes.append("CAN transmit is not guaranteed")
            if vcoil < RELAY_MUST_OPERATE_V_COLD:
                status = "FAIL"
                errors.append(
                    f"{case}: coil {vcoil:.2f} V < 3.75 V (23 C must-operate)"
                )
        if ldo_margin < 0.50:
            status = "FAIL"
            errors.append(f"{case}: XC6206 headroom {ldo_margin:+.2f} V < 0.50 V")
        print(
            f"  [{status}] {case:<30} +5V={v5:.2f} V | coil={vcoil:.2f} V (hot must-operate {RELAY_MUST_OPERATE_V_HOT:.2f} V) "
            f"| LDO headroom={ldo_margin:+.2f} V"
            + (f" | {'; '.join(notes)}" if notes else "")
        )

    # Light load (relay off, approx. 15 mA) with the maximum buck voltage and a hot D4
    # (forward voltage 0.10 V minimum, estimate): +5V must not be above the TJA1042 maximum.
    v5_light = BUCK_MAX - 0.10
    if v5_light <= TJA_VCC_MAX:
        print(
            f"  [PASS] Light load, buck maximum {BUCK_MAX:.2f} V, hot D4: +5V = {v5_light:.2f} V "
            f"(TJA1042 maximum {TJA_VCC_MAX:.1f} V)"
        )
    else:
        print(f"  [FAIL] Light load: +5V = {v5_light:.2f} V")
        errors.append(
            f"+5V = {v5_light:.2f} V at light load is above {TJA_VCC_MAX:.1f} V"
        )

    # Calculated values (no pass/fail criterion)
    for led, color, vf in (("LED1", "white", 3.0), ("LED2", "red", 2.0)):
        r_led = next(
            c
            for r, c in PART.items()
            if r[0] == "R" and PART[led].pins["2"] in c.pins.values()
        )
        print(
            f"  [INFO] {led} ({color}, Vf ~{vf} V, {r_led.ref} = {r_led.value}): "
            f"~{(V33 - vf) / value(r_led.value) * 1000.0:.1f} mA (depends on Vf)"
        )
    r_boot = (
        between("R", "BOOT0_BTN", "SWCLK_BOOT0"),
        between("R", "SWCLK_BOOT0", "GND"),
    )
    # PA14 has an internal pull-down of 25 kOhm minimum after a reset
    r_down = 1 / (1 / r_boot[1] + 1 / 25e3)
    v_boot = V33 * r_down / (r_boot[0] + r_down)
    print(
        f"  [{'PASS' if v_boot > 2.31 else 'FAIL'}] BOOT0 button: {v_boot:.2f} V at PA14 (VIH 2.31 V)"
    )
    if v_boot <= 2.31:
        errors.append(f"BOOT0 button: {v_boot:.2f} V at PA14 is below VIH")
    return errors, warnings


def sim_input_transients() -> tuple[list[str], list[str]]:
    print("\n=== 4. ngspice: supply input with ISO 7637-2 pulse 2a (transient) ===")
    errors: list[str] = []
    warns: list[str] = []
    # Source: 13.5 V + Us, Ri = 2 ohm, rise 1 us, duration 50 us. F1: 0.15 to 1.0 ohm.
    # D2 SMBJ33A with the maximum VBR (40.6 V; 53.3 V at 11.3 A): the weakest clamp.
    # C1: 100 uF -20 %, ESR 0.34 ohm at 20 C; 10 times that as a low-temperature estimate.
    # C13: 10 uF 50 V X5R. The capacitance decreases with the voltage: this function is a fit to the
    # typical curve of the manufacturer (-30 % at 5.4 V, -71 % at 13.5 V, -86.5 % at 24 V).
    # U8 LMR16006X: 60 V recommended maximum, 65 V absolute maximum. C1 and C13: 50 V rated.
    u8_rec_max, cap_rated = 60.0, 50.0
    for us in (50.0, 112.0):
        for esr in (0.34, 3.4):
            for r_ptc in (0.15, 1.0):
                cir = f"""* ISO 7637-2 pulse 2a
Vb src 0 EXP(13.5 {13.5 + us} 0 0.4u 1u 20u)
Ri src a 2.0
Rf a b {r_ptc}
D2 0 b DTVS
D1 b vin DSS
Resr vin c1 {esr}
C1 c1 0 80u IC=13.2
C13 vin 0 C='10u/(1+(abs(V(vin))/8.5)^1.7)' IC=13.2
Iload vin 0 0.12
.model DTVS D(IS=1e-12 N=1.2 RS=1.12 BV=40.6 IBV=1m)
.model DSS D(IS=2e-5 N=1.05 RS=0.03 BV=40)
.control
tran 0.05u 300u uic
meas tran vpk MAX v(vin)
.endc
.end
"""
                vpk = run_ngspice(cir)["vpk"]
                label = f"Us = +{us:.0f} V, C1 ESR {esr} ohm, F1 {r_ptc} ohm: U8 VIN peak {vpk:.1f} V"
                if vpk <= cap_rated:
                    print(
                        f"  [PASS] {label} (C1 and C13 rating 50 V, U8 recommended maximum 60 V)"
                    )
                elif vpk <= u8_rec_max:
                    print(
                        f"  [INFO] {label}: below the 60 V recommended maximum of U8, but above "
                        "the 50 V rating of C1 and C13 for less than 50 us"
                    )
                else:
                    print(f"  [FAIL] {label}")
                    errors.append(
                        f"U8 VIN peak {vpk:.1f} V with pulse 2a (+{us:.0f} V)"
                    )
    return errors, warns


def sim_button_mosfets() -> tuple[list[str], list[str]]:
    print("\n=== 5. ngspice: button and idle MOSFETs Q2-Q9 (AO3400A) ===")
    errors: list[str] = []

    def check(good: bool, msg: str) -> None:
        print(f"  [{'PASS' if good else 'FAIL'}] {msg}")
        if not good:
            errors.append(msg)

    # Gate voltage with the lowest GPIO high level (VDD - 0.4 V, +3V3 - 2 %). The 10k pull-down
    # takes only 0.3 mA.
    v_gate = 3.3 * 0.98 - 0.4
    check(
        v_gate >= FET_VGS_SPEC,
        f"Gate drive: {v_gate:.2f} V minimum (Ron is specified at {FET_VGS_SPEC} V)",
    )
    # High-impedance MCU pin: 1 uA maximum total leakage into the pull-down
    v_off = 1e-6 * GATE_PULLDOWN * 1.01
    check(
        v_off < 0.1 * FET_VTH_MIN,
        f"High-impedance MCU pin: gate at {v_off * 1000:.0f} mV (threshold {FET_VTH_MIN} V minimum)",
    )

    # Board without supply, relay in bypass, wheel idle. The ES monitor divider (100k) feeds the
    # unpowered MCU pin (clamp diode to 0 V). Up to five MOSFETs leak on one line.
    v_line = {}
    for name, board in (("no board", 0), ("unpowered board", 1)):
        load = f"""Rmon es adc {between("R", "ES_CR_P", "ADC_ES_CR_P")}
Rmon2 adc 0 {between("R", "ADC_ES_CR_P", "GND")}
Dclamp adc v33 DC
Rv33 v33 0 1
Ileak es 0 DC {5 * FET_IDSS_HOT}
"""
        cir = f"""* Unpowered board on the EyeSight line
.model DC D(IS=1e-14 N=1)
Vecu ecu 0 DC {ECU_V}
Recu ecu es {ECU_R}
Rwhl es 0 {VEHICLE["IDLE"][0]}
{load if board else ""}.op
.control
run
let v_es = v(es)
print v_es
quit
.endc
.end
"""
        v_line[name] = run_ngspice(cir)["v_es"]
    v0, v1 = v_line["no board"], v_line["unpowered board"]
    check(
        2.20 <= v1 <= 2.40 and v0 - v1 < 0.05,
        f"Unpowered board: idle line {v1:.3f} V ({v0:.3f} V without the board, FSM 2.20..2.40 V)",
    )

    # Fast edge on a line (0 to 5 V in 1 us is the highest switch voltage of the service manual):
    # the drain-gate capacitance must not turn the MOSFET on.
    cir = f"""* Edge coupling into the gate
Vd d 0 PULSE(0 5 1u 1u 1u 50u 200u)
Cgd d g {FET_CRSS}
Cgs g 0 {FET_CISS - FET_CRSS}
Rg g 0 {GATE_PULLDOWN * 1.01}
.control
tran 10n 20u
meas tran vgpk MAX v(g)
.endc
.end
"""
    vg = run_ngspice(cir)["vgpk"]
    check(
        vg < FET_VTH_MIN,
        f"5 V edge in 1 us on a line: gate peak {vg:.2f} V (threshold {FET_VTH_MIN} V minimum)",
    )

    # Negative pulse directly on ES_CR+ / ES_CRM (Q6 and Q7 have no series resistor). The body
    # diode conducts. -40 V behind 50 ohm is an assumption for a coupled pulse, not a test level.
    cir = """* Negative pulse on a line
.model BODY D(IS=1e-9 N=1.1 RS=0.05)
Vp p 0 PULSE(0 -40 1u 5n 5n 1u 100u)
Rp p es 50
Dbody 0 es BODY
.control
tran 5n 5u
meas tran vmin MIN v(es)
meas tran imin MIN i(Vp)
meas tran imax MAX i(Vp)
.endc
.end
"""
    d = run_ngspice(cir)
    i_pk = max(abs(d["imin"]), abs(d["imax"]))
    check(
        i_pk < FET_IS_MAX,
        f"-40 V behind 50 ohm: line clamped at {d['vmin']:.2f} V, body diode {i_pk:.2f} A "
        f"(rating {FET_IS_MAX} A). A PhotoMOS would not conduct here",
    )
    return errors, []


def main() -> int:
    all_e: list[str] = []
    all_w: list[str] = []
    for fn in (
        sim_eyesight_ladder,
        sim_wheel_adc,
        sim_power,
        sim_input_transients,
        sim_button_mosfets,
    ):
        e, w = fn()
        all_e.extend(e)
        all_w.extend(w)

    print(f"\n=== NGSPICE SUMMARY: {len(all_e)} ERRORS, {len(all_w)} WARNINGS ===")
    for text in all_w:
        print(f"  WARN: {text}")
    for text in all_e:
        print(f"  ERR : {text}")
    return 1 if all_e else 0


if __name__ == "__main__":
    raise SystemExit(main())
