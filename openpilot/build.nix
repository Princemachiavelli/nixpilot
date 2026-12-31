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
  # arm-none-eabi-gcc for the panda firmware (passed from nixpilotPkgs scope)
  armGcc ? buildPackages.gcc-arm-embedded,
  # Optional standalone pruned tinygrad_repo derivation (symlinked on device builds so tinygrad
  # stays out of openpilot-device deltas when editing openpilot Python/C++ sources).
  deviceTinygrad ? null,
  # Python packages of the sub-repos (python-packages.nix), for the environment that runs the tree. A device tree
  # links to them.
  pythonPackages ? { },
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
  passthru.pythonPackages = lib.attrValues pythonPackages;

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

    # Hydrate Git LFS pointer files while preserving fork-customized assets:
    # - On device builds (`device = true`), skip raw *.onnx models (74 MiB): precompiled QCOM:IR3
    #   safetensors from qcom-models are used at runtime (and qcom-models fetches ONNX independently).
    # - Symlink all other LFS assets (fonts, icons, updater) directly to their immutable fixed-output
    #   Nix store paths so they stay in the closure, deduplicate, and cost 0 bytes on incremental deploys.
    while IFS=$'\t' read -r relpath oid srcfile; do
      [ -n "$relpath" ] || continue
      ${lib.optionalString device ''
        case "$relpath" in
          *.onnx)
            rm -f "$relpath"
            continue
            ;;
        esac
      ''}
      if [ ! -e "$relpath" ]; then
        mkdir -p "$(dirname "$relpath")"
        ln -sfn "$srcfile" "$relpath"
      elif head -n 1 "$relpath" 2>/dev/null | grep -qx 'version https://git-lfs.github.com/spec/v1' \
        && { [ -z "$oid" ] || grep -qx "oid sha256:$oid" "$relpath"; }; then
        if [ -x "$relpath" ] && [ ! -x "$srcfile" ]; then
          mode=$(stat -c %a "$relpath")
          cp --remove-destination "$srcfile" "$relpath"
          chmod "$mode" "$relpath"
        else
          ln -sfn "$srcfile" "$relpath"
        fi
      fi
    done < ${
      buildPackages.writeText "openpilot-lfs-manifest.tsv" (
        lib.concatStrings (
          lib.mapAttrsToList (
            path: entry:
            let
              file = entry.file or entry;
              oid = entry.oid or "";
            in
            "${path}\t${oid}\t${file}\n"
          ) lfsFiles
        )
      )
    }
    # Patch SCons & build scripts for hermetic native/cross Nix builds (openpilot/patch-scons-nix.sh)
    NIX_DEVICE=${if device then "1" else "0"} \
    NIX_COMMA_HARDWARE=${if device then "True" else "False"} \
    NIX_ARCH=${lib.escapeShellArg stdenv.hostPlatform.uname.processor} \
    NIX_NUMPY_INCLUDE=${lib.escapeShellArg "${python312.pkgs.numpy}/${sitePackages}/numpy/_core/include"} \
    NIX_MSGQ_ION_EXPR=${
      lib.escapeShellArg (if mainlineKernel then "False" else ''arch == "comma_arm64"'')
    } \
    NIX_MSGQ_DMABUF_EXPR=${
      lib.escapeShellArg (if mainlineKernel then ''arch == "comma_arm64"'' else "False")
    } \
    NIX_PANDA_VERSION_PY=${./panda_version.py} \
    NIX_CAN_EXECUTE=${if canExecute then "1" else "0"} \
    NIX_BUILD_PLATFORM_BUILD=${
      lib.escapeShellArg (if buildPlatformBuild != null then toString buildPlatformBuild else "")
    } \
      source ${./patch-scons-nix.sh}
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
    cp -a . $out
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
    find $out -name '*.chunkmanifest' | while IFS= read -r m; do
      base=''${m%.chunkmanifest}
      mapfile -t chunks < <(printf '%s\n' "$base".chunk[0-9]*of[0-9]* | sort -V)
      cat "''${chunks[@]}" > "$base.unchunked"
    done
    # Upstream shebangs (#!/usr/bin/env python3): the build platform interpreters were for the build only,
    # the runtime Python comes from PATH
    find $out -type f -perm -u+x | while read -r f; do
      if head -c 12 "$f" | grep -q '^#!/nix/store' && [ -f "$src/''${f#$out/}" ]; then
        sed -i "1s|.*|$(head -1 "$src/''${f#$out/}" | sed 's/[|&\]/\\&/g')|" "$f"
      fi
    done
    ${lib.optionalString device (
      lib.concatStrings (
        lib.mapAttrsToList (n: p: ''
          rm -rf $out/${n}_repo
          mkdir $out/${n}_repo
          ln -s ${p}/${sitePackages}/${n} $out/${n}_repo/${n}
        '') pythonPackages
      )
    )}
    # Pre-compile deterministic hash-checked Python 3.12 bytecode (.pyc) for fast cold boot on the
    # read-only /nix/store (checked-hash survives Nix's epoch-1 mtime reset and stays safe with overlays).
    # python-bytecode-check (flake/checks.nix) finds a module without it.
    ${lib.optionalString (device && deviceTinygrad != null) ''
      rm -rf $out/tinygrad_repo
      ln -s ${deviceTinygrad} $out/tinygrad_repo
    ''}
    for d in $out/openpilot $out/msgq_repo $out/opendbc_repo $out/rednose_repo $out/teleoprtc_repo $out/panda; do
      if [ -d "$d" ]; then
        python3 -m compileall -q -f -j "$NIX_BUILD_CORES" --invalidation-mode checked-hash -x '/tests?/' "$d"
      fi
    done
    for d in ${
      lib.optionalString (!(device && deviceTinygrad != null)) "$out/tinygrad_repo"
    } $out/jetlink_repo; do
      if [ -d "$d" ]; then
        python3 -m compileall -q -f -j "$NIX_BUILD_CORES" --invalidation-mode checked-hash -x '/tests?/' "$d" || true
      fi
    done
    # Strip intermediate build artifacts, build-only C/C++ sources/headers, PC tools, and DWARF debug info
    # on device builds (keeping *.capnp and panda/board/{health,can}.h for runtime & overlay ABI guards):
    ${lib.optionalString device ''
      rm -rf $out/panda/board/board/obj $out/panda/board/body/board/obj $out/panda/board/crypto/board/obj
      find $out/panda/board/obj -name '*.elf' -delete 2>/dev/null || true
      find $out -type f \( -name '*.o' -o -name '*.os' -o -name '*.a' \) -delete
      find $out -type f \( -name '*.c' -o -name '*.cc' -o -name '*.cpp' -o -name '*.h' -o -name '*.hpp' -o -name '*.pyx' -o -name '*.pxd' \) \
        ! -path "$out/panda/board/health.h" ! -path "$out/panda/board/can.h" ! -path "$out/opendbc_repo/opendbc/safety/can.h" ! -path "$out/openpilot/common/version.h" -delete
      rm -f $out/compile_commands.json
      # Keep openpilot/tools/lib/helpers.py (RE patterns imported at runtime by athenad.py);
      # strip all other PC-only tools and docs from the device closure.
      if [ -d $out/openpilot/tools ]; then
        find $out/openpilot/tools -mindepth 1 \
          ! -path "$out/openpilot/tools/__init__.py" \
          ! -path "$out/openpilot/tools/__pycache__" \
          ! -path "$out/openpilot/tools/__pycache__/__init__.*" \
          ! -path "$out/openpilot/tools/lib" \
          ! -path "$out/openpilot/tools/lib/__init__.py" \
          ! -path "$out/openpilot/tools/lib/helpers.py" \
          ! -path "$out/openpilot/tools/lib/__pycache__" \
          ! -path "$out/openpilot/tools/lib/__pycache__/__init__.*" \
          ! -path "$out/openpilot/tools/lib/__pycache__/helpers.*" \
          -delete
      fi
      rm -rf $out/docs
      ${lib.optionalString (deviceTinygrad == null) ''
        rm -rf $out/tinygrad_repo/extra $out/tinygrad_repo/examples $out/tinygrad_repo/test $out/tinygrad_repo/docs $out/tinygrad_repo/slopkernels
      ''}
      find $out -type f \( -name '*.so' -o -name '*.so.*' \) \
        -exec ${stdenv.cc.bintools.targetPrefix}strip --strip-unneeded {} +
      find $out -type f -perm -u+x -exec sh -c '
        elf=$(printf "\177ELF")
        for f do
          if [ "$(head -c 4 "$f" 2>/dev/null)" = "$elf" ]; then
            ${stdenv.cc.bintools.targetPrefix}strip --strip-debug "$f" 2>/dev/null || true
          fi
        done
      ' _ {} +
    ''}
    find $out -type f -exec remove-references-to ${
      lib.concatMapStringsSep " " (p: "-t ${p}") buildOnly
    } {} +
  '';
  disallowedReferences = buildOnly;
  # no strip or patchelf: keep the tree as scons made it
  dontFixup = true;
}
