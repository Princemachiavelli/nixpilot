# CasADi for acados_template and long_mpc.py: the nixpkgs package (3.8.1; comma's wheel has 3.6.7, which does
# not build with the SWIG of nixpkgs) with only the core library and the Python module, as comma's wheel vendors
# it (it removes the solver plugins). The nixpkgs package builds every solver interface and does not
# cross-compile (libamplsolver is broken there).
{
  lib,
  casadi,
  python,
}:
let
  plugins = [
    "SUNDIALS"
    "BUILD_SUNDIALS"
    "CSPARSE"
    "BUILD_CSPARSE"
    "BLASFEO"
    "HPIPM"
    "FATROP"
    "OSQP"
    "PROXQP"
    "TINYXML"
    "BUILD_TINYXML"
    "DSDP"
    "BUILD_DSDP"
    "LAPACK"
    "QPOASES"
    "BLOCKSQP"
    "SLEQP"
    "IPOPT"
    "BONMIN"
    "CBC"
    "CLP"
    "MUMPS"
    "SPRAL"
    "HIGHS"
    "OPENMP"
    "FMI2"
  ];
in
python.pkgs.toPythonModule (
  (casadi.override {
    pythonSupport = true;
    python3Packages = python.pkgs;
  }).overrideAttrs
    (o: {
      pname = "casadi-core";
      # cross: nixpkgs has the host Python in nativeBuildInputs (UPSTREAM.md); CMake runs the build Python and
      # takes the headers of the host Python
      nativeBuildInputs = lib.remove python.pkgs.python o.nativeBuildInputs ++ [
        python.pythonOnBuildForHost
      ];
      buildInputs = [
        python
        python.pkgs.numpy
      ];
      cmakeFlags =
        lib.filter (f: !lib.any (p: lib.hasPrefix "-DWITH_${p}:" f) plugins) o.cmakeFlags
        ++ map (p: lib.cmakeBool "WITH_${p}" false) plugins
        ++ [
          "-DPython3_EXECUTABLE=${python.pythonOnBuildForHost.interpreter}"
          "-DPython3_INCLUDE_DIR=${python}/include/${python.libPrefix}"
        ];
      postFixup = (o.postFixup or "") + import ./python/compile-bytecode.nix python;
    })
)
