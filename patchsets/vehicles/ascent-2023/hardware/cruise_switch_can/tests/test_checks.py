"""Tests of the checks: each test puts one error into a copy of the board, and the check must find it.

  nix develop .#pcb -c python3 -m pytest -n auto patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/tests

Do not use the command "pytest": it puts a python3 without packages in PATH. The flake check cruise-switch-can-checks-test runs them. A check that finds nothing is worse than no
check: add a test here for each new check.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import easyeda_faults
from board_copy import BOARD, NAME, Board

PROJECT = f"manufacturing/{NAME}.epro2"
DRC = (
    "kicad-cli pcb drc --schematic-parity --refill-zones --severity-error --exit-code-violations "
    f"-o drc.txt {NAME}.kicad_pcb; code=$?; cat drc.txt; exit $code"
)
# The same commands as in build.sh
CHECKS = {
    "design": "python3 verify_design.py",
    "datasheets": "python3 verify_datasheets.py",
    "jlc": "python3 verify_jlc.py",
    "copper": "python3 verify_copper.py",
    "spice": "python3 verify_spice.py",
    "gerber": "python3 verify_gerber.py",
    "atopile": 'python3 atopile/compare.py "$ATOPILE_NETLIST"',
    "drc": DRC,
    "warnings": "python3 kicad_libs.py check",
    "current": f'python3 kicad_libs.py compare "{BOARD}"',
    "easyeda": f"easyeda-python easyeda/check.py {PROJECT}",
}


@dataclass
class Fault:
    name: str
    check: str
    change: Callable[[Board], None]
    error: str  # text in the error line


def no_via(b: Board, x: float, y: float) -> None:
    def change(data: dict) -> None:
        for key in ("critical_vias", "vias"):
            data[key] = [v for v in data[key] if v[:2] != [x, y]]

    b.layout(change)


def swap(b: Board, name: str, one: str, two: str) -> None:
    b.text(name, one, "<one>")
    b.text(name, two, one)
    b.text(name, "<one>", two)


def no_plated_holes_of_size_1(text: str) -> str:
    """Remove the via holes (tool T1) from the drill file."""
    head, _, rest = text.partition("\nT1\n")
    return f"{head}\nT2\n{rest.partition(chr(10) + 'T2' + chr(10))[2]}"


def area(
    polarity: str, x1: float, y1: float, x2: float, y2: float
) -> Callable[[str], str]:
    """Add a rectangle (mm, y down) at the end of a Gerber file. polarity: D draws, C erases."""
    points = [(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]
    lines = [
        f"X{x * 1e6:.0f}Y{-y * 1e6:.0f}D0{1 if i else 2}*"
        for i, (x, y) in enumerate(points)
    ]
    shape = "\n".join([f"%LP{polarity}*%", "G36*", "G01*", *lines, "G37*", "M02*"])
    return lambda text: text.replace("M02*", shape)


def pcb_text(b: Board, one: str, two: str) -> None:
    swap(b, f"{NAME}.kicad_pcb", f'(gr_text "{one}"', f'(gr_text "{two}"')


def exchanged_can_pins(b: Board) -> None:
    b.part("U10", '"62": "CAN_RX"', '"62": "CAN_TX"')
    b.part("U10", '"63": "CAN_TX"', '"63": "CAN_RX"')


def reversed_coil(b: Board) -> None:
    b.part("K1", '"A1": "+5V"', '"A1": "RELAY_COIL_N"')
    b.part("K1", '"A2": "RELAY_COIL_N"', '"A2": "+5V"')


def reversed_diode(b: Board) -> None:
    """The error of the files before 2026-12-31: nobody knew that EasyEDA pad 1 of D3 is the anode."""
    b.part("D3", "jlc_rot_offset=180", "jlc_rot_offset=0")
    b.text("verify_jlc.py", '    "C511868": _ANODE_FIRST,\n', "")


def moved(ref: str, dx: float) -> Callable[[dict], None]:
    def change(data: dict) -> None:
        data["placement"][ref][0] += dx

    return change


FAULTS = [
    # --- verify_design.py
    Fault("mcu_pins_exchanged", "design", exchanged_can_pins, "U10 net CAN_RX: on pin 63, expected pin 62"),
    Fault("mcu_supply_pin", "design", lambda b: b.part("U10", '"8": "+3V3"', '"8": "GND"'), "U10 pin 8 "),
    Fault("mcu_supply_pin_open", "design", lambda b: b.part("U10", '"6": "+3V3",', ""), "missing mandatory power pin 6"),
    Fault("mcu_bootloader_pin", "design", lambda b: b.part("U10", '"29": "CH_RES"', '"34": "CH_RES"'),
          "the ROM bootloader drives this pin"),
    Fault("buck_divider", "design", lambda b: b.part("R37", '"2k"', '"1.8k"'), "U8 feedback divider gives"),
    Fault("input_tvs", "design", lambda b: b.part("D2", '"SMBJ33A"', '"SMBJ24A"'), "D2 is SMBJ24A"),
    Fault("input_capacitor_voltage", "design", lambda b: b.part("C1", "uF/50V", "uF/35V"), "must be rated 50 V or more"),
    Fault("inductor_small", "design", lambda b: b.part("L1", '"47uH"', '"10uH"'), "is below the data sheet value"),
    Fault("decoupling_far", "design", lambda b: b.layout(moved("C7", 3)), "C7.1 is"),
    Fault("buck_ground_via", "design", lambda b: no_via(b, 10.9, 9.1), "C13 ground pad: 1 vias"),
    Fault("wire_names", "design", lambda b: pcb_text(b, "W+", "WM"), "Wire names on the bottom side"),
    Fault("harness_wires_exchanged", "design", lambda b: b.text("harness/comma_v3.yml", "- J2: [4, 5, 6]", "- J2: [5, 4, 6]"), "comma_v3.yml: wrong wires of J2"),
    Fault("harness_pin_name", "design", lambda b: b.text("harness/common.yml", "[12V, GND, CANH, CANL]", "[12V, GND, CANL, CANH]"), "system.yml: wrong pin names of J1"),
    Fault("document_revision", "design", lambda b: b.text("README.md", "(Rev 2.4)", "(Rev 2.3)"), "README.md does not have the text"),
    Fault("ldo_type", "design", lambda b: b.part("U9", '"XC6206P332MR-G"', '"XC6206P302MR-G"'), "the dropout analysis is for"),
    # --- verify_datasheets.py
    Fault("diode_reversed_in_cpl", "datasheets", reversed_diode, "D3 (C511868): EasyEDA pad 1 is"),
    Fault("diode_reversed_on_board", "datasheets",
          lambda b: b.part("D3", '{"1": "BUCK_SW", "2": "GND"}', '{"1": "GND", "2": "BUCK_SW"}'), "D3 pin"),
    Fault("relay_coil_reversed", "datasheets", reversed_coil, "K1 pin"),
    Fault("mosfet_reversed", "datasheets",
          lambda b: b.part("Q3", '"2": "CRG", "3": "SW_RES"', '"2": "SW_RES", "3": "CRG"'), "Q3 pin"),
    Fault("resistor_value", "datasheets", lambda b: b.part("R13", '"3.9k"', '"39k"'), "R13: value '39k'"),
    Fault("resistor_order_code", "datasheets", lambda b: b.part("R13", "C51721", "C25079"), "R13: value '3.9k'"),
    # --- verify_jlc.py
    Fault("diode_rotation", "jlc", lambda b: b.part("D3", "jlc_rot_offset=180", "jlc_rot_offset=0"), "D3 (C511868): EasyEDA pad"),
    Fault("relay_rotation", "jlc", lambda b: b.part("K1", "jlc_rot_offset=270", "jlc_rot_offset=90"), "K1 (C64399): EasyEDA pad"),
    Fault("connector_position", "jlc", lambda b: b.part("J2", "jlc_origin=(3.0, 1.5)", "jlc_origin=(0.0, 0.0)"), "J2 (C234188)"),
    Fault("part_size", "jlc", lambda b: b.part("R13", "R_0402_1005Metric", "R_0603_1608Metric"), "R13 (C51721)"),
    Fault("unknown_part", "jlc", lambda b: b.part("R13", "C51721", "C51722"), "C51722 is not in jlc_parts.json"),
    Fault("old_bom", "jlc", lambda b: b.row("bom_jlcpcb.csv", "R13", "JLCPCB Part #", "C25079"), "bom_jlcpcb.csv is not current"),
    Fault("old_cpl", "jlc", lambda b: b.row("cpl_jlcpcb.csv", "D3", "Rotation", "180"), "cpl_jlcpcb.csv is not current"),
    # --- verify_copper.py
    Fault("supply_track_thin", "copper", lambda b: b.width("+5V", 0.16), "+5V: 0.16 mm gets"),
    Fault("supply_track_resistance", "copper", lambda b: b.width("+12V_IGN", 0.15), "+12V_IGN from J1.1"),
    Fault("supply_via_lost", "copper", lambda b: no_via(b, 13.8133, 2.8833), "+5V from D4.1: inf"),
    Fault("signal_track_thin", "copper", lambda b: b.width("ES_CR_P", 0.1), "other nets"),
    Fault("button_path", "copper", lambda b: b.width("CRG", 0.05), "DIST-: EyeSight sees"),
    Fault("ground_plane_cut", "copper", lambda b: b.gerber("In1_Cu.g1", area("C", 20, 0, 21, 40)), "GND plane (In1.Cu)"),
    Fault("supply_plane_narrow", "copper", lambda b: b.gerber("In2_Cu.g2", area("C", 20, 0, 21, 38.8)), "+3V3 plane (In2.Cu)"),
    # --- verify_spice.py
    Fault("button_resistor", "spice", lambda b: b.part("R7", '"2.2k"', '"3.3k"'), "RES"),
    Fault("wheel_pull_up", "spice", lambda b: b.part("R11", '"1k"', '"10k"'), "FAIL"),
    Fault("idle_resistor", "spice", lambda b: b.part("R13", '"3.9k"', '"2.2k"'), "IDLE"),
    # --- verify_gerber.py
    Fault("gerber_missing", "gerber", lambda b: b.zip(skip="B_Mask"), "has exactly the"),
    Fault("gerber_old_in_zip", "gerber",
          lambda b: b.text(f"manufacturing/gerbers/{NAME}-F_Cu.gtl", "M02*", "G04 new*\nM02*"), "The files in the zip are the same"),
    Fault("gerber_copper_cut", "gerber", lambda b: b.gerber("F_Cu.gtl", area("C", 15.9, 10.2, 16.1, 11.2)), "no open connection: ['BUCK_SW']"),
    Fault("gerber_short_circuit", "gerber", lambda b: b.gerber("F_Cu.gtl", area("D", 20, 20, 30, 20.3)), "no short circuit"),
    Fault("gerber_mask_closed", "gerber", lambda b: b.gerber("F_Mask.gts", area("C", 12, 9, 15, 12)), "Solder mask: all pads are open except"),
    Fault("gerber_mask_open", "gerber", lambda b: b.gerber("F_Mask.gts", area("D", 20, 20, 30, 20.3)), "F.Mask: no opening outside the pads"),
    Fault("gerber_paste_missing", "gerber", lambda b: b.gerber("F_Paste.gtp", area("C", 12, 9, 15, 12)), "Paste: on all SMD pads and only there: wrong"),
    Fault("gerber_mask_half_closed", "gerber", lambda b: b.gerber("F_Mask.gts", area("C", 14.9, 9, 16, 12)), "all pads are open except ['D3.1 (F)']"),
    Fault("gerber_paste_half_missing", "gerber", lambda b: b.gerber("F_Paste.gtp", area("C", 14.9, 9, 16, 12)), "only there: wrong ['D3.1']"),
    Fault("gerber_outline", "gerber", lambda b: b.gerber("Edge_Cuts.gm1", lambda t: t.replace("X45000000", "X44000000")), "The outline is one closed rectangle"),
    Fault("gerber_vias_missing", "gerber", lambda b: b.gerber("PTH.drl", no_plated_holes_of_size_1), "no open connection: "),
    Fault("cpl_diode_reversed", "gerber", lambda b: b.row("cpl_jlcpcb.csv", "D3", "Rotation", "180"), "D3 pad"),
    Fault("cpl_part_moved", "gerber", lambda b: b.row("cpl_jlcpcb.csv", "U8", "Mid X", "16.6000mm"), "U8 pad"),
    # --- atopile/compare.py
    Fault("schematic_value", "atopile", lambda b: b.text(f"{NAME}.kicad_sch", '(property "Value" "47uH"', '(property "Value" "4.7uH"'), "L1 value"),
    Fault("schematic_net", "atopile", lambda b: b.text(f"{NAME}.kicad_sch", '(global_label "CAN_RX"', '(global_label "CAN_TX"', 2), "net CAN_TX"),
    Fault("bom_order_code", "atopile", lambda b: b.row("bom_jlcpcb.csv", "L1", "JLCPCB Part #", "C1"), "L1 lcsc"),
    # --- KiCad DRC with cruise_switch_can.kicad_dru
    Fault("drc_supply_width", "drc", lambda b: b.track("+12V_IGN", r"\(width [\d.]+\)", "(width 0.3)"), "power_width"),
    Fault("drc_track_lost", "drc", lambda b: b.track("CAN_TX", r"(?s).+", ""), "[unconnected_items]"),
    Fault("drc_schematic_differs", "drc", lambda b: b.text(f"{NAME}.kicad_sch", '(global_label "CAN_RX"', '(global_label "CAN_RY"', 2), "net_conflict"),
    Fault("drc_usb_position", "drc", lambda b: b.text(f"{NAME}.kicad_pcb", "(translate 3.45 27.97)", "(translate 3.05 27.97)"), "usb_front"),
    # --- kicad_libs.py
    Fault("new_drc_warning", "warnings",
          lambda b: b.text("manufacturing/drc_all.txt", "** Found 0 unconnected", "[starved_thermal]: Thermal relief\n    @(1 mm, 1 mm): Pad 1 of R1\n** Found 0 unconnected"), "starved_thermal"),
    Fault("rule_for_unknown_net", "warnings", lambda b: b.text(f"{NAME}.kicad_dru", "A.NetName == '+12V_PROT'", "A.NetName == '+12V_PRT'"), "unknown names"),
    Fault("old_file", "current", lambda b: b.row("cpl_jlcpcb.csv", "D3", "Rotation", "180"), "cpl_jlcpcb.csv is different"),
]  # fmt: skip


@pytest.fixture(scope="session")
def environment(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """The KiCad libraries, as in step 0 of build.sh."""
    config = tmp_path_factory.mktemp("kicad")
    subprocess.run(
        [sys.executable, BOARD / "kicad_libs.py", "setup", config], check=True
    )
    return os.environ | {
        "KICAD_CONFIG_HOME": str(config),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


@pytest.fixture(scope="session")
def netlist(
    environment: dict[str, str], tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """The netlist of the atopile project, as in step 4 of build.sh."""
    out = tmp_path_factory.mktemp("atopile") / "netlist.json"
    footprints = subprocess.run(
        [sys.executable, "-c", "import generate_board; print(generate_board.FP_ROOT)"],
        cwd=BOARD, env=environment, check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip
    build = [
        "atopile-python",
        str(BOARD / "atopile/build.py"),
        "--footprints",
        footprints,
    ]
    subprocess.run([*build, "--out", str(out)], env=environment, check=True)
    return out


@pytest.fixture
def run(
    request: pytest.FixtureRequest, environment: dict[str, str]
) -> Callable[[Board, str], tuple[int, str]]:
    def run_check(board: Board, check: str) -> tuple[int, str]:
        env = environment
        if check == "atopile":
            env = env | {"ATOPILE_NETLIST": str(request.getfixturevalue("netlist"))}
        done = subprocess.run(
            ["bash", "-c", CHECKS[check]], cwd=board.path, env=env, check=False,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )  # fmt: skip
        return done.returncode, done.stdout

    return run_check


def grouped(name: str, check: str, *values: object) -> object:
    """All tests with the atopile netlist run in one process, so that it is built one time."""
    marks = [pytest.mark.xdist_group("atopile")] if check == "atopile" else []
    return pytest.param(*values, id=f"{check}-{name}", marks=marks)


@pytest.mark.parametrize("check", [grouped("good", c, c) for c in CHECKS])
def test_good_board(check: str, tmp_path: Path, run: Callable) -> None:
    code, out = run(Board(tmp_path), check)
    assert code == 0, out


@pytest.mark.parametrize("fault", [grouped(f.name, f.check, f) for f in FAULTS])
def test_fault(fault: Fault, tmp_path: Path, run: Callable) -> None:
    board = Board(tmp_path)
    fault.change(board)
    code, out = run(board, fault.check)
    expect_error(code, out, fault.error, fault.check)


@pytest.mark.parametrize("change", easyeda_faults.FAULTS, ids=lambda f: f.__name__)
def test_easyeda_fault(change: Callable, tmp_path: Path, run: Callable) -> None:
    board = Board(tmp_path)
    project = easyeda_faults.Project(board.path / PROJECT)
    change(project)
    project.save(board.path / PROJECT)
    code, out = run(board, "easyeda")
    expect_error(code, out, easyeda_faults.FAULTS[change], "easyeda")


def expect_error(code: int, out: str, text: str, check: str) -> None:
    assert "Traceback" not in out, out
    assert code != 0, f"the check did not find the error\n{out}"
    errors = (
        out
        if check == "drc"
        else "\n".join(ln for ln in out.splitlines() if "FAIL" in ln)
    )
    assert text in errors, out
