"""Write build.json (common/version.py) for an openpilot tree without .git.

Usage: build_metadata.py <tree root (BASEDIR)> <json: channel, openpilot.git_commit, ...>
The version and the release notes come from the tree.
"""

import json
import re
import sys
from pathlib import Path

d = Path(sys.argv[1])
m = json.loads(sys.argv[2])
op = m.setdefault("openpilot", {})
version_h = d / "openpilot/common/version.h"
version_match = re.search(r'"(.*)"', version_h.read_text())
if version_match is None:
    raise ValueError(f"Could not extract version string from {version_h}")
op["version"] = version_match.group(1)
releases = d / "RELEASES.md"
op["release_notes"] = (
    releases.read_text().split("\n\n\n")[0] if releases.exists() else ""
)
(d / "build.json").write_text(json.dumps(m, indent=2) + "\n")
