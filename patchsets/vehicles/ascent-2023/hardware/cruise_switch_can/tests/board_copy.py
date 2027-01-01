"""A copy of the board directory that a test can damage."""

from __future__ import annotations

import csv
import json
import re
import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path

BOARD = Path(__file__).resolve().parent.parent
VEHICLE = BOARD.parent.parent
NAME = "cruise_switch_can"
# Files outside of the board directory that verify_design.py reads
OTHER_FILES = [
    "CRUISE_SWITCH_TODO.md",
    f"firmware/{NAME}/README.md",
    f"firmware/{NAME}/src/hal.c",
]


class Board:
    """Each method changes one file. It stops if the text to change is not there."""

    def __init__(self, root: Path) -> None:
        self.path = root / BOARD.relative_to(VEHICLE)
        skip = shutil.ignore_patterns(
            "3d", "tests", "__pycache__", "*.pdf", "*.png", "board_*"
        )
        shutil.copytree(BOARD, self.path, ignore=skip)
        for name in OTHER_FILES:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(VEHICLE / name, root / name)
        # The files in the Nix store are read-only
        for p in [root, *root.rglob("*")]:
            p.chmod(p.stat().st_mode | 0o200)

    def text(self, name: str, old: str, new: str, count: int = 1) -> None:
        """Replace text that is in the file exactly count times."""
        path = self.path / name
        was = path.read_text(encoding="utf-8")
        assert was.count(old) == count, f"{name}: {was.count(old)} times {old!r}"
        path.write_text(was.replace(old, new), encoding="utf-8")

    def part(self, ref: str, old: str, new: str) -> None:
        """Replace text in the entry of one part in generate_board.py."""
        path = self.path / "generate_board.py"
        was = path.read_text(encoding="utf-8")
        entry = re.search(
            rf'    Comp\(\n        "{ref}",\n.*?\n    \),\n', was, re.DOTALL
        )
        assert entry, ref
        assert entry[0].count(old) == 1, f"{ref}: {entry[0].count(old)} times {old!r}"
        now = was[: entry.start()] + entry[0].replace(old, new) + was[entry.end() :]
        path.write_text(now, encoding="utf-8")

    def layout(self, change: Callable[[dict], None]) -> None:
        path = self.path / "layout.json"
        data = json.loads(path.read_text())
        was = json.dumps(data)
        change(data)
        assert json.dumps(data) != was, "layout.json did not change"
        path.write_text(json.dumps(data))

    def width(self, net: str, width: float) -> None:
        """Give all tracks of a net a different width."""

        def change(data: dict) -> None:
            for line in data["critical_tracks"]:
                if line["net"] == net:
                    line["width"] = width
            for track in data["tracks"]:
                if track[6] == net:
                    track[4] = width

        self.layout(change)

    def row(self, name: str, key: str, column: str, value: str) -> None:
        """Change one field of manufacturing/name. key: text in the field "Designator"."""
        path = self.path / "manufacturing" / name
        with path.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        (found,) = [r for r in rows if key in r["Designator"].split(",")]
        assert found[column] != value
        found[column] = value
        with path.open("w", newline="", encoding="utf-8") as f:
            out = csv.DictWriter(f, rows[0])
            out.writeheader()
            out.writerows(rows)

    def track(self, net: str, old: str, new: str) -> None:
        """Replace text in the first track of a net in the PCB file."""
        path = self.path / f"{NAME}.kicad_pcb"
        was = path.read_text(encoding="utf-8")
        for m in re.finditer(r"\n\t\(segment\n.*?\n\t\)", was, re.DOTALL):
            if f'(net "{net}")' in m[0]:
                now = re.sub(old, new, m[0])
                assert now != m[0], old
                path.write_text(
                    was[: m.start()] + now + was[m.end() :], encoding="utf-8"
                )
                return
        raise AssertionError(f"no track of {net}")

    def gerber(self, name: str, change: Callable[[str], str]) -> None:
        """Change one file in gerbers/ and write gerbers.zip again."""
        path = self.path / f"manufacturing/gerbers/{NAME}-{name}"
        was = path.read_text(encoding="utf-8")
        now = change(was)
        assert now != was, name
        path.write_text(now, encoding="utf-8")
        self.zip()

    def zip(self, skip: str = "") -> None:
        folder = self.path / "manufacturing/gerbers"
        with zipfile.ZipFile(folder.parent / "gerbers.zip", "w") as z:
            for p in sorted(folder.iterdir()):
                if not skip or skip not in p.name:
                    z.writestr(p.name, p.read_bytes())
