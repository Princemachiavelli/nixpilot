# Python with atopile for build.py, as the command "atopile-python".
#
# The atopile of nixpkgs 0.15.9 stops with "illegal instruction" on a CPU without AVX-512: zig builds
# the C module for the CPU of the build machine. Build it for each x86-64 CPU.
pkgs:
let
  atopile = pkgs.python3Packages.atopile.overridePythonAttrs (old: {
    preBuild =
      builtins.replaceStrings
        [ ''"zig", *sys.argv[1:]]'' ]
        [ ''"zig", *sys.argv[1:], *(["-Dcpu=baseline"] if sys.argv[1:2] == ["build"] else [])]'' ]
        old.preBuild;
    doCheck = false; # nixpkgs runs the tests
  });
  python = pkgs.python3.withPackages (_: [ atopile ]);
in
pkgs.writeShellScriptBin "atopile-python" ''
  exec ${python}/bin/python3 "$@"
''
