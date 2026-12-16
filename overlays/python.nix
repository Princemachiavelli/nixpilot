# Python 3.12 extensions for openpilot: comma-deps-* wheel shims, uv.lock source builds, and scons.
final: prev:
let
  inherit (prev) lib;
in
{
  pythonPackagesExtensions = prev.pythonPackagesExtensions ++ [
    (
      pyFinal: pyPrev:
      # openpilot requires Python 3.12 (pycapnp)
      lib.optionalAttrs (pyPrev.python.pythonVersion == "3.12") (
        # comma's native dependencies (comma-deps-* of uv.lock): built by Nix, with the modules of comma's wheels
        # (pkgs/comma-deps.nix). pyFinal.pkgs: the package set of this Python's platform
        import ../pkgs/comma-deps.nix {
          inherit lib;
          inherit (pyFinal) pkgs;
          python = pyFinal;
        }
        # nanobind, pycapnp, inputs, libdatachannel-py: from source, with the versions of uv.lock
        // import ../pkgs/python {
          inherit lib pyFinal pyPrev;
          inherit (pyFinal) pkgs;
        }
        // {
          # nixpkgs scons (setup hook, env.patch: uses the build PATH) as a module of this Python,
          # SConstruct imports numpy and the comma-deps modules
          scons = pyFinal.toPythonModule (final.scons.override { python3Packages = pyFinal; });
        }
      )
    )
  ];
}
