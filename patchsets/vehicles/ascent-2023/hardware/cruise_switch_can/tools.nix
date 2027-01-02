# Tools for build.sh, sim/run.sh of the firmware and verify_jlc.py. The dev shell "pcb" and the flake
# checks use this list, so that all of them have the same versions (flake.lock).
pkgs:
let
  kicad = import ./kicad.nix pkgs;
in
[
  kicad.kicad
  (pkgs.python3.withPackages (ps: [
    kicad.kicad-python
    ps.gerbonara
    ps.matplotlib
    ps.pytest
    ps.pytest-xdist
    ps.pyyaml
    ps.scipy
    ps.shapely
  ]))
  # Only one font and no settings of the user, so that the drawings are the same on each computer. DejaVu
  # Sans is wider than Arial: the text stays in its box also if the viewer replaces the font.
  (pkgs.writeShellScriptBin "wireviz" ''
    export FONTCONFIG_FILE=${pkgs.writeText "fonts.conf" ''
      <?xml version="1.0"?>
      <!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
      <fontconfig>
        <dir>${pkgs.dejavu_fonts}/share/fonts</dir>
        <cachedir prefix="xdg">fontconfig</cachedir>
        <match target="pattern">
          <edit name="family" mode="assign" binding="strong"><string>DejaVu Sans</string></edit>
        </match>
      </fontconfig>
    ''}
    exec ${pkgs.wireviz}/bin/wireviz "$@"
  '')
  pkgs.ngspice
  pkgs.librsvg
  pkgs.zip
  pkgs.poppler-utils
  pkgs.curl
  pkgs.gcc-arm-embedded
  pkgs.gnumake
  pkgs.renode
]
