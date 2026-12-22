# Patch openpilot's SCons build scripts for hermetic Nix (native & aarch64 cross) builds.
# Invoked from openpilot/build.nix postPatch with NIX_* environment variables.
set -euo pipefail

# tinygrad finds libLLVM via LLVM_PATH; ctypes.util.find_library does not work in the Nix sandbox.
substituteInPlace openpilot/selfdrive/modeld/SConscript \
  --replace-fail "ctypes.util.find_library('LLVM') is None" "not os.environ.get('LLVM_PATH')"

# Avoid hardcoding AGNOS's /usr/comma/lte/lte.sh; restart lte.service via systemd instead.
if [ -f openpilot/common/esim/lpa.py ]; then
  substituteInPlace openpilot/common/esim/lpa.py \
    --replace-quiet "subprocess.run(['/usr/comma/lte/lte.sh', 'start'], capture_output=True)" \
                    "subprocess.run(['sudo', 'systemctl', 'restart', 'lte.service'], capture_output=True)"
fi

# Platform & compiler from Nix stdenv rather than probing the build host.
substituteInPlace SConstruct \
  --replace-fail "COMMA_HARDWARE = os.path.isfile('/AGNOS')" "COMMA_HARDWARE = $NIX_COMMA_HARDWARE" \
  --replace-fail 'arch = subprocess.check_output(["uname", "-m"], encoding='"'"'utf8'"'"').rstrip()' \
                 "arch = \"$NIX_ARCH\"" \
  --replace-fail "'/data/scons_cache'" "os.environ['TMPDIR'] + '/scons_cache'" \
  --replace-fail "'/tmp/scons_cache'" "os.environ['TMPDIR'] + '/scons_cache'" \
  --replace-fail 'env = Environment(' \
                 'env = Environment(CC=os.environ["CC"], CXX=os.environ["CXX"], AR=os.environ["AR"], RANLIB=os.environ["RANLIB"],' \
  --replace-fail 'env["CC"] = "clang"' "" \
  --replace-fail 'env["CXX"] = "clang++"' "" \
  --replace-fail '  ENV={' '  ENV={**os.environ,' \
  --replace-fail "np.get_include()" "'$NIX_NUMPY_INCLUDE'" \
  --replace-fail '"TERA_PATH": acados.TERA_PATH' '"TERA_PATH": os.environ["TERA_PATH"]'

# libpanda (panda tests) uses its own SCons Environment with default compiler.
libpanda_env='CC=__import__("os").environ["CC"],'
grep -q 'ENV=' panda/tests/libpanda/SConscript || libpanda_env+=' ENV=__import__("os").environ,'
substituteInPlace panda/tests/libpanda/SConscript --replace-fail 'env = Environment(' \
  "env = Environment($libpanda_env"

# Python headers of the host Python (sysconfigdata), not the build Python running scons.
substituteInPlace SConstruct msgq_repo/SConscript \
  --replace-fail "sysconfig.get_paths()['include']" "sysconfig.get_config_var('INCLUDEPY')"

# Buffer backend (ION vs mainline DMA-BUF) from Nix config instead of probing /dev/ion on build host.
substituteInPlace msgq_repo/SConscript \
  --replace-fail "File('/dev/ion').exists()" "$NIX_MSGQ_ION_EXPR"
if grep -q "File('/dev/dma_heap/system').exists()" msgq_repo/SConscript; then
  substituteInPlace msgq_repo/SConscript \
    --replace-fail "File('/AGNOS').exists() and File('/dev/dma_heap/system').exists()" "$NIX_MSGQ_DMABUF_EXPR"
fi

# Content-addressed panda GITVERSION & normalized __FILE__ (no .git in Nix sandbox).
panda_ver=$(python3 "$NIX_PANDA_VERSION_PY" panda opendbc_repo)
substituteInPlace panda/SConscript \
  --replace-fail \
    'git = subprocess.check_output(["git", "rev-parse", "--short=8", "HEAD"], encoding='"'"'utf8'"'"').strip()' \
    "git = \"$panda_ver\"" \
  --replace-fail \
    'common_flags = []' \
    'common_flags = ["-fmacro-prefix-map=panda/board/=board/", "-fmacro-prefix-map=./board/=board/", f"-fmacro-prefix-map={opendbc.INCLUDE_PATH}/="]'
substituteInPlace panda/SConscript --replace-quiet \
  'Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], encoding='"'"'utf8'"'"').strip())' \
  'Path(".")'

if [ "$NIX_DEVICE" = "1" ]; then
  # Models are compiled on device (DEV=QCOM requires the Adreno GPU).
  substituteInPlace openpilot/selfdrive/modeld/SConscript \
    --replace-fail "if arch not in ('comma_arm64', 'Darwin') and" "if arch == 'comma_arm64' or arch != 'Darwin' and"
else
  # StarPilot on PC: drop committed QCOM chunked models so PC-compiled models take precedence.
  if [ -f openpilot/starpilot/models/catalog.py ]; then
    rm openpilot/selfdrive/modeld/models/{dmonitoring_model,ch3_driving}_tinygrad.pkl.chunk*
  fi
  # tinygrad on CUDA (HCQ): ensure captured JIT output buffers are allocated before next JIT consumes them.
  if grep -q "^  input_buf_uops: list\[UOp\] = \[u.base for u in input_uops if u.base.realized is not None\]" tinygrad_repo/tinygrad/engine/jit.py; then
    substituteInPlace tinygrad_repo/tinygrad/engine/jit.py --replace-fail \
      "  input_buf_uops: list[UOp] = [u.base for u in input_uops if u.base.realized is not None]" \
      "  input_buf_uops: list[UOp] = [u.base for u in input_uops if (u.base.op is not Ops.BUFFER or u.base.buffer.ensure_allocated()) and u.base.realized is not None]"
  fi
fi

if [ "$NIX_CAN_EXECUTE" = "0" ]; then
  # Cross-compile: point scons code generators at the build-platform compiled openpilot tree.
  paths=submodule_python_paths
  grep -q 'os.pathsep.join(dependency_python_paths)' SConstruct && paths=dependency_python_paths
  substituteInPlace SConstruct --replace-fail \
    "\"PYTHONPATH\": os.pathsep.join($paths)," \
    "\"PYTHONPATH\": os.pathsep.join([p.replace(Dir(\"#\").abspath, \"$NIX_BUILD_PLATFORM_BUILD\") for p in $paths]),"

  # Skip nanobind.stubgen (imports compiled target .so, cannot execute on build host).
  substituteInPlace msgq_repo/SConscript --replace-fail "-m nanobind.stubgen" "-c pass"
  if grep -q nanobind.stubgen rednose_repo/rednose/SConscript; then
    substituteInPlace rednose_repo/rednose/SConscript --replace-fail '"-m", "nanobind.stubgen"' '"-c", "pass"'
  fi
fi
