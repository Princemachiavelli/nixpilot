"""KiCad without a window for the generators: kicad-python starts "kicad-cli api-server".

Give each new item a fixed ID with with_id(), so that the same board gives the same files."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TypeVar

from generate_board import uid
from kipy import KiCad
from kipy.geometry import Vector2
from kipy.wrapper import Item

TIMEOUT_S = 300  # the first command loads all libraries

AnyItem = TypeVar("AnyItem", bound=Item)


@contextmanager
def session() -> Iterator[KiCad]:
    """A KiCad with all libraries of the library tables in KICAD_CONFIG_HOME (kicad_libs.py setup)."""
    with KiCad(headless=True, timeout_ms=TIMEOUT_S * 1000) as kicad:
        kicad.load_all_libraries()
        kicad.wait_for_libraries()
        yield kicad


def with_id(item: AnyItem, seed: str) -> AnyItem:
    item.id.value = uid(seed)
    return item


def mm(x: float, y: float) -> Vector2:
    return Vector2.from_xy_mm(x, y)
