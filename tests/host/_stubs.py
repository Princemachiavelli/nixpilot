"""Shared lightweight CPU-only module stubs for host unit tests."""

from __future__ import annotations

import importlib.util
import sys
import types
from types import SimpleNamespace

TINYGRAD_STUB_SPECS: tuple[tuple[str, dict[str, object]], ...] = (
    ("tinygrad", {}),
    (
        "tinygrad.device",
        {"Buffer": object, "Device": SimpleNamespace(DEFAULT="CPU")},
    ),
    (
        "tinygrad.dtype",
        {
            "DType": object,
            "dtypes": SimpleNamespace(uint8="uint8", float32="float32"),
        },
    ),
    ("tinygrad.engine", {}),
    ("tinygrad.engine.jit", {"CapturedJit": object, "jit_load": lambda *a, **kw: None}),
    ("tinygrad.engine.realize", {"run_linear": lambda *a, **kw: None}),
    ("tinygrad.nn", {}),
    ("tinygrad.nn.state", {"safe_load_metadata": lambda *a, **kw: (None, None, {})}),
    ("tinygrad.codegen", {}),
    ("tinygrad.codegen.compile", {"lower_and_compile": lambda *a, **kw: None}),
    ("tinygrad.tensor", {"Tensor": object}),
    ("tinygrad.helpers", {"round_up": lambda x, n: ((x + n - 1) // n) * n}),
    ("tinygrad.uop", {}),
    ("tinygrad.uop.ops", {"UOp": object}),
)


def install_tinygrad_stubs() -> list[str]:
    """Install minimal tinygrad stubs when tinygrad is unavailable on CPU-only host runners.

    Returns the list of module names newly inserted into ``sys.modules`` so callers
    can restore ``sys.modules`` cleanly after tests finish.
    """
    if "tinygrad" in sys.modules or importlib.util.find_spec("tinygrad") is not None:
        return []
    installed: list[str] = []
    for mod_name, attrs in TINYGRAD_STUB_SPECS:
        if mod_name in sys.modules:
            continue
        mod = types.ModuleType(mod_name)
        for key, val in attrs.items():
            setattr(mod, key, val)
        sys.modules[mod_name] = mod
        installed.append(mod_name)
    return installed


def uninstall_tinygrad_stubs(installed: list[str]) -> None:
    """Remove only the stub modules previously added by ``install_tinygrad_stubs``."""
    for mod_name in installed:
        sys.modules.pop(mod_name, None)
