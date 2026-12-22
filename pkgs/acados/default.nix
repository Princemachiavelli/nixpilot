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
  postPatch = ''
    # Out-of-tree CMake generates blasfeo_target.h in the build dir, not the source tree.
    substituteInPlace external/blasfeo/kernel/armv8a/kernel_dgetrf_pivot_lib4.c \
      --replace-fail '#include "../../include/blasfeo_target.h"' '#include <blasfeo_target.h>'
  '';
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
    # Relative imports so acados_template works when nested under comma's `acados` package.
    substituteInPlace $out/acados_template/acados_ocp_qp.py \
      --replace-fail "from acados_template.acados_ocp_iterate import AcadosOcpIterate" \
                     "from .acados_ocp_iterate import AcadosOcpIterate"
    substituteInPlace $out/acados_template/gnsf.py \
      --replace-fail "from acados_template import AcadosModel, AcadosOcpDims, AcadosSimDims" \
                     "from . import AcadosModel, AcadosOcpDims, AcadosSimDims"
    # Make matplotlib, scipy, and Deprecated optional so codegen needs only numpy + casadi.
    substituteInPlace $out/acados_template/__init__.py \
      --replace-fail \
        "from .plot_utils import latexify_plot, plot_convergence, plot_contraction_rates, plot_trajectories, get_acados_colors, create_acados_cmap" \
        $'try:\n    from .plot_utils import latexify_plot, plot_convergence, plot_contraction_rates, plot_trajectories, get_acados_colors, create_acados_cmap\nexcept ImportError:\n    pass'
    cat > $out/acados_template/_compat.py <<'EOF'
    import numpy as np

    try:
        from scipy.linalg import block_diag
    except ImportError:
        def block_diag(*arrs):
            if not arrs:
                return np.empty((0, 0))
            mats = [np.atleast_2d(np.asarray(a)) for a in arrs]
            rows = sum(m.shape[0] for m in mats)
            cols = sum(m.shape[1] for m in mats)
            out = np.zeros((rows, cols), dtype=np.result_type(*mats))
            r = c = 0
            for m in mats:
                rr, cc = m.shape
                out[r:r + rr, c:c + cc] = m
                r += rr
                c += cc
            return out

    try:
        from deprecated.sphinx import deprecated
    except ImportError:
        def deprecated(*args, **kwargs):
            return lambda f: f
    EOF
    substituteInPlace $out/acados_template/acados_ocp.py \
      --replace-fail "from scipy.linalg import block_diag" "from ._compat import block_diag"
    substituteInPlace $out/acados_template/acados_ocp_solver.py \
      --replace-fail "import scipy.linalg" "from . import _compat as _scipy_linalg" \
      --replace-fail "scipy.linalg.block_diag" "_scipy_linalg.block_diag"
    find $out/acados_template -name '*.py' -exec sed -i 's/^from deprecated\.sphinx import deprecated$/from ._compat import deprecated/' {} +
    # Defer AcadosOcpIterate import in the Cython wrapper so compiled solvers have zero runtime
    # dependency on acados_template / scipy / deprecated.
    substituteInPlace $out/acados_template/acados_ocp_solver_pyx.pyx \
      --replace-fail "from acados_template.acados_ocp_iterate import AcadosOcpIterate" "" \
      --replace-fail "def get_iterate(self, int iteration=-1) -> AcadosOcpIterate:" \
                     $'def get_iterate(self, int iteration=-1):\n        from acados.acados_template.acados_ocp_iterate import AcadosOcpIterate'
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
