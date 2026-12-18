# openpilot built with scons, like a checkout after `scons`.
#
# One function for all targets, the platform comes from the package set:
#   pkgs.callPackage                             PC build (x86_64-linux or aarch64-linux)
#   pkgsCross.aarch64-multiplatform.callPackage  comma device, cross-compiled on x86_64 (device = true)
#   <native aarch64 pkgs>.callPackage            comma device, built on an aarch64 builder (device = true)
#
# scons and the code generators (capnpc, acados, rednose/sympy) run on the build platform. The compiled code
# uses the libraries and Python headers of the host platform.
{
  lib,
  clangStdenv,
  python312,
  buildPackages,
  gccStdenv,
  git,
  libGL,
  libdrm,
  libgbm,
  symlinkJoin,
  removeReferencesTo,
  opPackages,
  src,
  name,
  # build.json content (channel, openpilot.git_commit, ...); version and release_notes come from the tree
  buildMetadata ? { },
  minimal ? true,
  # build for the comma device (SConstruct arch comma_arm64, camerad, V4L2 encoder, ION buffers)
  device ? false,
  # uapi headers of the AGNOS kernel (Qualcomm camera, video and ION interfaces), required for device builds
  agnosKernelHeaders ? null,
  # the device runs the vamOS mainline kernel (patchset deviceKernel = "vamos"): VisionIPC buffers from the DMA-BUF
  # heap (msgq visionbuf.cc), not ION; agnosKernelHeaders are then the vamOS headers (vamosKernelHeaders)
  mainlineKernel ? false,
  # openpilot built for the build platform, required when cross-compiling. The code generators import
  # its compiled Python modules (msgq, params).
  buildPlatformBuild ? null,
  # LFS files: path in the tree -> fetched file. Replaces the pointer files.
  lfsFiles ? { },
}:
assert device -> clangStdenv.hostPlatform.isAarch64 && agnosKernelHeaders != null;
assert !clangStdenv.buildPlatform.canExecute clangStdenv.hostPlatform -> buildPlatformBuild != null;
let
  stdenv = clangStdenv;
  inherit (python312) sitePackages;

  # runs scons and the code generators
  buildPython = python312.pythonOnBuildForHost.withPackages opPackages.all;
  buildDeps = buildPython.pkgs;
  # comma-deps for the host platform. SConstruct imports their pure-Python modules for the paths to the
  # libraries and headers. Only the scons process gets them (--site-dir), the tools it runs use the build Python.
  hostCommaDeps = symlinkJoin {
    name = "comma-deps-${stdenv.hostPlatform.system}";
    paths =
      opPackages.commaDeps python312.pkgs
      ++ lib.optionals (!device) (opPackages.commaDepsTools python312.pkgs);
  };

  canExecute = stdenv.buildPlatform.canExecute stdenv.hostPlatform;

  # arm-none-eabi-gcc for the panda firmware: the same nixpkgs version as panda-fw.
  # buildPackages: the callPackage argument would be the host platform variant.
  armGcc = buildPackages.gcc-arm-embedded;

  # Build-time paths in the output, not runtime dependencies: header paths in the debug info (compiler,
  # libstdc++ of gcc, glibc), interpreters of build scripts, generator inputs and the compile database
  buildOnly = [
    buildPython
    buildPython.pkgs.python
    buildPackages.bash
    armGcc
    stdenv.cc
    stdenv.cc.cc
    stdenv.cc.libc_dev
    gccStdenv.cc.cc # libstdc++ headers, clang uses the libstdc++ of gcc
  ]
  ++ (armGcc.passthru.unwrappedPaths or [ ])
  ++ lib.optional device agnosKernelHeaders
  ++ lib.optional (buildPlatformBuild != null) buildPlatformBuild;
in
stdenv.mkDerivation {
  inherit name src;

  strictDeps = true;
  # scons on the build Python, its setup hook gives the build phase
  nativeBuildInputs = [
    buildDeps.scons
    buildPython
    git
    armGcc
    removeReferencesTo
  ];
  # python312: its setup hook sets _PYTHON_SYSCONFIGDATA_NAME, so the build Python gives the host
  # EXT_SUFFIX and include dir.
  # The other libraries are the system libraries that SConstruct allows (allowed_system_libs).
  buildInputs = [
    python312
    libGL
    libdrm
    libgbm
  ]
  ++ lib.optional device agnosKernelHeaders;
  # match the upstream compiler flags, the Nix wrapper adds fortify and format checks
  hardeningDisable = [ "all" ];

  postPatch = ''
    patchShebangs --build .

    # the mode of the LFS pointer stays (the fetched file is 444; the updater is a program). Without a pointer
    # (a file that the tree does not have, StarPilot): 444
    ${lib.concatStrings (
      lib.mapAttrsToList (path: file: ''
        mode=$(stat -c %a ${lib.escapeShellArg path} 2> /dev/null || echo 444)
        cp --remove-destination ${file} ${lib.escapeShellArg path}
        chmod "$mode" ${lib.escapeShellArg path}
      '') lfsFiles
    )}
    # tinygrad finds libLLVM with LLVM_PATH, find_library does not work in the Nix sandbox
    substituteInPlace openpilot/selfdrive/modeld/SConscript \
      --replace-fail "ctypes.util.find_library('LLVM') is None" "not os.environ.get('LLVM_PATH')"

    # Platform from the Nix host platform, not from the build machine
    substituteInPlace SConstruct \
      --replace-fail "COMMA_HARDWARE = os.path.isfile('/AGNOS')" "COMMA_HARDWARE = ${
        if device then "True" else "False"
      }" \
      --replace-fail 'arch = subprocess.check_output(["uname", "-m"], encoding='"'"'utf8'"'"').rstrip()' \
                     'arch = "${stdenv.hostPlatform.uname.processor}"' \
      --replace-fail "'/data/scons_cache'" "os.environ['TMPDIR'] + '/scons_cache'" \
      --replace-fail "'/tmp/scons_cache'" "os.environ['TMPDIR'] + '/scons_cache'"
    # Compiler from stdenv (target prefixed when cross-compiling), also on comma_arm64
    substituteInPlace SConstruct \
      --replace-fail 'env = Environment(' \
                     'env = Environment(CC=os.environ["CC"], CXX=os.environ["CXX"], AR=os.environ["AR"], RANLIB=os.environ["RANLIB"],' \
      --replace-fail 'env["CC"] = "clang"' "" \
      --replace-fail 'env["CXX"] = "clang++"' ""
    # The Nix compiler wrapper gets the paths of buildInputs from the environment (NIX_CFLAGS_COMPILE, ...).
    # SConstruct gives the build commands only PATH and the Python variables.
    substituteInPlace SConstruct --replace-fail '  ENV={' '  ENV={**os.environ,'
    # libpanda (panda tests, also built on the device) has its own environment with the scons default compiler
    libpanda_env='CC=__import__("os").environ["CC"],'
    grep -q 'ENV=' panda/tests/libpanda/SConscript || libpanda_env+=' ENV=__import__("os").environ,'
    substituteInPlace panda/tests/libpanda/SConscript --replace-fail 'env = Environment(' \
      "env = Environment($libpanda_env"
    # Python headers and extension suffix of the host Python (sysconfigdata), not of the Python that runs scons
    substituteInPlace SConstruct msgq_repo/SConscript \
      --replace-fail "sysconfig.get_paths()['include']" "sysconfig.get_config_var('INCLUDEPY')"
    substituteInPlace SConstruct \
      --replace-fail "np.get_include()" "'${python312.pkgs.numpy}/${sitePackages}/numpy/_core/include'"
    # acados code generation runs t_renderer, use the build platform binary
    substituteInPlace SConstruct \
      --replace-fail '"TERA_PATH": acados.TERA_PATH' '"TERA_PATH": os.environ["TERA_PATH"]'
    # ION buffers on the device. Upstream checks /dev/ion of the machine that builds.
    substituteInPlace msgq_repo/SConscript \
      --replace-fail "File('/dev/ion').exists()" ${
        if mainlineKernel then "False" else "'arch == \"comma_arm64\"'"
      }
    # msgq#726 (mainline-pix): select visionbuf_dmabuf.cc for comma_arm64 on mainline kernels
    # instead of probing /AGNOS and /dev/dma_heap/system on the build host.
    if grep -q "File('/dev/dma_heap/system').exists()" msgq_repo/SConscript; then
      substituteInPlace msgq_repo/SConscript \
        --replace-fail "File('/AGNOS').exists() and File('/dev/dma_heap/system').exists()" ${
          if mainlineKernel then "'arch == \"comma_arm64\"'" else "False"
        }
    fi

    # No .git in the sandbox: derive GITVERSION strictly from panda + opendbc/safety C sources
    # and normalize __FILE__ so openpilot-device and standalone panda-fw emit bit-for-bit identical
    # STM32H7 binaries (avoiding spurious reflashes when non-safety files or profile names change).
    panda_ver=$(python3 ${./panda_version.py} panda opendbc_repo)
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
  ''
  + lib.optionalString device ''
    # The models are compiled on the device: tinygrad DEV=QCOM needs the device GPU
    substituteInPlace openpilot/selfdrive/modeld/SConscript \
      --replace-fail "if arch not in ('comma_arm64', 'Darwin') and" "if arch == 'comma_arm64' or arch != 'Darwin' and"
  ''
  + lib.optionalString (!device) ''
    # StarPilot on the PC: its committed models are compiled for the comma GPU (QCOM), and the chunks would take
    # precedence over the built files (common/file_chunker.py). Compile both for the PC: the driver monitoring
    # model (its SConscript does) and the bundled driving model ch3 (postBuild)
    if [ -f openpilot/starpilot/models/catalog.py ]; then
      rm openpilot/selfdrive/modeld/models/{dmonitoring_model,ch3_driving}_tinygrad.pkl.chunk*
    fi
    # tinygrad on CUDA (an HCQ device): the output of a captured JIT is not allocated after its first call (the
    # data is there), and the JIT drops an input that is not allocated: the inputs and the externs of the next JIT
    # do not line up ("extern 6 must match its EXTERN"; StarPilot's camera warp to its policy). Allocate it.
    if grep -q "^  input_buf_uops: list\[UOp\] = \[u.base for u in input_uops if u.base.realized is not None\]" tinygrad_repo/tinygrad/engine/jit.py; then
      substituteInPlace tinygrad_repo/tinygrad/engine/jit.py --replace-fail \
        "  input_buf_uops: list[UOp] = [u.base for u in input_uops if u.base.realized is not None]" \
        "  input_buf_uops: list[UOp] = [u.base for u in input_uops if (u.base.op is not Ops.BUFFER or u.base.buffer.ensure_allocated()) and u.base.realized is not None]"
    fi
  ''
  + lib.optionalString (!canExecute) ''
    # The Python tools that scons runs (code generators) import the build platform tree first. The list is
    # submodule_python_paths upstream, dependency_python_paths in StarPilot.
    paths=submodule_python_paths
    grep -q 'os.pathsep.join(dependency_python_paths)' SConstruct && paths=dependency_python_paths
    substituteInPlace SConstruct --replace-fail \
      "\"PYTHONPATH\": os.pathsep.join($paths)," \
      "\"PYTHONPATH\": os.pathsep.join([p.replace(Dir(\"#\").abspath, \"${buildPlatformBuild}\") for p in $paths]),"

    # No type stubs: nanobind.stubgen imports the compiled module, which cannot run on the build platform
    substituteInPlace msgq_repo/SConscript --replace-fail "-m nanobind.stubgen" "-c pass"
    # (StarPilot's rednose makes no stubs)
    if grep -q nanobind.stubgen rednose_repo/rednose/SConscript; then
      substituteInPlace rednose_repo/rednose/SConscript --replace-fail '"-m", "nanobind.stubgen"' '"-c", "pass"'
    fi
  '';

  enableParallelBuilding = true;
  dontAddPrefix = true;
  sconsFlags = [
    # glibc 2.44 sets _XOPEN_SOURCE 800, Python 3.12 pyconfig.h sets 700. Ubuntu's glibc
    # sets the same value as Python, so upstream does not see this warning.
    "--ccflags=-Wno-macro-redefined"
    "--site-dir=${hostCommaDeps}/${sitePackages}"
  ]
  ++ lib.optional minimal "--minimal";

  preBuild = ''
    export HOME=$TMPDIR
    # The Python tools that scons runs with sys.executable import the build packages
    export PYTHONPATH=$PYTHONPATH:${buildPython}/${sitePackages}
    # Build platform binaries of the code generators
    # models on the PC: tinygrad CPU:LLVM (the compiler runs on the build platform).
    # tinygrad loads its libraries with these paths, find_library does not work in the Nix sandbox.
    export LLVM_PATH=${buildPackages.llvmPackages.libllvm.lib}/lib/libLLVM.so
    export LIBC_PATH=${buildPackages.stdenv.cc.libc}/lib/libc.so.6
    export M_PATH=${buildPackages.stdenv.cc.libc}/lib/libm.so.6
    export RT_PATH=${buildPackages.stdenv.cc.cc.lib}/lib/libgcc_s.so.1
    export TERA_PATH=${buildDeps."comma-deps-acados"}/${sitePackages}/acados/install/bin/t_renderer
    export PATH=${buildDeps."comma-deps-capnproto"}/${sitePackages}/capnproto/install/bin:$PATH
  '';

  # StarPilot on the PC: the bundled driving model ch3 ("Crumbly Cheddar"). Its source is openpilot's
  # driving_supercombo.onnx (its catalog: the same SHA-256, an LFS file of the tree). StarPilot loads only
  # artifacts of its own compiler (starpilot/models/compile.py), with the arguments of scripts/model_compiler.py
  # and the device of the PC. On the device, the compiler and modeld use the legacy tinygrad runtime 9d0446a
  # (tinygrad_model_runtime); on the PC, modeld loads with the tinygrad of the tree (runtime_bridge prepare():
  # AGNOS only), so the compiler runs with that tinygrad (compile_pc.py). It writes temporary files in the current directory, and opens the ONNX file for writing
  # (tinygrad's disk device): a copy, the LFS files are read-only.
  postBuild = lib.optionalString (!device) ''
    if [ -f openpilot/starpilot/models/catalog.py ]; then
      root=$PWD
      mkdir -p $TMPDIR/ch3 && pushd $TMPDIR/ch3
      install -m644 $root/openpilot/selfdrive/modeld/models/driving_supercombo.onnx .
      DEV=CPU:LLVM PYTHONPATH=$root:$root/tinygrad_repo:$PYTHONPATH python3 ${../pkgs/starpilot/compile_pc.py} \
        --model-type supercombo --model-size 512x256 --camera-resolutions 1928x1208 1344x760 \
        --behavior-version v16 --output $root/openpilot/selfdrive/modeld/models/ch3_driving_tinygrad.pkl --out-of-band \
        --image-history-pipeline policy --supercombo-onnx driving_supercombo.onnx
      popd
      rm -r $TMPDIR/ch3
    fi
  '';

  installPhase = ''
    runHook preInstall
    rm -rf .sconsign.dblite
    cp -r . $out
    runHook postInstall
  '';

  postInstall = ''
    # build.json, as release builds write it (common/version.py reads it when there is no .git)
    python3 ${./build_metadata.py} $out ${lib.escapeShellArg (builtins.toJSON buildMetadata)}
    # StarPilot on the PC: the bundled driving model is the one compiled above, not the QCOM artifact
    if [ -f $out/openpilot/starpilot/models/catalog.py ] && [ -f $out/openpilot/selfdrive/modeld/models/ch3_driving_tinygrad.pkl ]; then
      m=$out/openpilot/selfdrive/modeld/models/ch3_driving_tinygrad.pkl
      substituteInPlace $out/openpilot/starpilot/models/catalog.py \
        --replace-fail 'DEFAULT_SMALL_SHA256 = "84905ee2bbbbb0429b8a1dec1becdd49e0c766dc0139642e291da1ff17e9b019"' \
          "DEFAULT_SMALL_SHA256 = \"$(sha256sum $m | cut -d' ' -f1)\"" \
        --replace-fail 'DEFAULT_SMALL_SIZE = 85979859' "DEFAULT_SMALL_SIZE = $(stat -c %s $m)"
    fi
    # Chunked models (on the device, StarPilot's committed QCOM models): common/file_chunker.py joins the chunks
    # into <model>.unchunked beside them and uses that file when its size and digest match. The tree is
    # read-only at runtime, so join them here.
    find $out -name '*.chunkmanifest' | while read -r m; do
      base=''${m%.chunkmanifest}
      cat $(ls "$base".chunk[0-9]*of[0-9]* | sort) > "$base.unchunked"
    done
    # Upstream shebangs (#!/usr/bin/env python3): the build platform interpreters were for the build only,
    # the runtime Python comes from PATH
    find $out -type f -perm -u+x | while read -r f; do
      if head -c 12 "$f" | grep -q '^#!/nix/store' && [ -f "$src/''${f#$out/}" ]; then
        sed -i "1s|.*|$(head -1 "$src/''${f#$out/}" | sed 's/[|&\]/\\&/g')|" "$f"
      fi
    done
    # Strip intermediate panda firmware .o/.elf debug objects on device builds: pandad only flashes
    # the signed .bin files, and DWARF sections in .elf/.o drag arm-none-eabi-gcc (~368 MiB) into closure.
    ${lib.optionalString device ''
      rm -rf $out/panda/board/board/obj $out/panda/board/body/board/obj $out/panda/board/crypto/board/obj
      find $out/panda/board/obj -name '*.elf' -delete 2>/dev/null || true
    ''}
    find $out -type f -exec remove-references-to ${
      lib.concatMapStringsSep " " (p: "-t ${p}") buildOnly
    } {} +
  '';
  disallowedReferences = buildOnly;
  # no strip or patchelf: keep the tree as scons made it
  dontFixup = true;
}
