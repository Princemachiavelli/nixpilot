# Harness cable check

openpilot reports open lines between the device and the harness box, and tells the user what to do. It works on the
comma 3X and the comma four, on AGNOS and on NixOS. The code is in the openpilot fork:
`openpilot/system/hardware/harness_check.py`, called by `hardwared`. `scripts/check-comma-harness` prints the same result.

## Lines

OBD-C is a USB-C connector with 12 V and CAN on it ([pinout](https://github.com/commaai/hardware/blob/master/harness/OBD-C.sch.pdf), [box](https://github.com/commaai/hardware/blob/master/harness/v3/Harness_Box.pdf)).

| Box pins | Signal | Checked |
|---|---|---|
| A4 A9 B4 B9, A1 A12 B1 B12 | 12 V, ground | No. Four pins in parallel hide one open pin |
| A8 (SBU1) | Relay, 240 ohm to ground | Yes |
| B8 (SBU2) | Ignition, 1 kohm to ground when on | No. Open looks the same as ignition off |
| A2 A3 / B2 B3 | CAN0 (car) / CAN2 (camera) | Yes, with the ignition on |
| A11 A10 | CAN1 | No. Not all cars use it |
| B11 B10 | CAN3 (OBD) | No. It needs a diagnostic request |

SBU voltages on a comma four: relay 0.09-0.12 V, ignition 0.30 V, open 1.81-1.83 V.

## Results

| Reading, relay closed | Result | Cause |
|---|---|---|
| 12 V, both SBU lines open | All signal lines open | Probably a charging or USB 2.0 cable, or the box is not connected |
| Only the ignition line is seen | Relay line open | Between the device and the box |
| Frames on only one of CAN0 and CAN2 | The other pair is open | Between the device and the box. The box connects the two buses, so it is not the car |
| Ignition on, no frames for 10 s | No CAN data | Cable, harness or car: not certain |

The check does not use `harnessStatus`: if only the relay line is open and the ignition is on, the panda reports the
wrong orientation and no ignition.

## User process

1. The alert names the open lines. It is persistent, because a cable change cuts the power.
2. The user connects the cable again at the device, then tries a different cable.
3. A good result, with the ignition on, replaces the alert with "Harness connection is good now".

The check is passive. It sends no CAN frames, does not move the relay, and does not stop a drive from starting.

## Why there is no flip test

A flip at the device end cannot show that a cable is bad: the box end decides which signal is on which wire. A proof
needs a flip at each end, and it fails if both lines of a pair are open, as in a charging cable. A different cable needs
only one restart, works for all faults, and can also correct the problem.

## Not tested yet

- SBU voltages on a comma 3X, and with the older 26-pin box.
- CAN with only one open wire of a pair. The check needs a fully silent bus, so it possibly gives no result.
- A real bad cable in the car.
