# acados as the comma-deps-acados wheel has it (commaai/dependencies acados/build.sh, removed there after
# 0.2.2): the commit of build.sh with the commits of its submodules (BLASFEO, HPIPM, qpOASES_e), qpOASES on, the
# BLASFEO target of comma's builds (the x86 wheel: X64_INTEL_HASWELL, which X64_AUTOMATIC selected on comma's
# builder; on aarch64 ARMV8A_ARM_CORTEX_A57); the Python template (acados_template) and the template renderer
# (t_renderer, Rust; the repository has no Cargo.lock, pkgs/acados/t_renderer-Cargo.lock: cargo generate-lockfile).
# Not in nixpkgs (UPSTREAM.md); its blasfeo and hpipm are newer than the ones acados builds with.
{
  lib,
  stdenv,
  fetchFromGitHub,
  cmake,
  rustPlatform,
}:
let
  rev = "8af9b0ad180940ef611884574a0b27a43504311d";
  blasfeo = fetchFromGitHub {
    owner = "giaf";
    repo = "blasfeo";
    rev = "edf92b396adddd9e548b9786f87ad290a0971329";
    hash = "sha256-ttt21lpPsEfSiJnVzCaUw8g9h/BoLbNu4MR114F1Btg=";
  };
  hpipm = fetchFromGitHub {
    owner = "giaf";
    repo = "hpipm";
    rev = "7f8e8de828be86b6ae3d373e8e56f9f3b1fd45aa";
    hash = "sha256-e2PZciO9xniTDjeW/uwz9mS5kiqymaptaoXpTWJjgeA=";
  };
  qpoases = fetchFromGitHub {
    owner = "acados";
    repo = "qpOASES";
    rev = "77ce8944825d6857c606655ed60ced5ea30017a5";
    hash = "sha256-SObuxPjT+nlv1MCbatksoTRt5xX7u9yHYFizaJd0Png=";
  };
  t_renderer = rustPlatform.buildRustPackage {
    pname = "t_renderer";
    version = "0.1.0";
    src = fetchFromGitHub {
      owner = "acados";
      repo = "tera_renderer";
      rev = "c41c5a03a03a42d3ac5084ddcd415502f7721b05";
      hash = "sha256-7vH9Dbu+jptLWZsI9E7eHfAWOn0N2Qz6vkUkBDlpSDI=";
    };
    cargoLock.lockFile = ./t_renderer-Cargo.lock;
    postPatch = "cp ${./t_renderer-Cargo.lock} Cargo.lock";
    meta.mainProgram = "t_renderer";
  };
  blasfeoTarget =
    {
      x86_64 = "X64_INTEL_HASWELL";
      aarch64 = "ARMV8A_ARM_CORTEX_A57";
    }
    .${stdenv.hostPlatform.parsed.cpu.name};
in
stdenv.mkDerivation {
  pname = "acados";
  version = "0-unstable-2023-07-04";
  strictDeps = true;
  src = fetchFromGitHub {
    owner = "acados";
    repo = "acados";
    inherit rev;
    hash = "sha256-BMuwTjHXeLeLaudNAL3seF4ZxQY1siFomlDKRFXlTqE=";
  };
  postUnpack = ''
    for d in blasfeo:${blasfeo} hpipm:${hpipm} qpoases:${qpoases}; do
      rmdir $sourceRoot/external/''${d%%:*}
      cp -r ''${d#*:} $sourceRoot/external/''${d%%:*}
      chmod -R u+w $sourceRoot/external/''${d%%:*}
    done
  '';
  nativeBuildInputs = [ cmake ];
  cmakeFlags = [
    "-DACADOS_WITH_QPOASES=ON"
    "-DBLASFEO_TARGET=${blasfeoTarget}"
    "-DACADOS_INSTALL_DIR=${placeholder "out"}"
    "-DCMAKE_POLICY_VERSION_MINIMUM=3.5"
  ];
  # as build.sh: old C that current compilers reject
  env = {
    NIX_CFLAGS_COMPILE = "-Wno-implicit-function-declaration -Wno-incompatible-pointer-types";
    # the BLASFEO assembly has no .note.GNU-stack: the linker marks libblasfeo.so with an executable stack, which
    # glibc 2.41 and newer do not load with dlopen (the Python modules)
    NIX_LDFLAGS = "-z noexecstack";
  };
  postInstall = ''
    rm -f $out/lib/*.json
    cp -r ../interfaces/acados_template/acados_template $out/acados_template
    # as build.sh: Python 3 has f-strings, and a relative import of the package
    find $out/acados_template -type f \( -name '*.py' -o -name '*.pyx' -o -name '*.pxd' \) -exec sed -i '/future.fstrings/d' {} +
    sed -i 's/^from acados_template\.utils /from ..utils /' $out/acados_template/gnsf/check_reformulation.py
    install -Dm755 ${lib.getExe t_renderer} $out/bin/t_renderer
  '';
  passthru = { inherit t_renderer; };
  meta = {
    description = "Fast and embedded solvers for nonlinear optimal control";
    homepage = "https://github.com/acados/acados";
    license = lib.licenses.bsd2;
    platforms = [
      "x86_64-linux"
      "aarch64-linux"
    ];
  };
}
