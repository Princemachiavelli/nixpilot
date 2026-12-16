#!/usr/bin/env python3
"""StarPilot's own launch check of the map service (starpilot/maps/shadow_lifecycle.py, preflight) on a tree.

Usage: mapd_preflight.py <openpilot tree>

preflight() decides if the runtime starts mapd: the manifest (schema, goVersion, target, the hex fields), the
sourceDigest of mapd_repo, the upstream pin of upstream-sync.json, a static arm64 ELF, its SHA-256 and the source
stamps in it. The modules for the device (params, logging, the process manager, car structs) are stubs, and the
checks of the installed layout (owner of the offline map data, the selected snapshot, the package directory) pass:
they test the device's /data, not the package.
"""

import sys
import types
from pathlib import Path

tree = Path(sys.argv[1])


def stub(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module


stub("opendbc.car.structs", car=types.SimpleNamespace(CarParams=object))
stub("openpilot.common.basedir", BASEDIR=str(tree))
stub("openpilot.common.params", Params=object)
stub(
    "openpilot.common.swaglog",
    cloudlog=types.SimpleNamespace(
        info=print, warning=print, error=print, exception=print
    ),
)
stub(
    "openpilot.system.manager.process",
    NativeProcess=object,
    nativelauncher=lambda *a, **k: None,
)
stub(
    "openpilot.starpilot.maps.storage",
    STORAGE_ANCHOR=Path("/nonexistent"),
    offline_root=lambda: Path("/nonexistent"),
)

maps = tree / "openpilot/starpilot/maps"
artifact = types.ModuleType("openpilot.starpilot.maps.artifact")
exec(  # noqa: S102
    compile((maps / "artifact.py").read_text(), str(maps / "artifact.py"), "exec"),
    artifact.__dict__,
)
sys.modules[artifact.__name__] = artifact

lifecycle = types.ModuleType("openpilot.starpilot.maps.shadow_lifecycle")
lifecycle.__file__ = str(maps / "shadow_lifecycle.py")
exec(  # noqa: S102
    compile((maps / "shadow_lifecycle.py").read_text(), lifecycle.__file__, "exec"),
    lifecycle.__dict__,
)
for name in ("_owned_root", "_selected_snapshot", "_owned_package"):
    lifecycle.__dict__[name] = lambda *a, **k: True

provider = maps / "provider"
ok = lifecycle.preflight(
    binary=provider / "mapd",
    manifest_path=provider / "manifest.json",
    source=tree / "mapd_repo",
    checkout_root=tree,
)
print("mapd preflight", "ok" if ok else "failed")
sys.exit(0 if ok else 1)
