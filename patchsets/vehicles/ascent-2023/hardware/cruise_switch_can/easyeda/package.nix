# EasyEDA Pro tools for build.sh and check.py. All three sources are fixed by a hash (Apache-2.0).
#
#   kicad-to-easyeda  our fork of the converter of EasyEDA: version 1.0.9 and one commit for each correction
#   easyeda-validate  the format check of EasyEDA
#   easyeda-python    Python with EasyEDA_conv, a reader of EasyEDA Pro files by a different author
pkgs:
let
  inherit (pkgs) lib;
  fork = pkgs.fetchFromGitHub {
    owner = "Princemachiavelli";
    repo = "kicad-to-easyeda-eprj3";
    rev = "fc22205b4dad6dd67ca5a4955c3a533d9227ff12"; # nixpilot-main
    hash = "sha256-LR/PDPEvUQHPWsw9BbJqtCcIxxK+j9kw4EuJFjLBscI=";
  };
  # The tests of the fork run here.
  converter = pkgs.runCommand "kicad-to-easyeda-eprj3" { nativeBuildInputs = [ pkgs.nodejs ]; } ''
    cp -r ${fork} $out
    chmod -R u+w $out
    cd $out
    HOME="$TMPDIR" npm test
    rm -rf dist
  '';
  format = pkgs.fetchFromGitHub {
    owner = "easyeda";
    repo = "easyeda-format-skill";
    rev = "c0ffeb4bcc03047bb32d88db9faed24e5ebcad30";
    hash = "sha256-+F2zhIgD+wJMNJIIAbPTeJc/wGdaWuiOOCQtJvUa+q4=";
  };
  reader = pkgs.fetchFromGitHub {
    owner = "fireostendere";
    repo = "EasyEDA_conv";
    rev = "2a3103d821543ae6c59710b253278d500e4e3c5a";
    hash = "sha256-AENHBbC5EDYPvw2mCbyxQNbT4YGFjfWiiu+F3oDxeTY=";
  };
  node = lib.getExe pkgs.nodejs;
  python = pkgs.python3.withPackages (ps: [
    ps.gerbonara
    ps.olefile
    ps.shapely
  ]);
in
pkgs.symlinkJoin {
  name = "easyeda-tools";
  paths = [
    (pkgs.writeShellScriptBin "kicad-to-easyeda" ''
      exec ${node} ${converter}/scripts/convert-kicad.js "$@"
    '')
    (pkgs.writeShellScriptBin "easyeda-validate" ''
      exec ${node} ${format}/skill_en/validate-source.js "$@"
    '')
    (pkgs.writeShellScriptBin "easyeda-python" ''
      export PYTHONPATH=${reader}/src PYTHONDONTWRITEBYTECODE=1
      exec ${python}/bin/python3 "$@"
    '')
  ];
}
