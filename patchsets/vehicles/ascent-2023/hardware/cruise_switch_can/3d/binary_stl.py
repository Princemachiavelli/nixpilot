#!/usr/bin/env python3
"""Convert the ASCII STL file of KiCad to binary STL (5 times smaller): binary_stl.py IN OUT"""

import re
import struct
import sys
from pathlib import Path

source, target = map(Path, sys.argv[1:])
facets = []
values: list[float] = []
for line in source.read_text().splitlines():
    if m := re.match(r"\s*(?:facet normal|vertex)\s+(\S+)\s+(\S+)\s+(\S+)", line):
        values += map(float, m.groups())
        if len(values) == 12:
            facets.append(struct.pack("<12fH", *values, 0))
            values = []
if not facets or values:
    raise SystemExit(f"{source}: this is not a complete ASCII STL file")
header = b"cruise switch interposer".ljust(80)
target.write_bytes(header + struct.pack("<I", len(facets)) + b"".join(facets))
