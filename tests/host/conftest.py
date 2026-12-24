"""Pytest configuration for host unit tests.

Provides shared CPU-only ``tinygrad`` stubbing during collection/execution when
``tinygrad`` is not installed, and cleans up inserted stubs on session teardown
so ``sys.modules`` is not poisoned across embedded runs.
"""

from __future__ import annotations

import sys
from pathlib import Path

_HOST_DIR = str(Path(__file__).resolve().parent)
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)

from _stubs import install_tinygrad_stubs, uninstall_tinygrad_stubs

_INSTALLED_TINYGRAD_STUBS: list[str] = []


def pytest_configure(config) -> None:
    global _INSTALLED_TINYGRAD_STUBS
    _INSTALLED_TINYGRAD_STUBS = install_tinygrad_stubs()


def pytest_unconfigure(config) -> None:
    global _INSTALLED_TINYGRAD_STUBS
    uninstall_tinygrad_stubs(_INSTALLED_TINYGRAD_STUBS)
    _INSTALLED_TINYGRAD_STUBS = []
