# ruff: noqa: F821, UP031
# (F821: the Renode monitor defines "monitor" and the COSIM_ variables. UP031: IronPython 2.7.)
# Co-simulation of the firmware (in Renode) with the analog switch network (ngspice table).
#
# This file runs in the Python of the Renode monitor (IronPython 2.7). sim/run.sh sets
# COSIM_TABLE, COSIM_OUT_DIR and COSIM_MODE and loads the platform before it includes this file.
#
# Each simulated millisecond:
#   1. The host model sends CAN frames (heartbeat each 50 ms, press commands).
#   2. Renode runs the firmware for 1 ms.
#   3. The plant model reads the MCU output pins, applies the relay and MOSFET delays, looks
#      up the node voltages that ngspice calculated for this switch state, applies the RC
#      filters of the ADC inputs and sets the ADC input voltages.
#
# The pass criteria are the voltage windows of the Subaru service manual and the timing rules
# of the README. They are not taken from the firmware source. The windows and the filter times are in
# the table (from hardware/cruise_switch_can/circuit.py and the board netlist).
import json
import math

import System
from Antmicro.Renode.Core.CAN import CANMessageFrame

with open(COSIM_TABLE) as table_file:
    TABLE = json.load(table_file)
MACHINE = monitor.Machine
CAN = MACHINE["sysbus.fdcan1"]

# Service manual: EyeSight pin voltage windows (V)
WIN = TABLE["windows"]
BUTTON = {"RES": 1, "SET": 2, "DIST_UP": 3, "DIST_DN": 4, "MAIN": 5, "LKAS": 6}
BUTTON_LINE = {
    "RES": "crp",
    "SET": "crp",
    "DIST_UP": "crp",
    "DIST_DN": "crp",
    "MAIN": "crm",
    "LKAS": "crm",
}
# Wheel resistance index (see analog_model.py: open, idle, 1470, 680, 250, short)
WHEEL_IDLE = 1
WHEEL_FOR = {"RES": 2, "DIST_UP": 3, "LKAS": 3, "SET": 4, "DIST_DN": 5, "MAIN": 5}

# Component delays (data sheets): AO3400A less than 1 us; HFD4 operate and release 3 ms maximum. The
# relay contacts are all open between "break" and "make".
RELAY_BREAK_MS = 1
RELAY_MAKE_MS = TABLE["relay_ms"]
# Time constants of the ADC input filters
TAU_ES_MS = TABLE["tau_ms"]["es"]
TAU_WHEEL_MS = TABLE["tau_ms"]["wheel"]


def pin_is_high(net):
    name = TABLE["pins"][net]  # for example "PB2"
    port = MACHINE["sysbus.gpioPort" + name[1]]
    return bool(port.Connections[int(name[2:])].IsSet)


def fdcan_init():
    """CCCR.INIT: the CAN controller is stopped."""
    return bool(MACHINE.SystemBus.ReadDoubleWord(0x40006418) & 1)


def firmware_ms():
    """The 1 ms counter of the firmware (hal.c)."""
    return MACHINE.SystemBus.ReadDoubleWord(
        MACHINE.SystemBus.GetSymbolAddress("g_millis")
    )


def set_adc_volts(net, volts):
    channel = int(TABLE["pins"][net][2:])  # ADC_INx is on PAx
    monitor.Parse(
        "sysbus.adc.adc-channel%d Volts %.5f" % (channel, max(0.0, min(3.3, volts)))
    )


def crc8(can_id, data):
    crc = 0xFF
    for byte in [can_id & 0xFF, can_id >> 8] + list(data):
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1D) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


class Plant:
    def __init__(self):
        self.wheel = {"crp": WHEEL_IDLE, "crm": WHEEL_IDLE}
        self.relay = 0
        self.relay_timer = 0
        self.closed = {}
        self.stuck = set()  # net, or "line:net" for one of the two idle MOSFETs
        self.broken = set()
        self.v_es = {"crp": 0.0, "crm": 0.0}
        self.v_adc = {}
        self.last_set = {}

    def step(self):
        target = 2 if pin_is_high(TABLE["relay_net"]) else 0
        if self.relay != target:
            self.relay_timer += 1
            if self.relay_timer >= RELAY_MAKE_MS:
                self.relay = target
                self.relay_timer = 0
            elif self.relay_timer >= RELAY_BREAK_MS:
                self.relay = 1
        else:
            self.relay_timer = 0
        for net in ALL_CHANNELS + ["CH_IDLE"]:
            self.closed[net] = pin_is_high(net)
        for line in ("crp", "crm"):
            mask = 0
            for i, net in enumerate(TABLE["channels"][line]):
                name = line + ":" + net
                broken = net in self.broken or name in self.broken
                stuck = net in self.stuck or name in self.stuck
                if (self.closed.get(net, False) and not broken) or stuck:
                    mask |= 1 << i
            v_es, v_adc_es, v_adc_wheel = TABLE["lines"][line][
                "%d|%d|%d" % (self.relay, mask, self.wheel[line])
            ]
            self.v_es[line] = v_es
            es_net, wheel_net = TABLE["adc_nets"][line]
            for net, target_v, tau in (
                (es_net, v_adc_es, TAU_ES_MS),
                (wheel_net, v_adc_wheel, TAU_WHEEL_MS),
            ):
                old = self.v_adc.get(net, target_v)
                new = old + (target_v - old) * (1.0 - math.exp(-1.0 / tau))
                self.v_adc[net] = new
                # Send again each 10 ms: a reset of the machine clears the ADC input values
                if abs(new - self.last_set.get(net, -1.0)) > 0.0005 or T[0] % 10 == 0:
                    set_adc_volts(net, new)
                    self.last_set[net] = new


class Host:
    def __init__(self):
        self.on = False
        self.flags = 0
        self.counter = 0
        self.seq = 0
        self.next_tx = 0
        self.last_tx = 0
        self.status = []  # (time ms, data bytes)

    def send(self, button, time_ms):
        self.counter = (self.counter + 1) & 0xF
        data = [
            self.flags,
            button,
            self.seq & 0xFF,
            time_ms & 0xFF,
            time_ms >> 8,
            0xA5,
            self.counter,
        ]
        data.append(crc8(0x6E0, data))
        CAN.OnFrameReceived(CANMessageFrame(0x6E0, System.Array[System.Byte](data)))
        self.next_tx = T[0] + 50
        self.last_tx = T[0]

    def tick(self):
        if self.on and T[0] >= self.next_tx:
            self.send(0, 0)

    def press(self, name, time_ms):
        self.seq += 1
        self.send(BUTTON[name], time_ms)

    def last(self):
        return decode_status(self.status[-1][1]) if self.status else None


def decode_status(d):
    return {
        "crc_ok": crc8(0x6E1, d[:7]) == d[7],
        "relay": bool(d[0] & 1),
        "idle": bool(d[0] & 2),
        "link": bool(d[0] & 4),
        "driver": bool(d[0] & 8),
        "fault": bool(d[0] & 0x10),
        "watchdog_reset": bool(d[0] & 0x20),
        "crystal": bool(d[0] & 0x40),
        "drive_crp": d[1] & 0xF,
        "drive_crm": d[1] >> 4,
        "v_es_crp": d[2] * 16 * 2 * 3.3 / 4095.0,
        "v_es_crm": d[3] * 16 * 2 * 3.3 / 4095.0,
        "wheel_crp": d[4] & 0xF,
        "wheel_crm": d[4] >> 4,
        "result": d[5] & 0xF,
        "fault_crp": (d[5] >> 4) & 3,
        "fault_crm": (d[5] >> 6) & 3,
        "counter": d[6] >> 4,
    }


T = [0]  # simulated time in ms
# (t, v_es_crp, v_es_crm, relay contacts, idle pin, channel pin mask, wheel_crp, wheel_crm,
#  relay and idle pin mask)
TRACE = []
MARKS = []  # (t, text)
RESULTS = []
plant = Plant()
host = Host()
FRAMES_SENT = [0]


def on_frame_sent(frame):
    FRAMES_SENT[0] += 1
    if frame.Id == 0x6E1:
        host.status.append((T[0], [int(b) for b in frame.Data]))


CAN.FrameSent += on_frame_sent

# Button channels, without the idle resistors
ALL_CHANNELS = [
    net
    for line in ("crp", "crm")
    for net in TABLE["channels"][line]
    if net != "CH_IDLE"
]


def channel_pin_mask():
    mask = 0
    for i, net in enumerate(ALL_CHANNELS):
        if pin_is_high(net):
            mask |= 1 << i
    return mask


def run(ms):
    for _ in range(ms):
        host.tick()
        monitor.Parse('emulation RunFor "0.001"')
        T[0] += 1
        plant.step()
        TRACE.append(
            (
                T[0],
                plant.v_es["crp"],
                plant.v_es["crm"],
                plant.relay,
                1 if pin_is_high("CH_IDLE") else 0,
                channel_pin_mask(),
                plant.wheel["crp"],
                plant.wheel["crm"],
                (1 if pin_is_high("RELAY_EN") else 0)
                | (2 if pin_is_high("CH_IDLE") else 0),
            )
        )


def mark(text):
    MARKS.append((T[0], text))
    print("[%6d ms] %s" % (T[0], text))


def check(name, measured, lo, hi, unit, fmt="%.3f"):
    ok = measured is not None and lo <= measured <= hi
    shown = "none" if measured is None else fmt % measured
    RESULTS.append(
        {
            "name": name,
            "measured": shown,
            "expected": (fmt + " to " + fmt) % (lo, hi),
            "unit": unit,
            "pass": bool(ok),
        }
    )
    print(
        "    [%s] %-58s %s %s (expected %s to %s)"
        % ("PASS" if ok else "FAIL", name, shown, unit, fmt % lo, fmt % hi)
    )
    return ok


def check_true(name, value, detail=""):
    RESULTS.append(
        {
            "name": name,
            "measured": "yes" if value else "no",
            "expected": "yes",
            "unit": detail,
            "pass": bool(value),
        }
    )
    print("    [%s] %-58s %s" % ("PASS" if value else "FAIL", name, detail))
    return value


def column(line):
    return 1 if line == "crp" else 2


def v_range(line, t0, t1):
    values = [row[column(line)] for row in TRACE if t0 < row[0] <= t1]
    return min(values), max(values)


def pulse(line, window, t0, search_ms):
    """First interval after t0 in which the EyeSight voltage is in the window.
    Returns (delay from t0, length, median voltage) or None."""
    lo, hi = window
    col = column(line)
    start = None
    values = []
    for row in TRACE:
        if row[0] <= t0 or row[0] > t0 + search_ms:
            continue
        inside = lo <= row[col] <= hi
        if start is None and inside:
            start = row[0]
        if start is not None:
            if not inside:
                return (start - t0, row[0] - start, sorted(values)[len(values) // 2])
            values.append(row[col])
    if start is not None:
        return (start - t0, T[0] - start, sorted(values)[len(values) // 2])
    return None


def first_time(predicate, t0):
    for row in TRACE:
        if row[0] > t0 and predicate(row):
            return row[0] - t0
    return None


def outputs_off(row):
    """All MOSFET pins and the relay pin are low."""
    return row[5] == 0 and row[8] == 0


def check_press(label, name, t0, time_ms, tolerance_ms=4):
    line = BUTTON_LINE[name]
    other = "crm" if line == "crp" else "crp"
    p = pulse(line, WIN[name], t0, time_ms + 200)
    if p is None:
        check_true("%s: EyeSight voltage enters the %s window" % (label, name), False)
        return
    check("%s: EyeSight pin voltage" % label, p[2], WIN[name][0], WIN[name][1], "V")
    check(
        "%s: press length at the EyeSight pin" % label,
        p[1],
        time_ms - tolerance_ms,
        time_ms + tolerance_ms,
        "ms",
        "%d",
    )
    lo, hi = v_range(other, t0, t0 + time_ms + 100)
    check_true(
        "%s: the other line stays idle" % label,
        WIN["IDLE"][0] <= lo and hi <= WIN["IDLE"][1],
        "%.3f to %.3f V" % (lo, hi),
    )


def scenario_listen_only():
    mark("Listen-only firmware (CAN_TX_ENABLE=0): no CAN transmission")
    run(300)
    host.on = True
    run(300)
    t0 = T[0]
    host.press("RES", 120)
    run(400)
    check_press("Tap mode RES", "RES", t0, 120)
    check("Frames sent by the firmware", FRAMES_SENT[0], 0, 0, "frames", "%d")


def scenario_main():
    # ---------------------------------------------------------------- 1
    mark("1. Power-on without a host: bypass")
    run(300)
    lo, hi = v_range("crp", 50, T[0])
    check(
        "Bypass idle voltage, CR+", (lo + hi) / 2, WIN["IDLE"][0], WIN["IDLE"][1], "V"
    )
    lo, hi = v_range("crm", 50, T[0])
    check(
        "Bypass idle voltage, CRM", (lo + hi) / 2, WIN["IDLE"][0], WIN["IDLE"][1], "V"
    )
    check_true("All outputs off", all(outputs_off(r) for r in TRACE))
    check(
        "Status frame period",
        (host.status[-1][0] - host.status[0][0]) / float(len(host.status) - 1),
        49,
        51,
        "ms",
        "%.1f",
    )
    s = host.last()
    check_true(
        "Status: CRC correct, no link, crystal clock",
        s["crc_ok"] and not s["link"] and s["crystal"],
    )
    check(
        "Status: measured CR+ voltage",
        s["v_es_crp"],
        WIN["IDLE"][0],
        WIN["IDLE"][1],
        "V",
    )

    # ---------------------------------------------------------------- 2
    mark("2. Tap mode (relay off): simulated presses, 120 ms each")
    host.on = True
    run(300)
    for name in ("RES", "SET", "DIST_UP", "DIST_DN", "MAIN", "LKAS"):
        t0 = T[0]
        host.press(name, 120)
        run(400)
        check_press("Tap %s" % name, name, t0, 120)
    check_true(
        "Relay and idle resistors stayed off",
        all(r[3] == 0 and r[4] == 0 for r in TRACE),
    )

    # ---------------------------------------------------------------- 3
    mark(
        "3. Tap mode: the driver pushes RES; a SET command at the same time is refused"
    )
    plant.wheel["crp"] = WHEEL_FOR["RES"]
    t0 = T[0]
    run(100)
    host.press("SET", 120)
    run(200)
    plant.wheel["crp"] = WHEEL_IDLE
    run(100)
    p = pulse("crp", WIN["RES"], t0, 400)
    check(
        "Driver RES reaches EyeSight directly",
        p[2] if p else None,
        WIN["RES"][0],
        WIN["RES"][1],
        "V",
    )
    check(
        "Driver RES length at the EyeSight pin",
        p[1] if p else None,
        299,
        301,
        "ms",
        "%d",
    )
    check_true(
        "No MOSFET channel closed", all(r[5] == 0 for r in TRACE if t0 < r[0] <= T[0])
    )
    check(
        "Status: press result (5 = refused, driver)",
        host.last()["result"],
        5,
        5,
        "",
        "%d",
    )
    host.press("SET", 120)
    run(200)
    check_true(
        "A command 100 ms after the driver is refused (hold-off)",
        all(r[5] == 0 for r in TRACE if t0 < r[0] <= T[0]),
    )
    run(1500)

    # ---------------------------------------------------------------- 4
    mark("4. In-line mode: relay on, idle resistors on")
    host.flags = 0x01
    t0 = T[0]
    run(400)
    check_true("Relay on, idle resistors on", plant.relay == 2 and TRACE[-1][4] == 1)
    for line in ("crp", "crm"):
        glitch = [
            r for r in TRACE if t0 < r[0] <= T[0] and r[column(line)] > WIN["IDLE"][1]
        ]
        check(
            "Relay change-over: time with the EyeSight line open (%s)" % line,
            len(glitch),
            0,
            5,  # IDLE_DELAY_MS + 1
            "ms",
            "%d",
        )
        if glitch:
            check(
                "Relay change-over: voltage of the open line (%s)" % line,
                max(r[column(line)] for r in glitch),
                2.4,
                3.0,
                "V",
            )
        lo, hi = v_range(line, t0, T[0])
        check(
            "Relay change-over: lowest voltage, no false button (%s)" % line,
            lo,
            WIN["IDLE"][0],
            WIN["IDLE"][1],
            "V",
        )
        lo, hi = v_range(line, T[0] - 200, T[0])
        check(
            "In-line idle voltage from the board resistor (%s)" % line,
            (lo + hi) / 2,
            WIN["IDLE"][0],
            WIN["IDLE"][1],
            "V",
        )
    s = host.last()
    check_true(
        "Status: relay on, idle resistors on, wheel idle on both lines",
        s["relay"] and s["idle"] and s["wheel_crp"] == 4 and s["wheel_crm"] == 4,
    )

    # ---------------------------------------------------------------- 5
    mark(
        "5. In-line mode: the firmware copies each wheel button to EyeSight (300 ms each)"
    )
    for name in ("RES", "SET", "DIST_UP", "DIST_DN", "MAIN", "LKAS"):
        line = BUTTON_LINE[name]
        t0 = T[0]
        plant.wheel[line] = WHEEL_FOR[name]
        run(300)
        plant.wheel[line] = WHEEL_IDLE
        run(200)
        p = pulse(line, WIN[name], t0, 500)
        if p is None:
            check_true("Copy %s: EyeSight voltage enters the window" % name, False)
            continue
        check(
            "Copy %s: EyeSight pin voltage" % name,
            p[2],
            WIN[name][0],
            WIN[name][1],
            "V",
        )
        check("Copy %s: delay wheel to EyeSight" % name, p[0], 0, 25, "ms", "%d")
        check(
            "Copy %s: press length at the EyeSight pin" % name,
            p[1],
            290,
            310,
            "ms",
            "%d",
        )
    check_true("No fault", not host.last()["fault"])
    run(1500)

    # ---------------------------------------------------------------- 6
    mark(
        "6. In-line mode: host press RES 120 ms, then a 1000 ms press that the driver overrides"
    )
    t0 = T[0]
    host.press("RES", 120)
    run(400)
    check_press("In-line RES", "RES", t0, 120)
    t0 = T[0]
    host.press("RES", 1000)
    run(200)
    t1 = T[0]
    plant.wheel["crp"] = WHEEL_FOR["SET"]
    run(300)
    plant.wheel["crp"] = WHEEL_IDLE
    run(300)
    p = pulse("crp", WIN["SET"], t1, 400)
    check(
        "Override: delay until EyeSight sees the driver's SET",
        p[0] if p else None,
        0,
        25,
        "ms",
        "%d",
    )
    check(
        "Override: EyeSight pin voltage",
        p[2] if p else None,
        WIN["SET"][0],
        WIN["SET"][1],
        "V",
    )
    check_true(
        "Override: the RES press did not continue",
        pulse("crp", WIN["RES"], t1 + 30, 900) is None,
    )
    check(
        "Status: press result (5 = stopped by the driver)",
        host.last()["result"],
        5,
        5,
        "",
        "%d",
    )
    run(1500)

    # ---------------------------------------------------------------- 7
    mark("7. Fault: the SET MOSFET does not close (read-back)")
    plant.broken.add("CH_SET")
    t0 = T[0]
    host.press("SET", 500)
    run(300)
    t_fault = first_time(lambda r: (r[8] & 1) == 0 and r[5] == 0, t0 + 5)
    check(
        "Time until the CR+ line is released (relay off, channel off)",
        t_fault + 5 if t_fault is not None else None,
        0,
        70,
        "ms",
        "%d",
    )
    s = host.last()
    check("Status: CR+ fault code (2 = read-back)", s["fault_crp"], 2, 2, "", "%d")
    check_true(
        "The two lines are in tap mode, no fault on CRM",
        plant.relay == 0 and TRACE[-1][4] == 0 and s["fault_crm"] == 0,
    )
    lo, hi = v_range("crp", T[0] - 100, T[0])
    check(
        "CR+ voltage after the release (wheel connected directly)",
        (lo + hi) / 2,
        WIN["IDLE"][0],
        WIN["IDLE"][1],
        "V",
    )
    plant.broken.clear()
    host.flags = 0x81
    run(100)
    host.flags = 0x01
    run(300)
    check_true(
        "After the clear command: no fault, relay on again",
        plant.relay == 2 and not host.last()["fault"],
    )

    # ---------------------------------------------------------------- 8
    mark("8. Fault: the RES MOSFET stays closed (stuck)")
    plant.stuck.add("CH_RES")
    t0 = T[0]
    run(300)
    t_fault = first_time(lambda r: (r[8] & 1) == 0, t0)
    check("Time until relay K1 is off", t_fault, 0, 90, "ms", "%d")
    check(
        "Status: CR+ fault code (3 = line not idle)",
        host.last()["fault_crp"],
        3,
        3,
        "",
        "%d",
    )
    plant.stuck.clear()
    host.flags = 0x81
    run(100)
    host.flags = 0x01
    run(400)
    check_true(
        "After the clear command: no fault, relay on again",
        plant.relay == 2 and not host.last()["fault"],
    )

    # ---------------------------------------------------------------- 8b
    mark("8b. Fault: the idle MOSFET of CRM does not close")
    host.flags = 0x00
    run(200)
    lo, hi = v_range("crp", T[0] - 200, T[0])
    check(
        "Relay change-over to tap mode: lowest voltage, no false button (crp)",
        lo,
        WIN["IDLE"][0],
        WIN["IDLE"][1],
        "V",
    )
    n_open = len([r for r in TRACE if r[0] > T[0] - 200 and r[1] > WIN["IDLE"][1]])
    check("Relay change-over to tap mode: open line (crp)", n_open, 0, 3, "ms", "%d")
    plant.broken.add("crm:CH_IDLE")
    host.flags = 0x01
    t0 = T[0]
    run(300)
    t_on = first_time(lambda r: r[8] & 1, t0)
    t_off = first_time(lambda r: not r[8] & 1, t0 + t_on) if t_on else None
    check("Time until relay K1 is off", t_off, 0, 100, "ms", "%d")
    check(
        "Status: CRM fault code (3 = line not idle)",
        host.last()["fault_crm"],
        3,
        3,
        "",
        "%d",
    )
    plant.broken.clear()
    host.flags = 0x81
    run(100)
    host.flags = 0x01
    run(400)
    check_true(
        "After the clear command: no fault, relay on again",
        plant.relay == 2 and not host.last()["fault"],
    )

    # ---------------------------------------------------------------- 9
    mark("9. The host stops during a 1200 ms press (CAN link lost)")
    host.press("RES", 1200)
    run(100)
    host.on = False
    t0 = T[0]
    run(500)
    t_off = first_time(outputs_off, t0)
    check(
        "Time from the last frame until all outputs are off (rule: 250 ms)",
        t_off + (t0 - host.last_tx) if t_off is not None else None,
        200,
        255,
        "ms",
        "%d",
    )
    check_true("Relay released (bypass)", plant.relay == 0)
    lo, hi = v_range("crp", T[0] - 100, T[0])
    check("CR+ voltage in bypass", (lo + hi) / 2, WIN["IDLE"][0], WIN["IDLE"][1], "V")
    check_true("Status: no link", not host.last()["link"])

    # ---------------------------------------------------------------- 10
    mark("10. Firmware hang during a press in in-line mode (watchdog)")
    host.on = True
    run(600)
    host.press("SET", 1200)
    run(100)
    check_true(
        "Before the hang: relay on and SET closed",
        plant.relay == 2 and TRACE[-1][5] != 0,
    )
    count_before = len(host.status)
    monitor.Parse("sysbus WriteWord 0x20023F00 0xE7FE")  # "b ." : endless loop
    monitor.Parse("sysbus.cpu PC 0x20023F00")
    t0 = T[0]
    host.on = False
    run(400)
    t_off = first_time(outputs_off, t0)
    check(
        "Time from the hang until all outputs are off (watchdog 100 ms)",
        t_off,
        0,
        105,
        "ms",
        "%d",
    )
    lo, hi = v_range("crp", T[0] - 100, T[0])
    check(
        "CR+ voltage after the reset (bypass)",
        (lo + hi) / 2,
        WIN["IDLE"][0],
        WIN["IDLE"][1],
        "V",
    )
    check_true(
        "The firmware runs again (status frames)", len(host.status) > count_before + 2
    )

    # ---------------------------------------------------------------- 11
    mark(
        "11. Slow relay: the wheel contact opens at the end of the operate time (worst case)"
    )
    global RELAY_BREAK_MS
    break_ms, RELAY_BREAK_MS = RELAY_BREAK_MS, RELAY_MAKE_MS
    host.on = True
    host.flags = 0
    run(300)
    t0 = T[0]
    host.flags = 0x01
    run(300)
    host.flags = 0
    run(300)
    check_true(
        "The relay operated and released",
        any(r[3] == 2 for r in TRACE if r[0] > t0) and plant.relay == 0,
    )
    lo, _ = v_range("crp", t0, T[0])
    check_true(
        "The wheel and the idle resistors are never parallel (2 kOhm, 1.9 V)",
        lo >= WIN["IDLE"][0],
        "lowest voltage %.3f V" % lo,
    )
    RELAY_BREAK_MS = break_ms

    # ---------------------------------------------------------------- 12
    mark("12. CAN bus-off: the controller stops and the firmware starts it again")
    monitor.Parse(
        "sysbus WriteDoubleWord 0x40006418 1"
    )  # FDCAN_CCCR.INIT, as the hardware does it
    run(50)
    check_true("Stopped after 50 ms", fdcan_init())
    run(100)
    check_true("Started again after 150 ms", not fdcan_init())
    count_before = len(host.status)
    run(300)
    check_true(
        "Status frames continue, link is good",
        len(host.status) > count_before + 2 and host.last()["link"],
    )

    # ---------------------------------------------------------------- 13
    mark("13. The crystal does not start: CAN stays off, bypass")
    check_true(
        "With the crystal: CAN transceiver in normal mode", not pin_is_high("CAN_STB")
    )
    monitor.Parse("sysbus WriteDoubleWord 0x400213FC 0")
    monitor.Parse("machine Reset")
    count_before = len(host.status)
    t0 = T[0]
    host.on = True
    run(300)
    host.press("RES", 120)
    run(300)
    check(
        "Frames sent without the crystal",
        len(host.status) - count_before,
        0,
        0,
        "frames",
        "%d",
    )
    check_true("CAN transceiver in standby", pin_is_high("CAN_STB"))
    check(
        "The firmware runs (1 ms counter), no reset loop",
        firmware_ms(),
        500,
        600,
        "ms",
        "%d",
    )
    check_true(
        "All outputs stay off, also after a command",
        all(outputs_off(r) for r in TRACE if t0 + 5 < r[0] <= T[0]),
    )
    lo, hi = v_range("crp", T[0] - 300, T[0])
    check("CR+ voltage (bypass)", (lo + hi) / 2, WIN["IDLE"][0], WIN["IDLE"][1], "V")


if COSIM_MODE == "listen_only":
    scenario_listen_only()
else:
    scenario_main()

failed = [r for r in RESULTS if not r["pass"]]
with open(COSIM_OUT_DIR + "/trace_%s.csv" % COSIM_MODE, "w") as out:
    out.write(
        "t_ms,v_es_crp,v_es_crm,relay,idle,channel_mask,wheel_crp,wheel_crm,relay_pins\n"
    )
    out.writelines("%d,%.4f,%.4f,%d,%d,%d,%d,%d,%d\n" % row for row in TRACE)
with open(COSIM_OUT_DIR + "/results_%s.json" % COSIM_MODE, "w") as out:
    json.dump(
        {
            "mode": COSIM_MODE,
            "results": RESULTS,
            "marks": MARKS,
            "sim_ms": T[0],
            "status_frames": len(host.status),
            "frames_sent": FRAMES_SENT[0],
        },
        out,
        indent=1,
    )
print("COSIM %s: %d checks, %d failed" % (COSIM_MODE, len(RESULTS), len(failed)))
