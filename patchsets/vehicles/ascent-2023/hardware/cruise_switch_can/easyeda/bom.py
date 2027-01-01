#!/usr/bin/env python3
"""Print bom_jlcpcb.csv with one more column, the part number of the manufacturer."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

BOARD = Path(__file__).resolve().parent.parent

catalog = json.loads((BOARD / "jlc_parts.json").read_text(encoding="utf-8"))
with (BOARD / "manufacturing/bom_jlcpcb.csv").open(encoding="utf-8", newline="") as f:
    rows = list(csv.DictReader(f))
out = csv.DictWriter(sys.stdout, [*rows[0], "Manufacturer Part"])
out.writeheader()
for row in rows:
    part = catalog[row["JLCPCB Part #"]]
    out.writerow(row | {"Manufacturer Part": part["mfr"]})
