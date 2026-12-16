"""The emulated panda (panda.resc) through the patchset's panda library: hardware type, firmware version and
signature, health and faults, CAN send and receive on the three buses (one emulated CAN bus).
test.py FW_DIR"""

import os
import sys
import time

from opendbc.car.structs import CarParams
from panda import Panda
from usbip import USBIP, USBIPHandle

fw = sys.argv[1]

# faults that come from the emulation, not the firmware (see default.nix)
FAULT_CLOCK = 1 << 16
FAULT_REGISTER_DIVERGENT = 1 << 18
ALLOWED_FAULTS = FAULT_CLOCK | FAULT_REGISTER_DIVERGENT

# the server starts after one second of emulated time (panda.resc)
for _ in range(300):
    try:
        usbip = USBIP("1-0")
        break
    except OSError:
        time.sleep(1)
else:
    sys.exit("no USB/IP server")
handle = USBIPHandle(usbip)
Panda.usb_connect = classmethod(
    lambda cls, serial, claim=True, no_error=False: (None, handle, "renode", False)
)
p = Panda(serial="renode", cli=False)


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name, detail, flush=True)
    if not ok:
        check.failed = True


check.failed = False


check("hardware type cuatro", p.get_type() == Panda.HW_TYPE_CUATRO, p.get_type())
version = p.get_version().rstrip("\0")
with open(os.path.join(fw, "version")) as f:
    expected_version = f.read().strip()
check("firmware version", version == expected_version, version)
check(
    "firmware signature",
    p.get_signature()
    == Panda.get_signature_from_firmware(os.path.join(fw, "panda_h7.bin.signed")),
)

h = p.health()
print("health", h, flush=True)
check("no permanent fault", h["fault_status"] != 2, h["fault_status"])
check(
    "faults only from the emulation",
    h["faults"] & ~ALLOWED_FAULTS == 0,
    hex(h["faults"]),
)
check("heartbeat disabled", h["heartbeat_disabled"])

# CAN: each bus sends one frame; the panda reports its own frame as sent (bus + 128) and receives the frames of
# the two other buses
p.set_safety_mode(CarParams.SafetyModel.allOutput)
sent = {bus: (0x100 + bus, bytes([bus, 1, 2, 3, 4, 5, 6, 7])) for bus in range(3)}
for bus, (addr, dat) in sent.items():
    p.can_send(addr, dat, bus, timeout=0)
want = {(addr, dat, bus + 128) for bus, (addr, dat) in sent.items()}
want |= {
    (addr, dat, rx) for bus, (addr, dat) in sent.items() for rx in range(3) if rx != bus
}
got = set()
deadline = time.monotonic() + 60
while not want <= got and time.monotonic() < deadline:
    got |= {(addr, bytes(dat), bus) for addr, dat, bus in p.can_recv()}
    time.sleep(0.1)
check(
    "CAN frames sent and received",
    want <= got,
    f"missing {sorted(want - got)}, got {sorted(got)}",
)
for bus in range(3):
    ch = p.can_health(bus)
    print("can_health", bus, ch, flush=True)
    check(f"CAN {bus} not bus-off", not ch["bus_off"])

print("firmware log:\n" + p.debug_read(0x400).decode(errors="replace"), flush=True)
p.close()
sys.exit(1 if check.failed else 0)
