# The sub-repos of openpilot that are only Python, as Python packages (python-tree.nix adds them to an environment).
#
# Not here: msgq and rednose have libraries that scons builds with openpilot, and modeld imports
# tinygrad_repo.examples, which is not in the tinygrad package. They stay in the tree.
{
  lib,
  python,
  # name -> { src; version; }
  sources,
}:
let
  p = python.pkgs;
  dependencies = {
    opendbc = [
      p.numpy
      p.tqdm
      p.pycryptodome
      # nixpilot uses fastcapnp. The upstream pin, StarPilot and sunnypilot use pycapnp.
      p.comma-deps-fastcapnp
      p.pycapnp
    ];
    teleoprtc = [ p.libdatachannel-py ];
    jetlink = [ p.numpy ];
  };
in
lib.mapAttrs (
  pname: s:
  p.buildPythonPackage {
    inherit pname;
    inherit (s) version src;
    pyproject = true;
    build-system = [ p.setuptools ];
    dependencies = dependencies.${pname};
    # the names in pyproject.toml are those of PyPI and of git repositories
    dontCheckRuntimeDeps = true;
    # the checks of the stack run the tests (opendbc-safety-tests, opendbc-car-tests, jetlink-test)
    doCheck = false;
    pythonImportsCheck = [ pname ];
    # .pyc files with the hash of the source, as in the tree. No process uses -O.
    postFixup = "find $out -name '*.opt-[12].pyc' -delete";
  }
) sources
