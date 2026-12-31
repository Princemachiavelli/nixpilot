{
  pkgs,
  pkgsDevice,
  npPkgs,
  npPkgsDevice,
  lib,
  python,
  components,
  opPackages,
  nixpilotRev ? "unknown",
}:
let
  applyPatches =
    name: comp:
    pkgs.applyPatches {
      name = "${name}-src";
      inherit (comp) src patches;
      postPatch = comp.postPatch or "";
    };

  shortRev = src: lib.substring 0 8 (src.rev or "dirty");

  lfsManifest = lib.importJSON ./lfs.json;
  pythonTree = import ./python-tree.nix { inherit lib; };

  # Content-addressed GITVERSION & normalized __FILE__ patching for panda/SConscript
  patchPandaSConscript =
    {
      sconscript ? "SConscript",
      pandaDir ? ".",
      opendbcDir,
    }:
    ''
      panda_ver=$(python3 ${./panda_version.py} ${pandaDir} ${opendbcDir})
      substituteInPlace ${sconscript} \
        --replace-fail \
          'git = subprocess.check_output(["git", "rev-parse", "--short=8", "HEAD"], encoding='"'"'utf8'"'"').strip()' \
          "git = \"$panda_ver\"" \
        --replace-fail \
          'common_flags = []' \
          'common_flags = ["-fmacro-prefix-map=panda/board/=board/", "-fmacro-prefix-map=./board/=board/", f"-fmacro-prefix-map={opendbc.INCLUDE_PATH}/="]'
      # StarPilot also reads the repository root from git (for its upstream-sync.json)
      substituteInPlace ${sconscript} --replace-quiet \
        'Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], encoding='"'"'utf8'"'"').strip())' \
        'Path(".")'
    '';

in
{
  mkStack =
    psName: ps:
    {
      baseDevice ? null,
      basePatchset ? null,
    }:
    let
      comps = lib.filterAttrs (n: _: components ? ${n}) ps;
      # the Python packages of the tree: openpilot's (python-env.nix) and those that the fork adds
      withExtra = set: p: set p ++ ps.pythonPackages p;
      srcs = lib.mapAttrs (n: c: applyPatches "${n}-${psName}" c) comps;
      opendbc-src = srcs.opendbc;
      panda-src = srcs.panda;

      submodules = lib.filterAttrs (n: _: components.${n}.path != null) comps;
      forked = lib.attrNames (lib.filterAttrs (_: c: c.modified) submodules);
      repoName = n: lib.last (lib.splitString "/" components.${n}.repo);
      inherit (ps) fork;
      forkUrl = n: "https://github.com/${fork}/${repoName n}.git";

      # StarPilot's map service from the tree's mapd_repo (static linux-arm64, cgo)
      mapd = pkgsDevice.pkgsStatic.callPackage ../pkgs/mapd {
        src = srcs.openpilot;
        mode = "starpilot";
        inherit (comps.openpilot.src) rev;
      };
      # StarPilot's vendored runtime programs (frpc, hev-socks5-tunnel, hostapd, BlueALSA, PulseAudio) for the device
      bundles = npPkgsDevice.callPackage ../pkgs/starpilot/bundles.nix { src = srcs.openpilot; };

      # openpilot without submodules, .gitmodules points the changed submodules to the forks
      openpilot-tree = pkgs.runCommand "openpilot-tree-${psName}" { nativeBuildInputs = [ pkgs.git ]; } ''
        cp -r ${srcs.openpilot} $out
        chmod -R u+w $out
        ${lib.optionalString ps.vendored ''
          # a prebuilt branch (StarPilot): Nix builds every binary that scons builds. Not here: the vendored runtime
          # programs (galaxy/bin, soloist: `bundles`), the Qualcomm SNPE and DSP blobs (vision_models) and the GPU
          # raylib backend of the UI (ui/native/accelerated, built outside scons)
          rm -f $out/prebuilt $out/prebuilt.json
          find $out -name '*.so' -not -path '*/vision_models/*' -not -path '*/soloist/*' \
            -not -path '*/ui/native/accelerated/*' -delete
        ''}
        ${lib.optionalString ps.bundles ''
          # the committed runtime programs: the device build adds the Nix builds (bundles, openpilot-device)
          sp=$out/openpilot/starpilot
          rm -f $sp/galaxy/bin/*_linux_arm64 $sp/galaxy/bin/*.sha256
          rm -rf $sp/soloist/pulseaudio/{bin,lib,modules} $sp/soloist/bluealsa/{bin,lib}
        ''}
        ${lib.optionalString ps.mapd ''
          # the Nix build of the map service and its manifest in place of the committed ones; the runtime checks
          # (preflight) and the package script ask for the Go version of the committed build: the one of this build
          cp --remove-destination ${mapd}/provider/mapd ${mapd}/provider/manifest.json $out/openpilot/starpilot/maps/provider/
          for f in shadow_lifecycle operation_owner package_shadow; do
            substituteInPlace $out/openpilot/starpilot/maps/$f.py --replace-fail "'go1.25.1'" "'${mapd.goVersion}'"
          done
        ''}
        ${lib.optionalString (fork != null) (
          lib.concatMapStrings (n: ''
            git config -f $out/.gitmodules submodule.${components.${n}.submodule}.url ${forkUrl n}
          '') forked
        )}
      '';

      # Minimal 4-file Cap'n Proto schema tree for Rust consumers (`nixpilot-ui` / `nixpilot-cereal`).
      # Keyed solely on the 4 base `.capnp` files + any patches touching those files so editing
      # Python/C++/tinygrad/car-port code or recompiling QCOM models never invalidates `nixpilot-ui`.
      patchTouchesCapnp =
        targets: p:
        let
          text = builtins.readFile p;
        in
        lib.any (t: builtins.replaceStrings [ t ] [ "" ] text != text) targets;

      capnpOpenpilotTargets = [
        "openpilot/cereal/log.capnp"
        "openpilot/cereal/custom.capnp"
        "openpilot/cereal/deprecated.capnp"
      ];
      capnpOpendbcTargets = [
        "opendbc/car/car.capnp"
      ];
      capnpOpenpilotPatches = lib.filter (patchTouchesCapnp (
        capnpOpenpilotTargets ++ lib.optionals (!(comps ? opendbc)) [ "opendbc_repo/opendbc/car/car.capnp" ]
      )) comps.openpilot.patches;
      capnpOpendbcPatches = lib.optionals (comps ? opendbc) (
        lib.filter (patchTouchesCapnp capnpOpendbcTargets) comps.opendbc.patches
      );

      capnp-schemas =
        pkgs.runCommand "nixpilot-capnp-schemas"
          {
            nativeBuildInputs = [
              pkgs.buildPackages.python3
              pkgs.buildPackages.patch
            ];
          }
          ''
            mkdir -p $out/openpilot/cereal/include $out/opendbc_repo/opendbc/car
            cp ${
              builtins.path {
                path = "${comps.openpilot.src}/openpilot/cereal/include/c++.capnp";
                name = "cpp.capnp";
              }
            } $out/openpilot/cereal/include/c++.capnp
            cp ${
              builtins.path {
                path = "${comps.openpilot.src}/openpilot/cereal/log.capnp";
                name = "log.capnp";
              }
            } $out/openpilot/cereal/log.capnp
            cp ${
              builtins.path {
                path = "${comps.openpilot.src}/openpilot/cereal/custom.capnp";
                name = "custom.capnp";
              }
            } $out/openpilot/cereal/custom.capnp
            cp ${
              builtins.path {
                path = "${comps.openpilot.src}/openpilot/cereal/deprecated.capnp";
                name = "deprecated.capnp";
              }
            } $out/openpilot/cereal/deprecated.capnp
            cp ${
              builtins.path {
                path =
                  if comps ? opendbc then
                    "${comps.opendbc.src}/opendbc/car/car.capnp"
                  else
                    "${comps.openpilot.src}/opendbc_repo/opendbc/car/car.capnp";
                name = "car.capnp";
              }
            } $out/opendbc_repo/opendbc/car/car.capnp
            chmod -R u+w $out

            apply_capnp_patches() {
              local root="$1" targets="$2"
              shift 2
              [ "$#" -eq 0 ] && return 0
              python3 - "$root" "$targets" "$@" <<'PY'
            import pathlib, subprocess, sys
            root = pathlib.Path(sys.argv[1])
            targets = set(sys.argv[2].split(","))
            for patch_path in sys.argv[3:]:
              lines = pathlib.Path(patch_path).read_text().splitlines(keepends=True)
              has_git = any(l.startswith("diff --git ") for l in lines[:20])
              kept, keep = [], False
              for line in lines:
                if has_git and line.startswith("diff --git "):
                  parts = line.split()
                  keep = any(p[2:] in targets for p in parts[2:4] if p.startswith(("a/", "b/")))
                elif (not has_git) and line.startswith("--- "):
                  p = line.split()[1]
                  p = p[2:] if p.startswith("a/") else p
                  keep = p in targets
                if keep:
                  kept.append(line)
              if kept:
                subprocess.run(["patch", "--fuzz=0", "-p1", "-d", str(root)], input="".join(kept), text=True, check=True)
            PY
            }

            apply_capnp_patches "$out" "openpilot/cereal/log.capnp,openpilot/cereal/custom.capnp,openpilot/cereal/deprecated.capnp,opendbc_repo/opendbc/car/car.capnp" ${lib.escapeShellArgs capnpOpenpilotPatches}
            apply_capnp_patches "$out/opendbc_repo" "opendbc/car/car.capnp" ${lib.escapeShellArgs capnpOpendbcPatches}
          '';

      # openpilot with all submodules, the input for builds (passthru.src: unpatched flake input for eval-time reads)
      openpilot-src =
        pkgs.runCommand "openpilot-src-${psName}"
          {
            passthru = {
              src = comps.openpilot.src;
              capnpSchemas = capnp-schemas;
            };
          }
          ''
            cp -r ${openpilot-tree} $out
            chmod -R u+w $out
            ${lib.concatMapStrings (n: ''
              rm -rf $out/${components.${n}.path}
              cp -r ${srcs.${n}} $out/${components.${n}.path}
              chmod -R u+w $out/${components.${n}.path}
            '') (lib.attrNames submodules)}
            ${lib.concatMapStrings (s: ''
              rm -rf $out/${s.path}
              mkdir -p "$(dirname "$out/${s.path}")"
              cp -r ${s.src} $out/${s.path}
              chmod -R u+w $out/${s.path}
            '') (lib.attrValues ps.extraSubmodules)}
            if [ -d "$out/jetlink_repo/jetlink" ]; then
              ln -sfn jetlink_repo/jetlink "$out/jetlink"
            fi
          '';

      # Method (0) source tree for deploy.sh: bundles static aarch64 tailscaled + boot hook on all
      # patchsets (and static aarch64 nix when bootstrapNix = true), without polluting openpilot-src.
      deploy-tree = pkgs.runCommand "openpilot-deploy-tree-${psName}" { } ''
        cp -r ${openpilot-tree} $out
        chmod -R u+w $out
        mkdir -p $out/.nixpilot
        install -m 755 ${npPkgsDevice.tailscale-static}/bin/tailscaled $out/.nixpilot/tailscaled
        install -m 755 ${./deploy/bootstrap-tailscale.sh} $out/.nixpilot/bootstrap-tailscale.sh
        ${lib.optionalString ps.bootstrapNix ''
          install -m 755 ${pkgsDevice.pkgsStatic.nix}/bin/nix $out/.nixpilot/nix
          install -m 755 ${./deploy/bootstrap-nix.sh} $out/.nixpilot/bootstrap-nix.sh
        ''}
        cat > $out/launch_openpilot.sh <<'EOF'
        #!/usr/bin/env bash
        DIR="$(cd "$(dirname "''${BASH_SOURCE[0]}")" && pwd)"
        ${lib.optionalString ps.bootstrapNix ''"$DIR/.nixpilot/bootstrap-nix.sh" --from "$DIR/.nixpilot/nix" || true''}
        "$DIR/.nixpilot/bootstrap-tailscale.sh" --from "$DIR/.nixpilot/tailscaled" || true
        exec "$DIR/launch_chffrplus.sh"
        EOF
        chmod 755 $out/launch_openpilot.sh
        printf '%s\n' "scons:${psName} nixpilot=${nixpilotRev} openpilot=${shortRev comps.openpilot.src} opendbc=${shortRev ps.opendbc.src} panda=${shortRev ps.panda.src}" > $out/git_src_commit
      '';

      # Data for openpilot/deploy/deploy.sh
      manifest = pkgs.writeText "deploy-${psName}.json" (
        builtins.toJSON {
          patchset = psName;
          branch = psName;
          inherit (ps) vendored;
          openpilot = {
            tree = deploy-tree;
            rev = comps.openpilot.src.rev;
            upstream = "https://github.com/${comps.openpilot.repo}.git";
            fork = if fork == null then null else "github.com/${fork}/openpilot";
          };
          submodules = lib.optionals (!ps.vendored) (
            lib.mapAttrsToList (n: c: {
              name = n;
              inherit (components.${n}) submodule path;
              repoName = repoName n;
              rev = c.src.rev;
              inherit (c) modified;
              tree = if c.modified then srcs.${n} else null;
              upstream = "https://github.com/${c.repo}.git";
              fork = if c.modified && fork != null then "github.com/${fork}/${repoName n}" else null;
            }) submodules
            ++ lib.mapAttrsToList (n: s: {
              name = n;
              submodule = s.path;
              repoName = lib.last (lib.splitString "/" s.repo);
              inherit (s) path;
              rev = s.src.rev;
              modified = false;
              tree = null;
              upstream = "https://github.com/${s.repo}.git";
              fork = null;
            }) ps.extraSubmodules
          );
        }
      );

      # Copy opendbc to a writable dir, tests write build products next to the sources. PYTHONPATH: this opendbc
      # comes before the one of testPython
      opendbcTestWith =
        {
          testPython ? python,
        }:
        name: script:
        pkgs.stdenv.mkDerivation {
          name = "opendbc-${name}-${psName}";
          strictDeps = true;
          src = opendbc-src;
          nativeBuildInputs = [
            testPython
            pkgs.gcovr
            pkgs.cppcheck
          ];
          # libsafety is built with -O0 -Werror, fortify warns without optimization
          hardeningDisable = [ "fortify" ];
          dontConfigure = true;
          dontBuild = true;
          doCheck = true;
          checkPhase = ''
            runHook preCheck
            export PYTHONPATH=$PWD HOME=$TMPDIR
            ${script}
            runHook postCheck
          '';
          installPhase = "touch $out";
        };
      opendbcTest = opendbcTestWith { };
      # The Python packages of the sub-repos (python-packages.nix)
      pythonPackagesFor =
        python:
        import ./python-packages.nix {
          inherit lib python;
          sources =
            lib.genAttrs
              (lib.filter (n: comps ? ${n}) [
                "opendbc"
                "teleoprtc"
              ])
              (n: {
                src = srcs.${n};
                inherit ((lib.importTOML "${comps.${n}.src}/pyproject.toml").project) version;
              })
            // lib.optionalAttrs (ps.extraSubmodules ? jetlink) {
              jetlink = { inherit (ps.extraSubmodules.jetlink) src version; };
            };
        };
      devicePythonPackages = pythonPackagesFor npPkgsDevice.python312;
      openpilotArgs = {
        src = openpilot-src;
        inherit opPackages;
        # build.json (common/version.py): no .git in the tree, selfdrived and the UI read the version from it
        buildMetadata = {
          channel = psName;
          openpilot = {
            git_commit = comps.openpilot.src.rev or "unknown";
            git_origin =
              if fork == null then "https://github.com/${components.openpilot.repo}.git" else forkUrl "openpilot";
            git_commit_date = toString (comps.openpilot.src.lastModified or "unknown");
            build_style = "nix";
          };
        };
        # all LFS files except the big model for chestnut (comma's USB GPU), like upstream without INCLUDE_BIG_MODEL
        lfsFiles =
          lib.mapAttrs
            (
              path: f:
              let
                fetched = pkgs.fetchurl {
                  name = lib.strings.sanitizeDerivationName (baseNameOf path);
                  url = "https://huggingface.co/buckets/commaai/openpilot-lfs/resolve/sha256/${f.oid}";
                  sha256 = f.oid;
                };
              in
              {
                file =
                  if path == "openpilot/common/hardware/comma/updater" then
                    pkgs.runCommand "openpilot-updater-${lib.substring 0 8 f.oid}" { } ''
                      install -m 755 ${fetched} $out
                    ''
                  else
                    fetched;
                inherit (f) oid;
              }
            )
            (
              lib.filterAttrs (path: _: !lib.hasPrefix "openpilot/selfdrive/modeld/models/big_" path) lfsManifest
            );
      };
      # openpilot built on the PC, like a developer checkout after `scons`.
      # Models are not compiled: they are LFS pointers here and modeld skips them without libLLVM.
      openpilot-host =
        {
          minimal ? true,
        }:
        npPkgs.callPackage ./build.nix (
          openpilotArgs
          // {
            name = "openpilot-host-${psName}${lib.optionalString minimal "-minimal"}";
            armGcc = npPkgs.gcc-arm-embedded;
            inherit minimal;
            pythonPackages = pythonPackagesFor npPkgs.python312;
          }
        );
      # Environment for running openpilot from a host build tree on the PC: runPythonWith has the Python packages
      # and the tree, hostEnvVars the libraries that tinygrad loads. runPython also has ffmpeg and ffprobe
      # (comma-deps-ffmpeg).
      runPython = npPkgs.python312.withPackages (withExtra opPackages.all);
      runPythonWith =
        tree:
        pythonTree.withTree {
          python = runPython;
          inherit tree;
        };
      hostEnvVars = tree: {
        OPENPILOT_TREE = "${tree}";
        NIXPILOT_PATCHSET = psName;
        # tinygrad loads its libraries with these paths
        LLVM_PATH = "${pkgs.llvmPackages.libllvm.lib}/lib/libLLVM.so";
        LIBC_PATH = "${pkgs.stdenv.cc.libc}/lib/libc.so.6";
        M_PATH = "${pkgs.stdenv.cc.libc}/lib/libm.so.6";
        RT_PATH = "${pkgs.stdenv.cc.cc.lib}/lib/libgcc_s.so.1";
        # the NVIDIA driver of the host (NixOS)
        CUDA_PATH = "/run/opengl-driver/lib/libcuda.so";
      };
      hostEnv =
        tree:
        let
          v = hostEnvVars tree;
        in
        ''
          ${lib.concatStrings (
            lib.mapAttrsToList (k: x: "export ${k}=${x}\n") (removeAttrs v [ "CUDA_PATH" ])
          )}
          export CUDA_PATH=''${CUDA_PATH:-${v.CUDA_PATH}}
        '';
      openpilot-host-full = openpilot-host { minimal = false; };

      # Minimal opendbc subset for panda-fw: only opendbc/__init__.py (for INCLUDE_PATH) and
      # C safety headers (opendbc/**/*.h, excluding tests/), so Python car code, DBCs, and safety
      # unit tests never influence the compiled STM32H7 firmware.
      opendbc-safety = pkgs.runCommand "opendbc-safety-${psName}" { } ''
        mkdir -p $out/opendbc
        cp ${opendbc-src}/opendbc/__init__.py $out/opendbc/
        (
          cd ${opendbc-src}
          find opendbc -type f -name '*.h' ! -path '*/tests/*' | while IFS= read -r h; do
            install -Dm644 "$h" "$out/$h"
          done
        )
      '';

      # STM32H7 panda firmware with the safety code of this patchset's opendbc.
      # Signed with the public debug key and built with -DALLOW_DEBUG, like an on-device dev build.
      # arm-none-eabi-gcc from nixpkgs (newer than comma's 13.2.1, see TODO.md). The check runs panda's
      # tests/test_build.py: release has no debug features, only the bootstub writes flash.
      #
      # Content-addressed GITVERSION (panda_version.py) + normalized __FILE__ (-fmacro-prefix-map):
      # GITVERSION hashes only panda/SConscript + panda/board/** (excluding board/obj/) and
      # opendbc/safety/** (excluding tests/), omitting psName and non-safety opendbc files. Two builds
      # with identical C safety/firmware sources produce bit-for-bit identical panda_h7.bin.signed and
      # RSA-1024 signatures, so pandad.py's live Panda.up_to_date() signature check skips redundant
      # STM32H7 NOR Flash erase/program cycles without trusting closure-transition metadata.
      #
      # Future follow-up (see `unifyPandaSafety` in patchsets/default.nix):
      # Specialisations that patch opendbc/safety/ differently (e.g. base/sng/long) still flash when
      # switching between them. We could later unify opendbc/safety/ across those specialisations behind
      # runtime `safety_param` bitflags to eliminate inter-specialisation flashes too, but ONLY after
      # adding live cryptographic confirmation that the panda sees the expected `safety_param` bitflags
      # (e.g. have the panda emit a PCR-like measurement hash of `(memory, safety_param_bitflags)` and
      # verify it against a value statically calculated in the specialisation's `boot.json`/`build.json`).
      panda-fw = pkgs.clangStdenv.mkDerivation {
        name = "panda-fw-${psName}";
        strictDeps = true;
        src = panda-src;
        nativeBuildInputs = [
          npPkgs.python312.pkgs.scons
          npPkgs.gcc-arm-embedded
          pkgs.git
          pkgs.removeReferencesTo
          python
        ];
        disallowedReferences = [
          npPkgs.gcc-arm-embedded
        ]
        ++ (npPkgs.gcc-arm-embedded.passthru.unwrappedPaths or [ ]);

        postPatch = ''
          patchShebangs board/crypto/sign.py
          # No .git in the sandbox: derive GITVERSION strictly from panda + opendbc/safety C sources
          # so unrelated openpilot/car/DBC/profile changes keep the exact same firmware signature.
          ${patchPandaSConscript { opendbcDir = opendbc-safety; }}
        '';

        enableParallelBuilding = true;
        dontAddPrefix = true;
        # SConscript imports opendbc for the safety headers only
        preBuild = "export PYTHONPATH=${opendbc-safety}";

        doCheck = true;
        checkPhase = ''
          runHook preCheck
          # test_build.py copies the files of `git ls-files`. board/obj/.placeholder is tracked upstream but ignored.
          git init -q && git add -A && git add -f board/obj/.placeholder
          # StarPilot's test_build.py runs `python -m SCons` (the scons command finds its module itself)
          export PYTHONPATH=$PYTHONPATH:${npPkgs.python312.pkgs.scons}/${npPkgs.python312.sitePackages}
          python -m unittest -v tests/test_build.py
          runHook postCheck
        '';

        installPhase = ''
          runHook preInstall
          mkdir -p $out
          cp board/obj/*.bin board/obj/*.bin.signed board/obj/version $out/
          # the ELF files (with symbols) of each project, for the emulator (Renode) and debuggers;
          # scrub arm-none-eabi-gcc DWARF header paths so device closures don't pull ~400 MiB of host toolchain.
          for e in board/obj/*/*.elf; do install -Dm644 $e $out/elf/$(basename $(dirname $e))/$(basename $e); done
          find $out/elf -type f -exec remove-references-to ${
            lib.concatMapStringsSep " " (p: "-t ${p}") (
              [ npPkgs.gcc-arm-embedded ] ++ (npPkgs.gcc-arm-embedded.passthru.unwrappedPaths or [ ])
            )
          } {} +
          runHook postInstall
        '';
      };

      # Assemble a thin symlink overlay (~20 KB) over a compiled openpilot-device tree without duplicating
      # its ~370 MB binaries/sources. Directories whose children resolve realpath(__file__)/.resolve() or
      # traverse "../../../" from cwd (openpilot/common/basedir.py, openpilot/selfdrive/modeld/helpers.py,
      # openpilot/selfdrive/pandad, openpilot/system/loggerd, panda/python/constants.py) are materialized
      # as real directories/files so BASEDIR, MODELS_DIR, FW_PATH, and git_src_commit resolve to $out.
      mkDeviceOverlay =
        {
          name,
          base,
          overrideCar ? false,
          withModels ? false,
        }:
        let
          carCommitTag =
            if overrideCar then
              "opendbc=${opendbc-src} panda=${panda-fw}"
            else
              "opendbc=${shortRev ps.opendbc.src} panda=${shortRev ps.panda.src}";
        in
        pkgs.runCommand name
          {
            nativeBuildInputs = [ pkgs.python312 ];
            passthru = {
              capnpSchemas = capnp-schemas;
              pythonPackages = if overrideCar then lib.attrValues devicePythonPackages else base.pythonPackages;
            };
          }
          ''
            set -euo pipefail
            link_dir() {
              local src="$1" dst="$2"
              shift 2
              mkdir -p "$dst"
              shopt -s dotglob nullglob
              for p in "$src"/*; do
                local b
                b=$(basename "$p")
                local skip=0
                for ex in "$@"; do
                  if [ "$b" = "$ex" ]; then
                    skip=1
                    break
                  fi
                done
                if [ "$skip" -eq 0 ]; then
                  ln -s "$p" "$dst/$b"
                fi
              done
            }

            # Top-level tree
            link_dir ${base} $out openpilot build.json prebuilt git_src_commit \
              ${lib.optionalString overrideCar "opendbc_repo panda"}

            # Materialize real directories along BASEDIR, loggerd, pandad, and modeld paths
            link_dir ${base}/openpilot $out/openpilot __pycache__ common selfdrive system
            link_dir ${base}/openpilot/common $out/openpilot/common __pycache__ basedir.py
            cp ${base}/openpilot/common/basedir.py $out/openpilot/common/basedir.py

            link_dir ${base}/openpilot/system $out/openpilot/system __pycache__ loggerd
            link_dir ${base}/openpilot/system/loggerd $out/openpilot/system/loggerd __pycache__

            link_dir ${base}/openpilot/selfdrive $out/openpilot/selfdrive __pycache__ pandad \
              ${lib.optionalString withModels "modeld"}
            link_dir ${base}/openpilot/selfdrive/pandad $out/openpilot/selfdrive/pandad __pycache__

            ${lib.optionalString withModels ''
              link_dir ${base}/openpilot/selfdrive/modeld $out/openpilot/selfdrive/modeld __pycache__ helpers.py models
              cp ${base}/openpilot/selfdrive/modeld/helpers.py $out/openpilot/selfdrive/modeld/helpers.py
              link_dir ${base}/openpilot/selfdrive/modeld/models $out/openpilot/selfdrive/modeld/models
              for f in ${qcom-models}/*; do
                ln -sf "$f" $out/openpilot/selfdrive/modeld/models/
              done
              touch $out/prebuilt
              printf '%s\n' "nix:${psName} openpilot=${base} models=${qcom-models} ${carCommitTag}" > $out/git_src_commit
            ''}

            ${lib.optionalString overrideCar ''
              # Guard compile-time ABI headers shared between openpilot C++ and opendbc/panda
              cmp -s ${base}/opendbc_repo/opendbc/car/car.capnp ${opendbc-src}/opendbc/car/car.capnp \
                || { echo "ERROR: car.capnp differs from baseDevice; cannot share compiled openpilot-device"; exit 1; }
              cmp -s ${base}/panda/board/health.h ${panda-src}/board/health.h \
                || { echo "ERROR: panda/board/health.h differs from baseDevice; cannot share compiled openpilot-device"; exit 1; }
              cmp -s ${base}/panda/board/can.h ${panda-src}/board/can.h \
                || { echo "ERROR: panda/board/can.h differs from baseDevice; cannot share compiled openpilot-device"; exit 1; }

              # The Python package of this opendbc
              mkdir $out/opendbc_repo
              ln -s ${devicePythonPackages.opendbc}/${npPkgsDevice.python312.sitePackages}/opendbc $out/opendbc_repo/opendbc

              # Panda tree with variant's compiled STM32H7 firmware (~1.5 MB) and real constants.py
              link_dir ${panda-src} $out/panda board python
              link_dir ${panda-src}/board $out/panda/board obj
              ln -s ${panda-fw} $out/panda/board/obj
              link_dir ${panda-src}/python $out/panda/python __pycache__ constants.py
              cp ${panda-src}/python/constants.py $out/panda/python/constants.py
              for d in $out/panda $out/panda/board $out/panda/python; do
                python3 -m compileall -q -f -r 0 --invalidation-mode checked-hash "$d"
              done

              # Refresh build.json channel metadata for this variant
              python3 ${./build_metadata.py} $out ${lib.escapeShellArg (builtins.toJSON openpilotArgs.buildMetadata)}
              ${lib.optionalString (!withModels) ''
                printf '%s\n' "nix:${psName} openpilot=${base} ${carCommitTag}" > $out/git_src_commit
              ''}
            ''}

            # Pre-compile Python 3.12 bytecode (.pyc) for materialized overlay directories whose
            # __pycache__ was excluded above (e.g. openpilot/common/params.py, basedir.py).
            for d in $out/openpilot $out/openpilot/common $out/openpilot/system $out/openpilot/system/loggerd $out/openpilot/selfdrive $out/openpilot/selfdrive/pandad ${lib.optionalString withModels "$out/openpilot/selfdrive/modeld"}; do
              python3 -m compileall -q -f -r 0 --invalidation-mode checked-hash "$d"
            done

            ${lib.optionalString (!overrideCar) ''
              ln -s ${base}/build.json $out/build.json
            ''}
          '';

      # Verify that a car-variant patchset reusing baseDevice matches on all non-opendbc/panda components
      sharedCoreComps = [
        "openpilot"
        "msgq"
        "rednose"
        "teleoprtc"
        "tinygrad"
      ];
      canReuseBaseDevice =
        baseDevice != null
        && (
          assert lib.assertMsg (basePatchset != null) "baseDevice requires basePatchset";
          assert lib.assertMsg
            (
              builtins.all (
                c:
                ps.${c}.src.outPath == basePatchset.${c}.src.outPath
                && ps.${c}.patches == basePatchset.${c}.patches
                && (ps.${c}.postPatch or "") == (basePatchset.${c}.postPatch or "")
              ) sharedCoreComps
              && ps.extraSubmodules == basePatchset.extraSubmodules
              && ps.vendored == basePatchset.vendored
              && ps.bundles == basePatchset.bundles
              && ps.mapd == basePatchset.mapd
              && ps.deviceKernel == basePatchset.deviceKernel
              && ps.osCamera == basePatchset.osCamera
            )
            "patchset ${psName} diverges from baseDevicePatchset outside opendbc/panda; cannot share openpilot-device";
          true
        );

      deviceKernelHeaders =
        {
          agnos = npPkgsDevice.agnosKernelHeaders;
          vamos = npPkgsDevice.vamosKernelHeaders;
          agnos-mainline = npPkgsDevice.agnosMainlineKernelHeaders;
        }
        .${ps.deviceKernel};

      # Standalone pruned tinygrad_repo for device builds: strips unused desktop GPU autogen
      # (NVIDIA/AMD/Apple/Mesa/MLX5), tests, docs, examples, and slopkernels (~47 MiB -> ~4 MiB),
      # pre-compiles .pyc once, and stays content-addressed independently of openpilot patches
      # so Python/C++ edits cost 0 bytes for tinygrad on incremental deploys.
      tinygrad-device =
        if !(ps.vendored or false) && (srcs ? tinygrad) then
          pkgs.runCommand "openpilot-tinygrad-device-${shortRev comps.tinygrad.src}"
            { nativeBuildInputs = [ (pkgs.python312.withPackages (p: [ p.numpy ])) ]; }
            ''
              cp -r ${srcs.tinygrad} $out
              chmod -R u+w $out
              rm -rf $out/extra $out/test $out/docs $out/slopkernels
              # Keep examples/openpilot (modeld/helpers.py & jetlink/openpilot/warp.py import
              # tinygrad_repo.examples.openpilot.helpers)
              if [ -d "$out/examples" ]; then
                find "$out/examples" -mindepth 1 -maxdepth 1 ! -name openpilot -exec rm -rf {} +
              fi
              if [ -d "$out/tinygrad/runtime/autogen" ]; then
                (
                  cd "$out/tinygrad/runtime/autogen"
                  # Keep kgsl, msm_drm, adreno, qcom_dsp, mesa (ops_qcom & renderer/nir),
                  # io_uring (ops_disk), pci/vfio/libusb (ops_cpu -> runtime/support/system), libc, llvm, opencl.
                  rm -rf am amd nv_regs \
                    nv.py nv_*.py nvjitlink.py nvrtc.py nvme.py \
                    cuda.py hip.py hsa.py kfd.py \
                    amd_gpu.py amdgpu_*.py comgr.py comgr_*.py rocprof.py sqtt.py \
                    mlx5.py metal.py iokit.py corefoundation.py webgpu.py \
                    bnxt.py avcodec.py \
                    ggml_common.py libclang.py
                )
                # Disable runtime network-fetching autogen regeneration on device:
                # an empty __init__.py lets Python import kept submodules directly and
                # fail fast with ImportError for pruned desktop-GPU bindings.
                : > "$out/tinygrad/runtime/autogen/__init__.py"
              fi
              python3 -m compileall -q -f -j "$NIX_BUILD_CORES" --invalidation-mode checked-hash -x '/tests?/' "$out" || true
              # Guard: verify every tinygrad runtime & modeld import succeeds 100% offline
              test -f "$out/examples/openpilot/helpers.py"
              PYTHONPATH="$out" DEV=CPU python3 - <<'PY'
              import tinygrad
              from tinygrad import Context, Tensor, TinyJit
              from tinygrad.device import Allocator, Buffer, BufferSpec, BufferStorage, Device
              from tinygrad.dtype import DType, dtypes
              from tinygrad.engine.realize import run_linear
              from tinygrad.helpers import PARALLEL, round_up
              from tinygrad.uop.ops import UOp
              from tinygrad.nn.onnx import OnnxPBParser
              from tinygrad.runtime import ops_cpu, ops_disk, ops_qcom
              from tinygrad.runtime.autogen import msm_drm, kgsl, mesa, libc, io_uring
              from examples.openpilot.helpers import load_artifact, retarget
              assert Device["CPU"] is not None
              PY
            ''
        else
          null;

      # openpilot for the comma device (comma_arm64), cross-compiled. Without the models (step 4).
      # When baseDevicePatchset is set (car/safety-only variants), reuse the base openpilot-device
      # tree via a thin overlay swapping only opendbc_repo + panda/board/obj (~8.8 MB vs ~371 MB).
      openpilot-device =
        if canReuseBaseDevice then
          mkDeviceOverlay {
            name = "openpilot-device-${psName}";
            base = baseDevice;
            overrideCar = true;
          }
        else
          (npPkgsDevice.callPackage ./build.nix (
            openpilotArgs
            // {
              name = "openpilot-device-${psName}";
              device = true;
              armGcc = npPkgs.gcc-arm-embedded;
              buildPlatformBuild = openpilot-host { };
              agnosKernelHeaders = deviceKernelHeaders;
              mainlineKernel = ps.deviceKernel != "agnos";
              deviceTinygrad = tinygrad-device;
              pythonPackages = devicePythonPackages;
            }
          )).overrideAttrs
            (
              o:
              {
                passthru = (o.passthru or { }) // {
                  capnpSchemas = capnp-schemas;
                };
              }
              // lib.optionalAttrs ps.bundles {
                # StarPilot's runtime programs, built by Nix (bundles.nix); frpc_asset.py starts only the file with its digest
                postInstall = o.postInstall + ''
                  sp=$out/openpilot/starpilot
                  cp -r --no-preserve=mode ${bundles}/galaxy ${bundles}/soloist $sp/
                  chmod 755 $sp/galaxy/bin/*_linux_arm64 $sp/soloist/bluealsa/bin/* $sp/soloist/bluealsa/lib/*
                  substituteInPlace $sp/galaxy/frpc_asset.py \
                    --replace-fail 'FRPC_BINARY_SHA256 = "3cac9073e39f5c3044b291dcb9f96b4d4af4788db95ad763872dde4eb0a2f25b"' \
                      "FRPC_BINARY_SHA256 = \"$(< ${bundles}/frpc-sha256)\"" \
                    --replace-fail 'FRPC_VERSION = "0.67.0"' "FRPC_VERSION = \"$(< ${bundles}/frpc-version)\""
                '';
              }
            );

      # Shared QCOM:IR3 tinygrad model artifacts (cross-compiled natively on x86_64-linux via QCOM_OFFLINE).
      # Keyed solely on the ONNX files, tinygrad_repo, kernel GPU ioctl ABI (KGSL vs MSM), and the
      # camera/NV12 metadata files so all patchsets sharing those inputs evaluate to one cached store path.
      # Requires modern safetensors-based tinygrad (excludes legacy .pkl forks like sunnypilot until they
      # rebase onto upstream's safetensors modeld).
      hasQcomModels =
        !(ps.vendored or false)
        && !(builtins.pathExists "${comps.tinygrad.src}/examples/openpilot/load_pickle.py")
        && lfsManifest ? "openpilot/selfdrive/modeld/models/driving_supercombo.onnx"
        && lfsManifest ? "openpilot/selfdrive/modeld/models/dmonitoring_model.onnx";

      isMsmModels = ps.deviceKernel != "agnos";
      # Patchsets with unpatched upstream tinygrad (upstream, mainline, mainline-camss) apply the
      # build-time-only offline cross-compile patch here without altering runtime openpilot-src.
      qcomTinygradSrc =
        if comps.tinygrad.patches == [ ] then
          pkgs.applyPatches {
            name = "tinygrad-qcom-offline-src";
            inherit (comps.tinygrad) src;
            patches = [ ./tinygrad-qcom-offline-cross.patch ];
          }
        else
          pkgs.applyPatches {
            name = "tinygrad-qcom-src";
            inherit (comps.tinygrad) src patches;
          };

      qcom-models =
        if hasQcomModels then
          import ./qcom-models.nix (
            {
              inherit pkgs npPkgs;
              tinygradSrc = qcomTinygradSrc;
              drivingOnnxOid = lfsManifest."openpilot/selfdrive/modeld/models/driving_supercombo.onnx".oid;
              dmonitoringOnnxOid = lfsManifest."openpilot/selfdrive/modeld/models/dmonitoring_model.onnx".oid;
              cameraPy = builtins.path {
                path = "${comps.openpilot.src}/openpilot/common/transformations/camera.py";
                name = "camera.py";
              };
              modelPy = builtins.path {
                path = "${comps.openpilot.src}/openpilot/common/transformations/model.py";
                name = "model.py";
              };
              nv12InfoPy = builtins.path {
                path = "${comps.openpilot.src}/openpilot/system/camerad/cameras/nv12_info.py";
                name = "nv12_info.py";
              };
            }
            // lib.optionalAttrs isMsmModels {
              kernelInterface = "MSM";
            }
          )
        else
          null;

      openpilot-device-with-models =
        if hasQcomModels then
          mkDeviceOverlay {
            name = "openpilot-device-with-models-${psName}";
            base = if canReuseBaseDevice then baseDevice else openpilot-device;
            overrideCar = canReuseBaseDevice;
            withModels = true;
          }
        else
          openpilot-device;

      nixBranchArgs = {
        name = psName;
        tree = openpilot-device;
        python = npPkgsDevice.python312.withPackages (withExtra opPackages.run);
        nix = pkgsDevice.pkgsStatic.nix;
        tailscale = npPkgsDevice.tailscale-static;
        inherit nixpilotRev;
        cache =
          ps.nixCache
            or (if fork != null then "https://${lib.toLower fork}.cachix.org" else "file:///data/nix-cache");
        publicKey = ps.nixCachePublicKey or null;
        # tinygrad loads libc with ctypes: the Nix one (the Ubuntu glibc of AGNOS does not fit the Nix programs)
        env = {
          LIBC_PATH = "${pkgsDevice.stdenv.cc.libc}/lib/libc.so.6";
          M_PATH = "${pkgsDevice.stdenv.cc.libc}/lib/libm.so.6";
          RT_PATH = "${pkgsDevice.stdenv.cc.cc.lib}/lib/libgcc_s.so.1";
        };
      };
    in
    {
      name = psName;
      inherit
        opendbc-src
        panda-src
        openpilot-tree
        openpilot-src
        capnp-schemas
        ;
    }
    // lib.optionalAttrs ps.bundles {
      inherit bundles;
      # StarPilot's own checks of the Nix-built runtime programs on the device tree, and the ABI of the PulseAudio
      # client libraries for Soloist (pkgs/starpilot/bundles_preflight.py)
      bundles-preflight =
        pkgs.runCommand "bundles-preflight-${psName}"
          {
            nativeBuildInputs = [ (pkgs.python312.withPackages (p: [ p.pyelftools ])) ];
          }
          ''
            python3 -I ${../pkgs/starpilot/bundles_preflight.py} ${openpilot-device} | tee $out
          '';
    }
    // lib.optionalAttrs ps.mapd {
      inherit mapd;
      # StarPilot's launch check of the map service (preflight) on the tree: it starts the Nix build of mapd
      mapd-preflight =
        pkgs.runCommand "mapd-preflight-${psName}" { nativeBuildInputs = [ pkgs.python3 ]; }
          ''
            python3 -I ${../pkgs/starpilot/mapd_preflight.py} ${openpilot-tree} | tee $out
          '';
    }
    // lib.optionalAttrs hasQcomModels {
      inherit
        qcom-models
        openpilot-device-with-models
        ;
      nix-branch-with-models = pkgs.callPackage ./deploy/nix-branch (
        nixBranchArgs // { tree = openpilot-device-with-models; }
      );
    }
    // {

      inherit openpilot-host;
      # for tests/sim-container: the PC tree with the UI, its Python and environment
      inherit
        runPython
        runPythonWith
        hostEnvVars
        openpilot-host-full
        ;

      inherit openpilot-device;

      # nix run .#model-runner-<ps> [-- --help]: compile the models for a tinygrad device (default CUDA:PTX, needs
      # only the NVIDIA driver) and compare them with the CPU models of the host build. Not a check: the
      # build sandbox has no GPU.
      model-runner = pkgs.writeShellApplication {
        name = "model-runner-${psName}";
        # tinygrad compiles the CPU parts of the JIT with clang as freestanding ELF (--target ...-elf, no libc).
        # The same clang as the builds, unwrapped: the Nix wrapper adds flags for the host target.
        runtimeInputs = [
          (runPythonWith (openpilot-host { }))
          pkgs.clangStdenv.cc.cc
        ];
        text = hostEnv (openpilot-host { }) + ''
          exec python ${./tools/model_runner.py} "$@"
        '';
      };

      # nix run .#ui-replay-<ps> [-- --web] [-- <replay options>]: replay a route (default: the demo route) in the
      # openpilot UI, with the camera streams (watch3). --web: a virtual display as a web page, for a headless
      # host. See openpilot/tools/ui_replay.sh.
      ui-replay =
        let
          tree = openpilot-host-full;
        in
        pkgs.writeShellApplication {
          name = "ui-replay-${psName}";
          runtimeInputs = [
            (runPythonWith tree)
            pkgs.clangStdenv.cc.cc
          ]
          ++ (with pkgs; [
            xvfb
            x11vnc
            novnc
            xdotool
          ]);
          text = hostEnv tree + ''
            export MODEL_RUNNER=${./tools/model_runner.py}
            exec bash ${./tools/ui_replay.sh} "$@"
          '';
        };

      # The Nix build as an installable branch for stock AGNOS (openpilot/deploy/nix-branch): the device tree, the
      # device Python, a static nix. The device copies the runtime closure from nixCache (default: the fork's Cachix cache).
      nix-branch = pkgs.callPackage ./deploy/nix-branch nixBranchArgs;
      # The device branch with the binary cache on the data partition, for the stock AGNOS VM (tests/device-vm/stock-install.nix)
      nix-branch-vm = pkgs.callPackage ./deploy/nix-branch (
        nixBranchArgs // { cache = "file:///data/nix-cache"; }
      );
      # The same branch from the PC tree, installed on an Ubuntu 24.04 root without /nix (openpilot/deploy/nix-branch/test.nix)
      nix-branch-test = pkgs.callPackage ./deploy/nix-branch/test.nix {
        branch = pkgs.callPackage ./deploy/nix-branch {
          name = "${psName}-pc";
          tree = openpilot-host { };
          python = runPython;
          nix = pkgs.pkgsStatic.nix;
          cache = "file:///data/nix-cache";
          env = removeAttrs (hostEnvVars (openpilot-host { })) [
            "OPENPILOT_TREE"
            "NIXPILOT_PATCHSET"
          ];
        };
      };

      deploy = pkgs.writeShellApplication {
        name = "deploy-${psName}";
        runtimeInputs = [
          pkgs.git
          pkgs.jq
          pkgs.openssh
          pkgs.coreutils
          pkgs.cachix
          pkgs.gh
          pkgs.nix
        ];
        text = ''exec bash ${./deploy/deploy.sh} ${manifest} "$@"'';
      };

      deploy-manifest = manifest;

      # Panda safety unit tests for all brands (libsafety is built with -DALLOW_DEBUG).
      # Same gates as opendbc/safety/tests/test.sh: a UBSan run, then a coverage run with 100% line and branch coverage.
      # StarPilot's safety tests import openpilot (its opendbc is a submodule of it, msgq built) and pytest: the
      # Python of openpilot and the host build after this opendbc
      opendbc-safety-tests =
        opendbcTestWith
          {
            testPython = (runPythonWith (openpilot-host { })).override (o: {
              extraLibs = o.extraLibs ++ [ npPkgs.python312.pkgs.pytest ];
            });
          }
          "safety-tests"
          ''
            # the patchset's own script: its tests and coverage rules (StarPilot: line coverage, and the BluePilot
            # lateral library in its own run). Not its setup.sh, which makes a uv environment
            substituteInPlace opendbc/safety/tests/test.sh --replace-fail "source ../../../setup.sh" ":"
            # StarPilot (UPSTREAM.md): gcovr takes an absolute filter as a regex of the real path, "tests/../.." matches no
            # file. Its 100% line gate holds with the test patch of patchsets/starpilot/opendbc
            substituteInPlace opendbc/safety/tests/test.sh --replace-quiet \
              '-f $DIR/../../bluepilot_lateral/safety/' '-f $(realpath $DIR/../../bluepilot_lateral/safety)/'
            bash opendbc/safety/tests/test.sh
          '';

      # MISRA C:2012 check of the safety code, same cppcheck options as opendbc/safety/tests/misra/test_misra.sh
      opendbc-misra = opendbcTest "misra" ''
        report=$(cppcheck --inline-suppr -I . -I "$(cc -print-file-name=include)" \
          --suppress=missingIncludeSystem --suppress='*:*include/*' \
          --suppressions-list=opendbc/safety/tests/misra/suppressions.txt \
          --error-exitcode=2 --check-level=exhaustive --safety --platform=arm32-wchar_t4 \
          -D__GNUC__=9 '-D__has_include_next(x)=0' '-D__has_feature(x)=0' '-D__building_module(x)=0' \
          '-D__has_extension(x)=0' '-D__has_builtin(x)=0' '-D__has_attribute(x)=0' \
          --std=c11 --enable=all --enable=unusedFunction --addon=misra \
          opendbc/safety/tests/misra/main.c 2>&1) || { echo "$report"; exit 1; }
        echo "$report"
        # cppcheck does not set the exit code for all MISRA findings
        if echo "$report" | grep -q -e "misra violation" -e "error" -e "style: "; then
          echo "MISRA violations found"
          exit 1
        fi
      '';

      # Car port tests that do not need network access (brand-agnostic: runs every brand's test_<brand>.py)
      opendbc-car-tests = opendbcTest "car-tests" ''
        brand_tests=()
        for d in opendbc/car/*/; do
          brand=$(basename "$d")
          if [ -f "''${d}tests/test_''${brand}.py" ]; then
            brand_tests+=("opendbc.car.''${brand}.tests.test_''${brand}")
          fi
        done
        python -m unittest -v \
          "''${brand_tests[@]}" \
          opendbc.car.tests.test_car_interfaces \
          opendbc.car.tests.test_fw_fingerprint \
          opendbc.car.tests.test_can_fingerprint \
          opendbc.car.tests.test_platform_configs \
          opendbc.car.tests.test_lateral_limits \
          opendbc.car.tests.test_vehicle_model \
          opendbc.car.tests.test_docs
      '';

      inherit panda-fw;
    };
}
