# acados v0.6.2 with its matching BLASFEO and HPIPM submodules and Rust t_renderer (v0.2.1),
# built without qpOASES (openpilot's longitudinal MPC uses PARTIAL_CONDENSING_HPIPM exclusively).
# BLASFEO targets match comma's builds: X64_INTEL_HASWELL on x86_64, ARMV8A_ARM_CORTEX_A57 on aarch64.
# pkgs/acados/t_renderer-Cargo.lock is generated via `cargo generate-lockfile` (upstream has no Cargo.lock).
{
  lib,
  stdenv,
  fetchFromGitHub,
  cmake,
  rustPlatform,
}:
let
  version = "0.6.2";
  rev = "87c18f18fbcbf86527eb264de4898fb735f7929b";
  blasfeo = fetchFromGitHub {
    owner = "giaf";
    repo = "blasfeo";
    rev = "0a3df8683c6bf9d98168d616e0c5d05938c9d51c";
    hash = "sha256-FpayJmOPm3oC2jaO3SHLFYv5XkyWMjBVLc4UCYin+Lk=";
  };
  hpipm = fetchFromGitHub {
    owner = "giaf";
    repo = "hpipm";
    rev = "802bbac257037ca890f42107b24de12ba3b21808";
    hash = "sha256-uEshQgHxPJHzdiGtpxQSOHd7RybqwEjM9vsGl7ulOX4=";
  };
  t_renderer = rustPlatform.buildRustPackage {
    pname = "t_renderer";
    version = "0.2.1";
    src = fetchFromGitHub {
      owner = "acados";
      repo = "tera_renderer";
      rev = "a480a64b0a2cc15d4b1e6146e986388709ac0716";
      hash = "sha256-T1++D0J94Y0Ti++RjmI4jGzypAtd2c12nFelcSM1BDw=";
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
  inherit version;
  strictDeps = true;
  src = fetchFromGitHub {
    owner = "acados";
    repo = "acados";
    inherit rev;
    hash = "sha256-/PhyTji0rhZzCJ69Uoz4SBIrzTI75jqvg5wM+YZZBDA=";
  };
  postUnpack = ''
    for d in blasfeo:${blasfeo} hpipm:${hpipm}; do
      rmdir $sourceRoot/external/''${d%%:*}
      cp -r ''${d#*:} $sourceRoot/external/''${d%%:*}
      chmod -R u+w $sourceRoot/external/''${d%%:*}
    done
  '';
  # Out-of-tree blasfeo_target.h include, relative imports for comma's nested `acados` package,
  # optional matplotlib/scipy/deprecated compatibility, and deferred Cython AcadosOcpIterate import.
  patches = [ ./nix-compat.patch ];
  nativeBuildInputs = [ cmake ];
  cmakeFlags = [
    "-DACADOS_WITH_QPOASES=OFF"
    "-DBLASFEO_TARGET=${blasfeoTarget}"
    "-DACADOS_INSTALL_DIR=${placeholder "out"}"
  ];
  env = {
    # Ensure libblasfeo.so marks a non-executable stack (glibc 2.41+ rejects dlopen on execstack).
    NIX_LDFLAGS = "-z noexecstack";
  };
  postInstall = ''
    # Materialize libblasfeo.so.0 (the SONAME) as the real file so SConscript's Copy does not
    # produce a dangling relative symlink to libblasfeo.so.0.1.4.3 inside c_generated_code/.
    real_blasfeo=$(readlink -f $out/lib/libblasfeo.so)
    cp "$real_blasfeo" "$TMPDIR/libblasfeo.so.0"
    rm -f $out/lib/libblasfeo.so*
    mv "$TMPDIR/libblasfeo.so.0" $out/lib/libblasfeo.so.0
    ln -s libblasfeo.so.0 $out/lib/libblasfeo.so
    install -Dm644 ../lib/link_libs.json $out/lib/link_libs.json
    printf '%s\n' "${rev}" > $out/lib/git_commit_hash
    cp -r ../interfaces/acados_template/acados_template $out/acados_template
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
