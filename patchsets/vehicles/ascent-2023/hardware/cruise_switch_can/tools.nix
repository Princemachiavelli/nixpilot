# Tools for build.sh, sim/run.sh of the firmware and verify_jlc.py. The dev shell "pcb" and the flake
# checks use this list, so that all of them have the same versions (flake.lock).
pkgs: [
  pkgs.kicad-small
  (pkgs.python3.withPackages (ps: [
    ps.gerbonara
    ps.matplotlib
    ps.pytest
    ps.pytest-xdist
    ps.scipy
    ps.shapely
  ]))
  pkgs.ngspice
  pkgs.librsvg
  pkgs.zip
  pkgs.poppler-utils
  pkgs.curl
  pkgs.gcc-arm-embedded
  pkgs.gnumake
  pkgs.renode
]
