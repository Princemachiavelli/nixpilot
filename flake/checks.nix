# Sandboxed `nix flake check` gate (formatting check is added automatically by flake/formatting.nix).
{ inputs, lib, ... }:
let
  compat = import ../os/modules/compat.nix;
  pythonTree = import ../openpilot/python-tree.nix { inherit lib; };
in
{
  perSystem =
    {
      pkgs,
      pkgsDevice,
      npPkgs,
      npPkgsDevice,
      python,
      opPackages,
      stackLib,
      vehicles,
      patchsets,
      stacks,
      osFor,
      nixosFor,
      nixosWithModelsFor,
      pandaRenodeTest,
      flatten,
      ...
    }:
    let
      upstreamOs = osFor.upstream;
      upstreamDev = stacks.upstream.openpilot-device;

      # Private internal stack for testing subaru-gen2-long opendbc/safety/panda-fw without exposing
      # standalone package/app/VM flake outputs (profiles live as NixOS specialisations on nixpilot).
      ascentLongStack =
        let
          basePs = patchsets.nixpilot;
          psLong = basePs // {
            opendbc = basePs.opendbc // {
              src = inputs.nixpilot-opendbc-gen2-long;
            };
          };
        in
        stackLib.mkStack "subaru-gen2-long" psLong { };

      # Evaluation check that an invalid nixpilot.{kernel,camera,device} combination triggers a NixOS assertion
      mkInvalidCompatCheck =
        name: overrides: expectedSubstr:
        let
          sys = upstreamOs.nixosWith upstreamDev [ { nixpilot = overrides; } ];
          failed = map (a: a.message) (lib.filter (a: !a.assertion) sys.config.assertions);
          matched = lib.any (m: lib.hasInfix expectedSubstr m) failed;
        in
        pkgs.runCommand "compat-invalid-${name}" { } (
          if failed == [ ] then
            ''
              echo "FAIL: expected assertion failure for ${name}, but all assertions passed" >&2
              exit 1
            ''
          else if !matched then
            ''
              echo "FAIL: assertion messages did not contain ${lib.escapeShellArg expectedSubstr}:" >&2
              printf '  %s\n' ${lib.escapeShellArgs failed} >&2
              exit 1
            ''
          else
            ''
              printf '%s\n' ${lib.escapeShellArgs failed} > $out
            ''
        );

      invalidCompatChecks = {
        compat-invalid-agnos-mainline-spectra = mkInvalidCompatCheck "agnos-mainline-spectra" {
          kernel = "agnos-mainline";
          camera = "spectra";
        } "not supported by nixpilot.kernel = \"agnos-mainline\"";
        compat-invalid-vamos-camss-pix = mkInvalidCompatCheck "vamos-camss-pix" {
          kernel = "vamos";
          camera = "camss-pix";
        } "not supported by nixpilot.kernel = \"vamos\"";
        compat-invalid-agnos-none = mkInvalidCompatCheck "agnos-none" {
          kernel = "agnos";
          camera = "none";
        } "not supported by nixpilot.kernel = \"agnos\"";
        compat-invalid-agnos-mainline-tizi = mkInvalidCompatCheck "agnos-mainline-tizi" {
          kernel = "agnos-mainline";
          device = "tizi";
        } "nixpilot.device = \"tizi\" is not supported by nixpilot.kernel = \"agnos-mainline\"";
      };

      # An option that needs a change in the openpilot source must fail on a source without it
      capabilityCheck =
        let
          failedFor =
            module:
            map (a: a.message) (
              lib.filter (a: !a.assertion) (upstreamOs.nixosWith upstreamDev [ module ]).config.assertions
            );
          cases = {
            agnos-mainline = {
              nixpilot.kernel = "agnos-mainline";
            };
            vamos = {
              nixpilot.kernel = "vamos";
            };
            external-ui = {
              nixpilot.rustUi.enable = true;
            };
            low-latency-controls = {
              nixpilot.lowLatency.fusedControls = true;
            };
            jetlink = {
              nixpilot.jetlink.enable = true;
            };
          };
        in
        assert failedFor { } == [ ];
        assert
          failedFor {
            nixpilot.kernel = "agnos-mainline";
            nixpilot.allowUnsupportedKernel = true;
          } == [ ];
        assert lib.all (c: lib.any (lib.hasInfix "\"${c}\"") (failedFor cases.${c})) (lib.attrNames cases);
        pkgs.runCommand "openpilot-capability-check" { } "touch $out";

      # Boot image check for every valid (kernel, device) pair in os/modules/compat.nix:
      # verifies Android boot header, signature trailer, cmdline, kernel format, and exact appended DTBs.
      kernelPkgFor = {
        agnos = npPkgsDevice.agnosKernel;
        vamos = npPkgsDevice.vamosKernel;
        agnos-mainline = npPkgsDevice.agnosMainlineKernel;
      };

      bootImgChecks = lib.concatMapAttrs (
        kernelType: spec:
        lib.listToAttrs (
          map (
            device:
            let
              img = upstreamOs.bootImgForSpec {
                kernel = kernelPkgFor.${kernelType};
                inherit kernelType device;
              };
            in
            lib.nameValuePair "boot-img-check-${kernelType}-${device}" (
              pkgs.runCommand "boot-img-check-${kernelType}-${device}"
                {
                  nativeBuildInputs = [
                    pkgs.python3
                    pkgs.dtc
                  ];
                }
                ''
                  python3 - ${img} ${kernelType} ${device} ${lib.escapeShellArg img.cmdline} <<'PY' | tee $out
                  import gzip, struct, subprocess, sys
                  from pathlib import Path

                  boot_path, kernel_type, device, expected_cmdline = sys.argv[1:5]
                  raw = Path(boot_path).read_bytes()
                  assert raw[:8] == b"ANDROID!", f"bad boot magic: {raw[:8]!r}"
                  ksize, _, _, _, _, _, _, page_size = struct.unpack_from("<8I", raw, 8)
                  cmdline = raw[64:64+512].split(b"\0", 1)[0].decode("ascii")
                  assert cmdline == expected_cmdline, f"cmdline mismatch:\n  got:  {cmdline}\n  want: {expected_cmdline}"

                  # Verify 2048-byte signature block appended after page-aligned boot image
                  nonsecure_len = ((page_size + ksize + page_size - 1) // page_size) * page_size
                  assert len(raw) == nonsecure_len + 2048, f"unexpected signed boot.img length {len(raw)} vs {nonsecure_len + 2048}"

                  k = raw[page_size:page_size + ksize]

                  def extract_fdt_models(blob: bytes) -> list[str]:
                    models = []
                    off = 0
                    while True:
                      idx = blob.find(b"\xd0\x0d\xfe\xed", off)
                      if idx < 0:
                        break
                      if idx + 8 > len(blob):
                        break
                      totalsize = struct.unpack_from(">I", blob, idx + 4)[0]
                      if totalsize < 40 or idx + totalsize > len(blob):
                        off = idx + 4
                        continue
                      dtb = blob[idx:idx + totalsize]
                      p = subprocess.run(["fdtget", "/dev/stdin", "/", "model"], input=dtb, capture_output=True)
                      if p.returncode == 0:
                        models.append(p.stdout.decode("utf-8", errors="replace").strip())
                        off = idx + totalsize
                      else:
                        off = idx + 4
                    return models

                  if kernel_type == "agnos":
                    assert k[:16] == b"UNCOMPRESSED_IMG", "agnos kernel missing UNCOMPRESSED_IMG header"
                    img_len = struct.unpack_from("<I", k, 16)[0]
                    assert k[20 + 56:20 + 60] == b"ARM\x64", "agnos kernel missing ARM64 magic"
                    models = extract_fdt_models(k[20 + img_len:])
                    assert models, "no embedded DTBs found in agnos Image-dtb"
                  elif kernel_type == "vamos":
                    assert k[:2] == b"\x1f\x8b", "vamos kernel is not gzipped"
                    # Find end of gzip stream using decompressor unused_data
                    import zlib
                    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    img = d.decompress(k)
                    assert img[56:60] == b"ARM\x64", "vamos decompressed kernel missing ARM64 magic"
                    models = extract_fdt_models(d.unused_data)
                    assert len(models) == 1, f"expected exactly 1 DTB for vamos/{device}, got {models}"
                    assert device in models[0].lower(), f"expected {device} in DTB model, got {models[0]!r}"
                  elif kernel_type == "agnos-mainline":
                    assert k[:16] == b"UNCOMPRESSED_IMG", "agnos-mainline kernel missing UNCOMPRESSED_IMG header"
                    img_len = struct.unpack_from("<I", k, 16)[0]
                    assert k[20 + 56:20 + 60] == b"ARM\x64", "agnos-mainline kernel missing ARM64 magic"
                    dtb_blob = k[20 + img_len:]
                    models = extract_fdt_models(dtb_blob)
                    assert len(models) == 1, f"expected exactly 1 DTB for agnos-mainline/{device}, got {models}"
                    assert device in models[0].lower(), f"expected {device} in DTB model, got {models[0]!r}"
                    # Verify Nix-managed PMI8998 Type-C dual-role OTG DTS fragment compiled into the DTB
                    dts = subprocess.run(["dtc", "-I", "dtb", "-O", "dts"], input=dtb_blob, capture_output=True, check=True).stdout.decode("utf-8", errors="replace")
                    assert 'dr_mode = "otg";' in dts, "agnos-mainline DTB missing dr_mode = otg"
                    assert 'role-switch-default-mode = "peripheral";' in dts, "agnos-mainline DTB missing role-switch-default-mode = peripheral"
                    assert 'compatible = "usb-c-connector";' in dts, "agnos-mainline DTB missing usb-c-connector"
                  else:
                    raise AssertionError(f"unknown kernel_type {kernel_type}")

                  print(f"OK {kernel_type}/{device}: format verified, DTBs={models}")
                  PY
                ''
            )
          ) spec.devices
        )
      ) compat;

      # Camera & VisionIPC backend build checks for every reference/platform patchset:
      # catches header-based camerad backend selection bugs and sandbox VisionIPC mismatches.
      cameraBackendChecks = lib.concatMapAttrs (
        psName: ps:
        lib.optionalAttrs
          (lib.elem ps.kind [
            "reference"
            "platform"
          ])
          {
            "camera-backend-${psName}" =
              let
                dev = stacks.${psName}.openpilot-device;
                expectObjs =
                  {
                    spectra = [
                      "camera_qcom2.o"
                      "spectra.o"
                    ];
                    camss = [ "camera_mainline.o" ];
                    camss-pix = [
                      "camera_camss.o"
                      "gpu_isp.o"
                    ];
                  }
                  .${ps.osCamera};
                forbidObjs =
                  {
                    spectra = [
                      "camera_mainline.o"
                      "camera_camss.o"
                    ];
                    camss = [
                      "camera_qcom2.o"
                      "camera_camss.o"
                    ];
                    camss-pix = [
                      "camera_qcom2.o"
                      "camera_mainline.o"
                    ];
                  }
                  .${ps.osCamera};
                expectVisionBuf =
                  if ps.deviceKernel == "agnos" then
                    "visionbuf_ion.os"
                  else if ps.deviceKernel == "agnos-mainline" then
                    "visionbuf_dmabuf.os"
                  else
                    "visionbuf.os";
                expectNeeded = lib.optionals (ps.osCamera == "camss-pix") [
                  "libEGL.so.1"
                  "libGLESv2.so.2"
                  "libgbm.so.1"
                ];
              in
              pkgs.runCommand "camera-backend-${psName}" { nativeBuildInputs = [ pkgs.binutils ]; } ''
                camdir=${dev}/openpilot/system/camerad/cameras
                for o in ${lib.escapeShellArgs expectObjs}; do
                  test -f "$camdir/$o" || { echo "FAIL: missing expected camerad object $o in ${psName}" >&2; exit 1; }
                done
                for o in ${lib.escapeShellArgs forbidObjs}; do
                  test ! -f "$camdir/$o" || { echo "FAIL: unexpected camerad object $o in ${psName}" >&2; exit 1; }
                done
                ar t ${dev}/msgq_repo/libvisionipc.a | grep -qx ${lib.escapeShellArg expectVisionBuf} || {
                  echo "FAIL: libvisionipc.a in ${psName} missing ${expectVisionBuf}:" >&2
                  ar t ${dev}/msgq_repo/libvisionipc.a >&2
                  exit 1
                }
                ${lib.concatMapStringsSep "\n" (libName: ''
                  readelf -d ${dev}/openpilot/system/camerad/camerad | grep -qF "[${libName}]" || {
                    echo "FAIL: camerad in ${psName} missing NEEDED ${libName}" >&2
                    exit 1
                  }
                '') expectNeeded}
                echo "OK ${psName} (${ps.deviceKernel}/${ps.osCamera}): objs=${toString expectObjs}, visionbuf=${expectVisionBuf}" | tee $out
              '';
          }
      ) patchsets;

      # Host unit tests added by commaai/openpilot#39649 (pure Python + numpy, no GPU required)
      gpuIspMathTest =
        pkgs.runCommand "gpu-isp-math-test-mainline-pix"
          {
            nativeBuildInputs = [
              (pythonTree.withTree {
                inherit python;
                tree = stacks.mainline-pix.openpilot-src;
              })
            ];
          }
          ''
            python3 -m unittest discover \
              -s ${stacks.mainline-pix.openpilot-src}/openpilot/system/camerad/test \
              -p "test_gpu_isp_math.py" -v | tee $out
          '';

      # Eval-time invariant checks & lockstep substitution check for typed vehicle modules.
      mkInvalidVehicleCheck =
        name: override: expectedSubstr:
        let
          evaluated = vehicles.evalVehicleRaw [
            ../patchsets/vehicles/ascent-2023
            { vehicle = override; }
          ];
          failed = map (a: a.message) (lib.filter (a: !a.assertion) evaluated.config.assertions);
          matched = lib.any (m: lib.hasInfix expectedSubstr m) failed;
        in
        pkgs.runCommand "vehicle-invalid-${name}" { } (
          if failed == [ ] then
            ''
              echo "FAIL: expected vehicle assertion failure for ${name}, but all assertions passed" >&2
              exit 1
            ''
          else if !matched then
            ''
              echo "FAIL: vehicle assertion messages did not contain ${lib.escapeShellArg expectedSubstr}:" >&2
              printf '  %s\n' ${lib.escapeShellArgs failed} >&2
              exit 1
            ''
          else
            ''
              printf '%s\n' ${lib.escapeShellArgs failed} > $out
            ''
        );

      vehicleOverridePropagationCheck =
        let
          overridden = vehicles.evalVehicle [
            ../patchsets/vehicles/ascent-2023
            {
              vehicle = {
                geometry.steerRatio = lib.mkForce 15.2;
                mads.overrideTorque = lib.mkForce 135.0;
              };
            }
          ];
          basePs = patchsets.nixpilot;
          opendbcOverridden = pkgs.applyPatches {
            name = "opendbc-vehicle-override-check";
            inherit (basePs.opendbc) src patches;
            postPatch = overridden.postPatch.opendbc;
          };
          openpilotOverridden = pkgs.applyPatches {
            name = "openpilot-vehicle-override-check";
            inherit (basePs.openpilot) src patches;
            postPatch = overridden.postPatch.openpilot;
          };
        in
        pkgs.runCommand "vehicle-override-propagation" { } ''
          grep -qF 'CarSpecs(wheelbase=2.89, steerRatio=15.2)' ${opendbcOverridden}/opendbc/car/subaru/values.py
          grep -qF '.steer_ratio = 15.2,' ${opendbcOverridden}/opendbc/safety/modes/subaru.h
          grep -qF '.wheelbase = 2.89,' ${opendbcOverridden}/opendbc/safety/modes/subaru.h
          grep -qF 'MADS_OVERRIDE_TORQUE = 135.0' ${openpilotOverridden}/openpilot/selfdrive/controls/controlsd.py
          echo "OK: vehicle module constants propagated in lockstep to values.py, subaru.h, and controlsd.py" | tee $out
        '';

      vehicleMultiBrandCheck =
        let
          rav4 = vehicles.toyota-rav4-2023;
          ioniq5 = vehicles.hyundai-ioniq5;
          ascent = vehicles.ascent-2023;
        in
        pkgs.runCommand "vehicle-multi-brand-eval" { } ''
          cat <<'EOF' > $out
          toyota:  ${rav4.name} (${rav4.platform})
          hyundai: ${ioniq5.name} (${ioniq5.platform})
          subaru:  ${ascent.name} (${ascent.platform})
          EOF
          grep -qF 'TOYOTA_RAV4_TSS2_2023' $out
          grep -qF 'HYUNDAI_IONIQ_5' $out
          grep -qF 'SUBARU_ASCENT_2023' $out
        '';

      vehicleModuleChecks = {
        vehicle-invalid-steer-ratio = mkInvalidVehicleCheck "steer-ratio" {
          geometry.steerRatio = lib.mkForce (-1.0);
        } "steerRatio must be positive";
        vehicle-invalid-mads-angles = mkInvalidVehicleCheck "mads-angles" {
          mads.resumeMaxAngleDeg = lib.mkForce 200.0;
        } "resumeMaxAngleDeg must be in (0, maxAnglePauseDeg)";
        vehicle-invalid-mads-blinker = mkInvalidVehicleCheck "mads-blinker" {
          mads.overrideBlinkerAngleDeg = lib.mkForce 5.0;
        } "overrideBlinkerAngleDeg must be >= overrideAngleDeg";
        vehicle-override-propagation = vehicleOverridePropagationCheck;
        vehicle-multi-brand-eval = vehicleMultiBrandCheck;
      };

      # Host unit tests for the Tailscale/LAN NavDestination HTTP bridge (pkgs/nixpilot-nav-bridge/nav_bridge.py)
      navBridgeTest = pkgs.runCommand "nav-bridge-test" { nativeBuildInputs = [ pkgs.python3 ]; } ''
        python3 ${../pkgs/nixpilot-nav-bridge/nav_bridge_test.py} ${../pkgs/nixpilot-nav-bridge/nav_bridge.py} -v 2>&1 | tee $out
      '';

      # Pure-Python host unit tests (dashcam viewer, Subaru panda-enum safety gates, cruise-switch interposer)
      purePytestPython = pkgs.python312.withPackages (ps: [ ps.pytest ]);

      dashcamViewerTest =
        pkgs.runCommand "dashcam-viewer-test" { nativeBuildInputs = [ purePytestPython ]; }
          ''
            export HOME="$TMPDIR"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${../pkgs/nixpilot-dashcam}/dashcam_viewer_test.py" 2>&1 | tee $out
          '';

      pandaEnumControlTest =
        pkgs.runCommand "panda-enum-control-test" { nativeBuildInputs = [ purePytestPython ]; }
          ''
            export HOME="$TMPDIR"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${../patchsets/vehicles/ascent-2023/scripts}/test_panda_enum_control.py" 2>&1 | tee $out
          '';

      # Cruise switch interposer firmware (STM32G0B1): host tests of the control logic, then the
      # firmware in Renode together with the ngspice model of the board switch network.
      cruiseSwitchCanFirmwareTest =
        pkgs.runCommandCC "cruise-switch-can-firmware-test"
          {
            # The board generator finds the KiCad libraries with kicad-cli.
            nativeBuildInputs = import ../patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/tools.nix pkgs;
            CRUISE_SWITCH_HARDWARE_DIR = "${../patchsets/vehicles/ascent-2023/hardware/cruise_switch_can}";
          }
          ''
            export HOME="$TMPDIR"
            cp -r "${../patchsets/vehicles/ascent-2023/firmware/cruise_switch_can}" fw
            chmod -R u+w fw
            make -C fw test BUILD="$TMPDIR/host"
            bash fw/sim/run.sh "$TMPDIR/sim"
            mkdir -p $out
            cp "$TMPDIR/sim/measurements.md" "$TMPDIR"/sim/trace_*.csv $out/
          '';

      # Cruise switch interposer board, with the other documents that have the board revision (see
      # verify_design.py)
      cruiseSwitchCanSource = lib.fileset.toSource {
        root = ../patchsets/vehicles/ascent-2023;
        fileset = lib.fileset.unions [
          ../patchsets/vehicles/ascent-2023/hardware/cruise_switch_can
          ../patchsets/vehicles/ascent-2023/firmware/cruise_switch_can/README.md
          ../patchsets/vehicles/ascent-2023/firmware/cruise_switch_can/src/hal.c
          ../patchsets/vehicles/ascent-2023/CRUISE_SWITCH_TODO.md
        ];
      };
      cruiseSwitchCanTools =
        import ../patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/tools.nix pkgs
        ++ [
          (import ../patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/atopile/package.nix pkgs)
          (import ../patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/easyeda/package.nix pkgs)
        ];

      # Make all outputs again with build.sh, which runs all checks (DRC, ERC, data sheets, JLCPCB
      # data, ngspice, bare-board test of the Gerber files). Then compare the design and order files
      # with the files in the repository: an old file is an error.
      cruiseSwitchCanBoardTest =
        pkgs.runCommand "cruise-switch-can-board-test" { nativeBuildInputs = cruiseSwitchCanTools; }
          ''
            export HOME="$TMPDIR"
            src=${cruiseSwitchCanSource}
            cp -r "$src" vehicle
            chmod -R u+w vehicle
            board=hardware/cruise_switch_can
            bash "vehicle/$board/build.sh" | tee $out
            python3 "vehicle/$board/kicad_libs.py" compare "$src/$board" | tee -a $out
          '';

      # Put errors into copies of the board: the checks of build.sh must find each of them
      cruiseSwitchCanChecksTest =
        pkgs.runCommand "cruise-switch-can-checks-test" { nativeBuildInputs = cruiseSwitchCanTools; }
          ''
            export HOME="$TMPDIR"
            tests=${cruiseSwitchCanSource}/hardware/cruise_switch_can/tests
            python3 -m pytest -n "$NIX_BUILD_CORES" "$tests" | tee $out
          '';

      cruiseSwitchTest =
        pkgs.runCommand "cruise-switch-test" { nativeBuildInputs = [ purePytestPython ]; }
          ''
            export HOME="$TMPDIR"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${../patchsets/vehicles/ascent-2023/scripts}/test_cruise_switch_test.py" 2>&1 | tee $out
          '';

      # Host unit tests for Blendful lane-center curvature blending & camera offset (selfdrive/modeld/blendful.py)
      blendfulTest =
        pkgs.runCommand "blendful-test"
          {
            nativeBuildInputs = [
              (pythonTree.withTree {
                tree = stacks.nixpilot.openpilot-src;
                python = npPkgs.python312.withPackages (ps: [
                  ps.numpy
                  ps.comma-deps-fastcapnp
                  ps.setproctitle
                  ps.zstandard
                ]);
              })
            ];
          }
          ''
            src="${stacks.nixpilot.openpilot-src}"
            python3 -m unittest discover -s "$src/openpilot/selfdrive/modeld/tests" -p "test_blendful.py" -v 2>&1 | tee $out
          '';

      # Host unit tests for Early E2E desire helper & navd LTE resilience (selfdrive/controls/tests/test_desire_helper.py)
      earlyE2ETest =
        pkgs.runCommand "early-e2e-test"
          {
            nativeBuildInputs = [
              (pythonTree.withTree {
                tree = stacks.nixpilot.openpilot-src;
                python = npPkgs.python312.withPackages (ps: [
                  ps.numpy
                  ps.comma-deps-fastcapnp
                  ps.pytest
                  ps.requests
                  ps.setproctitle
                  ps.zstandard
                ]);
              })
            ];
          }
          ''
            src="${stacks.nixpilot.openpilot-src}"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "$src/openpilot/selfdrive/controls/tests/test_desire_helper.py" 2>&1 | tee $out
          '';

      # Closed-loop 2D lateral maneuver & LatControlAngle suite against empirical 2023 Subaru Ascent EPS plant
      hostTestPython = npPkgs.python312.withPackages (
        ps:
        opPackages.run ps
        ++ [
          ps.pytest
          ps.parameterized
          ps.hypothesis
          ps.z3-solver
        ]
      );

      # hostTestPython with the host build of a stack
      hostTestPythonFor =
        stack:
        pythonTree.withTree {
          python = hostTestPython;
          tree = stack.openpilot-host { };
        };

      mkHostPytestCheck =
        {
          name,
          testFile,
          stack ? stacks.nixpilot,
          extraEnv ? "",
        }:
        pkgs.runCommand name
          {
            nativeBuildInputs = [ (hostTestPythonFor stack) ];
          }
          ''
            host="${stack.openpilot-host { }}"
            export HOME="$TMPDIR"
            ${extraEnv}
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${testFile}" 2>&1 | tee $out
          '';

      # The environment of openpilot: imports without PYTHONPATH, from the tree and from the packages of the sub-repos
      pythonTreeTest = mkHostPytestCheck {
        name = "python-tree-test";
        testFile = ../tests/host/test_python_tree.py;
        extraEnv =
          let
            env = stacks.nixpilot.hostEnvVars (stacks.nixpilot.openpilot-host { });
          in
          ''
            export OPENPILOT_TREE="$host"
            export LIBC_PATH=${env.LIBC_PATH} M_PATH=${env.M_PATH} RT_PATH=${env.RT_PATH}
            export NIXPILOT_TREE_PACKAGES="${
              lib.concatMapStringsSep " " (p: "${p.pname}=${p}")
                (stacks.nixpilot.openpilot-host { }).pythonPackages
            }"
          '';
      };

      # Each module of the device environment, with the models overlay, has a .pyc of its source
      pythonBytecodeCheck =
        pkgs.runCommand "python-bytecode-check" { nativeBuildInputs = [ pkgs.python312 ]; }
          ''
            python3 ${../tests/host/check_bytecode.py} ${(nixosWithModelsFor stacks.nixpilot).config.nixpilot.openpilotPython} | tee $out
          '';

      lateralManeuversTest =
        pkgs.runCommand "lateral-maneuvers-test"
          {
            nativeBuildInputs = [ (hostTestPythonFor stacks.nixpilot) ];
          }
          ''
            host="${stacks.nixpilot.openpilot-host { }}"
            export HOME="$TMPDIR"
            mkdir -p "$out/trajectories"
            export NIXPILOT_PATH_DUMP_DIR="$out/trajectories"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" \
              "$host/openpilot/selfdrive/controls/tests/test_latcontrol.py" \
              "${../tests/sim-container/lateral_maneuvers_closed_loop.py}" 2>&1 | tee "$out/pytest.log"
          '';

      # Host tests for the reusable sim-viewer (JSON loader, HIL log parser, HTTP server, and GIF renderers)
      simViewerTest =
        pkgs.runCommand "sim-viewer-test"
          {
            nativeBuildInputs = [
              (pkgs.python312.withPackages (ps: [
                ps.pillow
                ps.pytest
              ]))
            ];
          }
          ''
            export NIXPILOT_FONT_DIR="${pkgs.dejavu_fonts}/share/fonts/truetype"
            export NIXPILOT_SIM_VIEWER_DIR="${../tools/sim-viewer}"
            export HOME="$TMPDIR"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${../tests/host/test_sim_viewer.py}" 2>&1 | tee $out
          '';

      # Host tests for tools/drive-index (segment classifier, DuckDB Parquet, R2 config, and Drive Explorer HTTP API)
      driveIndexTest =
        pkgs.runCommand "drive-index-test"
          {
            nativeBuildInputs = [
              pkgs.duckdb
              (pkgs.python312.withPackages (ps: [
                ps.boto3
                ps.pytest
              ]))
            ];
          }
          ''
            export NIXPILOT_DRIVE_INDEX_DIR="${../tools/drive-index}"
            export HOME="$TMPDIR"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${../tests/host/test_drive_index.py}" 2>&1 | tee $out
          '';

      # Host tests for tools/drive-analyze and health check scripts (real Cap'n Proto rlog.zst decoding + CLI gates)
      driveAnalyzeTest =
        let
          schemas = (stacks.nixpilot or stacks.upstream).capnp-schemas;
          testPython = npPkgs.python312.withPackages (
            ps: with ps; [
              pycapnp
              zstandard
              pytest
            ]
          );
        in
        pkgs.runCommand "drive-analyze-test"
          {
            nativeBuildInputs = [
              testPython
              pkgs.bash
            ];
          }
          ''
            export NIXPILOT_DRIVE_ANALYZE_DIR="${../tools/drive-analyze}"
            export NIXPILOT_SCRIPTS_DIR="${../scripts}"
            export NIXPILOT_CAPNP_SCHEMA_DIR="${schemas}"
            export HOME="$TMPDIR"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${../tests/host/test_drive_analyze.py}" 2>&1 | tee $out
          '';

      # Host tests for the portal forms and the scan rules of nixpilot-open-wifi
      openWifiTest = pkgs.runCommand "open-wifi-test" { nativeBuildInputs = [ purePytestPython ]; } ''
        export NIXPILOT_OPEN_WIFI="${../os/modules/scripts/open-wifi.py}"
        pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${../tests/host/test_open_wifi.py}" 2>&1 | tee $out
      '';

      # Host tests for the LTE fallback and the wpa_supplicant settings of Wi-Fi
      wifiFallbackTest =
        pkgs.runCommand "wifi-fallback-test" { nativeBuildInputs = [ purePytestPython ]; }
          ''
            export NIXPILOT_WIFI_SCRIPTS="${../os/modules/scripts}"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${../tests/host/test_wifi_fallback.py}" 2>&1 | tee $out
          '';

      # Host tests for the LTE data check, with the patched modem.py of the device
      modemDataCheckTest =
        pkgs.runCommand "modem-data-check-test" { nativeBuildInputs = [ purePytestPython ]; }
          ''
            export NIXPILOT_MODEM_DIR="${(nixosFor stacks.nixpilot).config.nixpilot.commaUserspace}/comma"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${../tests/host/test_modem_data_check.py}" 2>&1 | tee $out
          '';

      # Host tests for the schedule and the lock decision of nixpilot-auto-lock
      subaruAutoLockTest =
        pkgs.runCommand "subaru-auto-lock-test" { nativeBuildInputs = [ purePytestPython ]; }
          ''
            export NIXPILOT_AUTO_LOCK="${../os/modules/scripts/subaru-auto-lock.py}"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" "${../tests/host/test_subaru_auto_lock.py}" 2>&1 | tee $out
          '';

      # Host tests for controlsd MADS pause/resume/EPS-stall guards and card.py cold-boot POST wait
      controlsdMadsCardTest = mkHostPytestCheck {
        name = "controlsd-mads-card-test";
        testFile = ../tests/host/test_controlsd_mads_and_card.py;
      };

      # Host tests for Early E2E 0007 modeld turn action->plan curvature blend & Blendful gating interaction
      modeldTurnBlendTest = mkHostPytestCheck {
        name = "modeld-turn-blend-test";
        testFile = ../tests/host/test_modeld_turn_blend_and_blendful.py;
      };

      # A signal during a GPU ioctl must not stop modeld
      tinygradIoctlEintrTest = mkHostPytestCheck {
        name = "tinygrad-ioctl-eintr-test";
        testFile = ../tests/host/test_tinygrad_ioctl_eintr.py;
      };

      # Post-model Python driving stack verification:
      # 1) Hypothesis property-based & stateful tests + route 0000006e fid=39903 full-chain replay into C libsafety
      drivingStackPropertiesTest =
        pkgs.runCommand "driving-stack-properties-test"
          {
            nativeBuildInputs = [
              pkgs.stdenv.cc
              (hostTestPythonFor stacks.nixpilot)
            ];
            hardeningDisable = [ "fortify" ];
          }
          ''
            host="${stacks.nixpilot.openpilot-host { }}"
            cp -r --no-preserve=mode "$host/opendbc_repo" "$TMPDIR/opendbc_repo"
            export PYTHONPATH="$TMPDIR/opendbc_repo"
            export HOME="$TMPDIR"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" \
              "${../tests/host/test_driving_stack_properties.py}" 2>&1 | tee $out
          '';

      # 2) Z3 SMT exhaustive symbolic safety-envelope proofs (clip_curvature ⊂ Panda, EPS ±198° < 200°, MADS hysteresis)
      drivingStackSmtTest = mkHostPytestCheck {
        name = "driving-stack-smt-test";
        testFile = ../tests/host/test_driving_stack_smt.py;
      };

      # 3) Tier 1 stateful & property tests (controlsd MADS, LatControlAngle, LongitudinalPlanner, selfdrived StateMachine)
      drivingStackTier1Test = mkHostPytestCheck {
        name = "driving-stack-tier1-test";
        testFile = ../tests/host/test_driving_stack_tier1.py;
      };

      # 4) Tier 2 stateful & property tests (DesireHelper, Subaru CarState CAN fuzzing, paramsd, opendbc FirstOrderFilter)
      drivingStackTier2Test = mkHostPytestCheck {
        name = "driving-stack-tier2-test";
        testFile = ../tests/host/test_driving_stack_tier2.py;
      };

      # 5) Parallel Nix-native AST mutation testing across all 13 post-model Python safety-chain modules
      drivingStackMutationTest =
        pkgs.runCommand "driving-stack-mutation-test"
          {
            nativeBuildInputs = [
              pkgs.stdenv.cc
              (hostTestPythonFor stacks.nixpilot)
            ];
            hardeningDisable = [ "fortify" ];
          }
          ''
            host="${stacks.nixpilot.openpilot-host { }}"
            cp -r --no-preserve=mode "$host/opendbc_repo" "$TMPDIR/opendbc_repo"
            export PYTHONPATH="$TMPDIR/opendbc_repo"
            export HOME="$TMPDIR"
            python3 "${../tests/host/mutate_driving_stack.py}" \
              --host-root "$host" \
              --opendbc-root "$TMPDIR/opendbc_repo" \
              --tests-dir "${../tests/host}" 2>&1 | tee $out
          '';

      # 6) CBMC formal C bounded model checking on Ascent 2023 Subaru Panda safety C code (subaru.h)
      subaruSafetyCbmcCheck =
        pkgs.runCommand "subaru-safety-cbmc-check"
          {
            nativeBuildInputs = [
              pkgs.cbmc
              pkgs.stdenv.cc
            ];
          }
          ''
            opendbc="${stacks.nixpilot.openpilot-src}/opendbc_repo"
            cbmc "${../tests/host/cbmc_subaru_safety.c}" \
              -I "$opendbc" \
              --bounds-check \
              --pointer-check \
              --signed-overflow-check \
              --undefined-shift-check \
              --div-by-zero-check \
              --unwind 10 \
              --unwinding-assertions 2>&1 | tee $out
          '';

      # Closed-loop Ascent 2023 longitudinal & subaru-gen2-long CAN/UDS DID 0x1530 protocol tests
      ascentLongitudinalTest = mkHostPytestCheck {
        name = "ascent-longitudinal-test";
        stack = ascentLongStack;
        testFile = ../tests/host/test_ascent_longitudinal_closed_loop.py;
      };

      # Pinned official public 2023 Subaru Ascent CI segment (openpilotci) for deterministic open-loop replay
      ascent2023CiRlog = pkgs.fetchurl {
        name = "ascent-2023-ci-seg7-rlog.zst";
        url = "https://commadataci.blob.core.windows.net/openpilotci/99437cef6d5ff2ee/2023-03-13--21-21-38/7/rlog.zst";
        hash = "sha256-mcXN40lyOLtNkyvbngWeDQWuYOvMwNC+e6ui3hfips0=";
      };

      # Deterministic open-loop replay of real 2023 Ascent CAN/0x124 + Panda C libsafety + multi-scenario DesireHelper
      ascentRouteReplayTest =
        pkgs.runCommand "ascent-route-replay-test"
          {
            nativeBuildInputs = [
              pkgs.stdenv.cc
              (hostTestPythonFor stacks.nixpilot)
            ];
            hardeningDisable = [ "fortify" ];
          }
          ''
            host="${stacks.nixpilot.openpilot-host { }}"
            cp -r --no-preserve=mode "$host/opendbc_repo" "$TMPDIR/opendbc_repo"
            export PYTHONPATH="$TMPDIR/opendbc_repo"
            export ASCENT_CI_RLOG="${ascent2023CiRlog}"
            export HOME="$TMPDIR"
            pytest -v -o cache_dir="$TMPDIR/pytest-cache" \
              "${../tests/host/test_ascent_route_replay.py}" 2>&1 | tee $out
          '';

      # Host unit & loopback protocol tests for Orin NX Android Auto sender (pkgs/nixpilot-aa-gadget/aa_sender.py)
      aaSenderTest =
        pkgs.runCommand "aa-sender-test"
          {
            nativeBuildInputs = [
              pkgs.python3
              pkgs.openssl
              pkgs.gst_all_1.gstreamer
              pkgs.gst_all_1.gst-plugins-base
              pkgs.gst_all_1.gst-plugins-good
              pkgs.gst_all_1.gst-plugins-ugly
            ];
          }
          ''
            export PYTHONPATH="${../pkgs/nixpilot-aa-gadget}"
            export GST_PLUGIN_SYSTEM_PATH_1_0="${
              lib.makeSearchPathOutput "out" "lib/gstreamer-1.0" [
                pkgs.gst_all_1.gstreamer
                pkgs.gst_all_1.gst-plugins-base
                pkgs.gst_all_1.gst-plugins-good
                pkgs.gst_all_1.gst-plugins-ugly
              ]
            }"
            # Avoid fontconfig dependency from timeoverlay inside the Nix sandbox
            export AA_GST_PIPELINE="videotestsrc is-live=true pattern=ball ! video/x-raw,width=800,height=480,framerate=30/1 ! x264enc tune=zerolatency speed-preset=ultrafast bframes=0 bitrate=2500 key-int-max=30 ! video/x-h264,profile=baseline,stream-format=byte-stream,alignment=au ! fdsink fd=1"
            export HOME="$TMPDIR"
            python3 "${../pkgs/nixpilot-aa-gadget/aa_sender_test.py}" 2>&1 | tee $out
          '';

      # Host behavioral tests for mapd (cereal + M-TSC planner cap) & nixos-profiles-ui
      mapdProfilesTest = mkHostPytestCheck {
        name = "mapd-profiles-test";
        testFile = ../tests/host/test_mapd_and_profiles_ui.py;
        extraEnv = ''export MAPD_BIN="${npPkgs.nixpilot-mapd}/bin/mapd"'';
      };

      # Host unit & integration tests for standalone DSP V-ASM + Vision Speed/STOP signs
      dspVisionTest = mkHostPytestCheck {
        name = "dsp-vision-test";
        testFile = ../tests/host/test_dsp_vision.py;
        extraEnv = ''
          export PYTHONPATH="${npPkgs.nixpilot-dsp-vision-agnos}"
          export VASM_DAEMON_PATH="${../pkgs/nixpilot-vasm/vasm_daemon.py}"
          export VISION_SIGNS_DAEMON_PATH="${../pkgs/nixpilot-vision-signs/vision_signs_daemon.py}"
        '';
      };

      # NixOS module evaluation + cross-compiled ELF & mainline /dev/fastrpc-cdsp wiring checks
      dspVisionNixosCheck =
        let
          agnosDspSys = osFor.upstream.nixosWith stacks.upstream.openpilot-device [
            {
              nixpilot.vasm.enable = true;
              nixpilot.visionSigns.enable = true;
            }
          ];
          mainlineDspSys = osFor.mainline-pix.nixosWith stacks.mainline-pix.openpilot-device [
            {
              nixpilot.vasm.enable = true;
              nixpilot.visionSigns = {
                enable = true;
                slcBlend = true;
              };
            }
          ];
          mainlineNoDspSys = osFor.mainline-pix.nixosWith stacks.mainline-pix.openpilot-device [ ];
          agnosCfg = agnosDspSys.config;
          mainlineCfg = mainlineDspSys.config;
          noDspCfg = mainlineNoDspSys.config;
        in
        assert agnosCfg.nixpilot.dsp.enable;
        assert agnosCfg.systemd.services ? nixpilot-vasm;
        assert agnosCfg.systemd.services ? nixpilot-vision-signs;
        assert !(agnosCfg.systemd.services ? cdsprpcd);
        assert mainlineCfg.nixpilot.dsp.enable;
        assert mainlineCfg.systemd.services ? nixpilot-vasm;
        assert mainlineCfg.systemd.services ? nixpilot-vision-signs;
        assert mainlineCfg.systemd.services ? cdsprpcd;
        assert mainlineCfg.systemd.services ? nixpilot-dsp-wake;
        assert mainlineCfg.nixpilot.extraEnv.NIXPILOT_VISION_SLC == "1";
        assert mainlineCfg.nixpilot.bootImg.enableCdsp;
        assert lib.elem "fastrpc" mainlineCfg.boot.kernelModules;
        assert !(lib.elem "fastrpc" mainlineCfg.boot.blacklistedKernelModules);
        assert !noDspCfg.nixpilot.dsp.enable;
        assert !noDspCfg.nixpilot.bootImg.enableCdsp;
        assert lib.elem "fastrpc" noDspCfg.boot.blacklistedKernelModules;
        pkgs.runCommand "dsp-vision-nixos-check"
          {
            nativeBuildInputs = [ pkgs.binutils ];
          }
          ''
            agnos="${npPkgsDevice.nixpilot-dsp-vision-agnos}"
            mainline="${npPkgsDevice.nixpilot-dsp-vision-mainline}"

            # Verify AGNOS 4.9 SNPE runtime preserves /run/opengl-driver/lib RPATH and DSP6 skel ELF
            readelf -d "$agnos/starpilot/assets/vision_models/vasm/libcdsprpc.so" | grep -q "/run/opengl-driver/lib"
            readelf -h "$agnos/starpilot/assets/vision_models/vasm/libsnpe_dsp_v65_domains_v2_skel.so" | grep -q "QUALCOMM DSP6 Processor"

            # Verify mainline SNPE runtime swaps in quic/fastrpc (libyaml + libbsd RPATH intact, no libcutils)
            # and preloads libcdsprpc.so via DT_NEEDED so SNPE's legacy /dev/ion rpcmem_* stubs in
            # libsnpe_dsp_domains_v2.so cannot interpose quic/fastrpc's DMA-BUF allocator.
            readelf -d "$mainline/starpilot/assets/vision_models/vasm/libcdsprpc.so" | grep -qE "libyaml-0\.so\.[12]"
            readelf -d "$mainline/starpilot/assets/vision_models/vasm/libcdsprpc.so" | grep -q "libbsd.so.0"
            ! readelf -d "$mainline/starpilot/assets/vision_models/vasm/libcdsprpc.so" | grep -q "libcutils.so.0"
            readelf -d "$mainline/starpilot/assets/vision_models/vasm/libcdsprpc.so" | grep -q "RUNPATH.*libyaml"
            readelf -h "$mainline/starpilot/assets/vision_models/vasm/libsnpe_dsp_v65_domains_v2_skel.so" | grep -q "QUALCOMM DSP6 Processor"
            for elf in \
              "$mainline/starpilot/assets/vision_models/vasm/dsp_runner" \
              "$mainline/starpilot/assets/vision_models/vasm/libSNPE.so" \
              "$mainline/starpilot/assets/vision_models/vision_runner" \
              "$mainline/starpilot/assets/vision_models/vision_readers" \
              "$mainline/starpilot/assets/vision_models/libSNPE.so"; do
              readelf -d "$elf" | grep -q 'NEEDED.*\[libcdsprpc\.so\]'
            done

            # Verify no symlinks in runtime directories (checked_file rejects symlinks)
            test -z "$(find "$agnos/starpilot/assets/vision_models" "$mainline/starpilot/assets/vision_models" -type l)"

            echo "OK: AGNOS 4.9 + Mainline /dev/fastrpc-cdsp NixOS evaluation and ELF checks passed" | tee $out
          '';

      # Host unit, projection-parity, and headless rendering tests for `nixpilot-ui` (Rust):
      # - Builds native x86_64 `nixpilot-ui` (which runs `cargo test` for projection math,
      #   road-surface Z alignment, Cap'n Proto event decoding, topic expiry, CIE 1931 brightness,
      #   alert watchdogs, and headless HUD pixel assertions)
      # - Cross-checks compiled Rust 3D->2D camera/model projection against upstream Python
      #   `openpilot.common.transformations`, verifies `--dump-png`, and verifies `--render-frame`
      #   on synthetic NV12 road frames, critical alerts, and offroad states.
      nixpilotUiHost = npPkgs.callPackage ../pkgs/nixpilot-ui {
        capnpSchemas = stacks.nixpilot.capnp-schemas;
        openpilotAssets = "${stacks.nixpilot.openpilot-src.src}/openpilot/selfdrive/assets";
      };

      # The NEON code compiles only for aarch64, so clippy runs for both.
      nixpilotUiDevice = npPkgsDevice.callPackage ../pkgs/nixpilot-ui {
        capnpSchemas = stacks.nixpilot.capnp-schemas;
      };

      nixpilotUiTest =
        pkgs.runCommand "nixpilot-ui-test"
          {
            nativeBuildInputs = [
              ((hostTestPythonFor stacks.nixpilot).override (o: {
                extraLibs = o.extraLibs ++ [ npPkgs.python312.pkgs.pillow ];
              }))
            ];
          }
          ''
            host="${stacks.nixpilot.openpilot-host { }}"
            export NIXPILOT_UI_BIN="${nixpilotUiHost}/bin/nixpilot-ui"
            export NIXPILOT_UI_ASSETS="$host/openpilot/selfdrive/assets"
            export HOME="$TMPDIR"
            pytest -v -o cache_dir=/tmp/pytest-cache \
              "${../tests/host/test_rust_ui.py}" 2>&1 | tee $out
          '';

      # Offline A/B parity & benchmark test for opt-in low-latency control loop fixes (Fixes 1-4):
      # - Fix 1: card.py same-tick carControl wait (NIXPILOT_CARD_SYNC_TX=1)
      # - Fix 2: fused_controlsd single-process 100 Hz loop (NIXPILOT_FUSED_CONTROLS=1)
      # - Fix 3: camerad CAMSS Camera-CAN VBLANK PLL (NIXPILOT_CAM_CAN_PLL=1)
      # - Fix 4: native Rust libnixpilot_controls.so 100 Hz control kernel (NIXPILOT_NATIVE_CONTROLS=1)
      lowLatencyControlsTest =
        pkgs.runCommand "low-latency-controls-test"
          {
            nativeBuildInputs = [
              (hostTestPythonFor stacks.nixpilot)
              pkgs.git
            ];
          }
          ''
            host="${stacks.nixpilot.openpilot-host { }}"
            export NIXPILOT_CONTROLS_LIB="${npPkgs.nixpilot-controls}/lib/libnixpilot_controls.so"
            export HOME="$TMPDIR"
            pytest -v -s -o cache_dir=/tmp/pytest-cache \
              "${../tests/host/test_low_latency_controls.py}" 2>&1 | tee $out
          '';

      # Host unit & conformance tests for Jetlink (adapter, modeld seam, fallback, mainline jetlink-root.sh)
      jetlinkTest =
        pkgs.runCommand "jetlink-test"
          {
            nativeBuildInputs = [
              pkgs.bash
              (hostTestPythonFor stacks.nixpilot)
            ];
          }
          ''
            host="${stacks.nixpilot.openpilot-host { }}"
            export HOME="$TMPDIR"
            pytest -v -o cache_dir=/tmp/pytest-cache \
              "${../tests/host/test_jetlink.py}" 2>&1 | tee $out
          '';

      # NixOS profile & specialisation check for Ascent 2023:
      # - Unused specialisations (`sng`, `long`, `mainline-pix`, `mainline-pix-sng`, `mainline-pix-long`) are removed
      # - Active profiles (`e2e-rt`, `e2e-rust`, `e2e-stock`) enable Jetlink (`ios`), disable competing `usbGadget`,
      #   and install dnsmasq + iptables; base `nixpilot` keeps usbGadget enabled.
      jetlinkNixosCheck =
        let
          ascentSys = nixosFor stacks.nixpilot;
          baseCfg = ascentSys.config;
          specs = baseCfg.specialisation;
          e2eRtCfg = specs.e2e-rt.configuration;
          e2eRustCfg = specs.e2e-rust.configuration;
          e2eStockCfg = specs.e2e-stock.configuration;
        in
        assert !(specs ? sng);
        assert !(specs ? long);
        assert !(specs ? mainline-pix);
        assert !(specs ? mainline-pix-sng);
        assert !(specs ? mainline-pix-long);
        assert specs ? e2e-rt;
        assert specs ? e2e-rust;
        assert specs ? e2e-stock;
        assert e2eRtCfg.nixpilot.jetlink.enable;
        assert e2eRtCfg.nixpilot.jetlink.mode == "wifi";
        assert !e2eRtCfg.nixpilot.usbGadget.enable;
        assert e2eRtCfg.nixpilot.params.defaults.JetlinkLink == 3;
        assert e2eRtCfg.systemd.services ? nixpilot-jetlink-prep;
        assert e2eRtCfg.nixpilot.lowLatency.syncCarControlTx;
        assert e2eRtCfg.nixpilot.lowLatency.fusedControls;
        assert !e2eRtCfg.nixpilot.lowLatency.cameraCanPll;
        assert e2eRtCfg.nixpilot.lowLatency.pandaFsyncPll;
        assert e2eRtCfg.nixpilot.lowLatency.nativeControls;
        assert e2eRtCfg.nixpilot.lowLatency.nativeSubaruCan;
        assert e2eRtCfg.nixpilot.lowLatency.rtMemlock;
        assert e2eRtCfg.nixpilot.lowLatency.dmGpuPhaseLock;
        assert e2eRtCfg.nixpilot.lowLatency.dmGpuChunked;
        assert e2eRtCfg.nixpilot.extraEnv.NIXPILOT_CARD_SYNC_TX == "1";
        assert e2eRtCfg.nixpilot.extraEnv.NIXPILOT_FUSED_CONTROLS == "1";
        assert !(e2eRtCfg.nixpilot.extraEnv ? NIXPILOT_CAM_CAN_PLL);
        assert e2eRtCfg.nixpilot.extraEnv.NIXPILOT_PANDA_FSYNC_PLL == "1";
        assert e2eRtCfg.nixpilot.extraEnv.NIXPILOT_NATIVE_CONTROLS == "1";
        assert e2eRtCfg.nixpilot.extraEnv.NIXPILOT_NATIVE_SUBARU_CAN == "1";
        assert e2eRtCfg.nixpilot.extraEnv.NIXPILOT_RT_MEMLOCK == "1";
        assert e2eRtCfg.nixpilot.extraEnv.NIXPILOT_DM_PHASE_LOCK == "1";
        assert e2eRtCfg.nixpilot.extraEnv.NIXPILOT_DM_GPU_CHUNKED == "1";
        assert e2eRustCfg.nixpilot.lowLatency.syncCarControlTx;
        assert e2eRustCfg.nixpilot.lowLatency.fusedControls;
        assert !e2eRustCfg.nixpilot.lowLatency.cameraCanPll;
        assert e2eRustCfg.nixpilot.lowLatency.nativeControls;
        assert !e2eRustCfg.nixpilot.lowLatency.nativeSubaruCan;
        assert !e2eStockCfg.nixpilot.lowLatency.syncCarControlTx;
        assert !e2eStockCfg.nixpilot.lowLatency.fusedControls;
        assert !e2eStockCfg.nixpilot.lowLatency.cameraCanPll;
        assert !e2eStockCfg.nixpilot.lowLatency.pandaFsyncPll;
        assert !e2eStockCfg.nixpilot.lowLatency.nativeControls;
        assert !baseCfg.nixpilot.jetlink.enable;
        assert baseCfg.nixpilot.usbGadget.enable;
        pkgs.runCommand "jetlink-nixos-check" { } ''
          cat <<'EOF' > $out
          specialisations: ${lib.concatStringsSep ", " (lib.sort lib.lessThan (lib.attrNames specs))}
          e2e-rt:    jetlink=${lib.boolToString e2eRtCfg.nixpilot.jetlink.enable} mode=${e2eRtCfg.nixpilot.jetlink.mode} lowLat=sync+fused+fsync-pll+native+subaru-can+rt-memlock+tdma
          e2e-rust:  jetlink=${lib.boolToString e2eRustCfg.nixpilot.jetlink.enable} mode=${e2eRustCfg.nixpilot.jetlink.mode} lowLat=sync+fused+native
          e2e-stock: jetlink=${lib.boolToString e2eStockCfg.nixpilot.jetlink.enable} mode=${e2eStockCfg.nixpilot.jetlink.mode} lowLat=off
          base:      jetlink=${lib.boolToString baseCfg.nixpilot.jetlink.enable} usbGadget=${lib.boolToString baseCfg.nixpilot.usbGadget.enable}
          EOF
          cat $out
        '';

      # Upstream core openpilot host unit tests (state machine, alerts, longcontrol, following distance, leads, cruise speed, navd)
      openpilotCoreTests =
        pkgs.runCommand "openpilot-core-tests"
          {
            nativeBuildInputs = [ (hostTestPythonFor stacks.upstream) ];
          }
          ''
            host="${stacks.upstream.openpilot-host { }}"
            export HOME="$TMPDIR"
            pytest -v -o cache_dir=/tmp/pytest-cache \
              "$host/openpilot/selfdrive/selfdrived/tests/test_state_machine.py" \
              "$host/openpilot/selfdrive/selfdrived/tests/test_alertmanager.py" \
              "$host/openpilot/selfdrive/selfdrived/tests/test_alerts.py" \
              "$host/openpilot/selfdrive/controls/tests/test_longcontrol.py" \
              "$host/openpilot/selfdrive/controls/tests/test_following_distance.py" \
              "$host/openpilot/selfdrive/controls/tests/test_leads.py" \
              "$host/openpilot/selfdrive/car/tests/test_cruise_speed.py" \
              "$host/openpilot/selfdrive/navigation/tests/test_navigation.py" 2>&1 | tee $out
            # with the vehicle patches (Early E2E: mapsd)
            host="${stacks.nixpilot.openpilot-host { }}"
            ${hostTestPythonFor stacks.nixpilot}/bin/pytest -v -o cache_dir=/tmp/pytest-cache-ascent \
              "$host/openpilot/selfdrive/navigation/tests/test_navigation.py" 2>&1 | tee -a $out
          '';

      # Verify content-addressed panda-fw determinism:
      # - Patchsets with identical panda + opendbc/safety C code (upstream vs mainline-pix)
      #   must produce bit-for-bit identical panda_h7.bin.signed, bootstub.panda_h7.bin, and version.
      # - Patchsets with different opendbc/safety C code (upstream vs nixpilot vs subaru-gen2-long)
      #   must produce distinct versions and signatures so pandad.py's live Panda.up_to_date() always triggers a reflash.
      pandaFwDeterminismCheck = pkgs.runCommand "panda-fw-determinism" { } ''
        up=${stacks.upstream.panda-fw}
        pix=${stacks.mainline-pix.panda-fw}
        sng=${stacks.nixpilot.panda-fw}
        long=${ascentLongStack.panda-fw}

        for f in panda_h7.bin.signed bootstub.panda_h7.bin version; do
          cmp -s "$up/$f" "$pix/$f" || {
            echo "FAIL: upstream and mainline-pix differ in $f" >&2
            exit 1
          }
        done

        for pair in "upstream:$up ascent-sng:$sng" "upstream:$up ascent-long:$long" "ascent-sng:$sng ascent-long:$long"; do
          set -- $pair
          n1=''${1%%:*}; p1=''${1#*:}
          n2=''${2%%:*}; p2=''${2#*:}
          if cmp -s "$p1/panda_h7.bin.signed" "$p2/panda_h7.bin.signed"; then
            echo "FAIL: $n1 and $n2 unexpectedly share identical panda_h7.bin.signed" >&2
            exit 1
          fi
          if cmp -s "$p1/version" "$p2/version"; then
            echo "FAIL: $n1 and $n2 unexpectedly share identical version" >&2
            exit 1
          fi
        done

        {
          echo "upstream/pix: $(cat "$up/version")"
          echo "ascent-sng:   $(cat "$sng/version")"
          echo "ascent-long:  $(cat "$long/version")"
        } | tee $out
      '';

      # Method (0) regression check: runs the real openpilot/deploy/deploy.sh offline inside the
      # sandbox against local bare repos, verifies idempotency, gitlink / vendored handling,
      # .gitmodules rewriting, `git clone --recurse-submodules`, and static AArch64 helper ELFs.
      mkDeployMethod0Check =
        psName:
        let
          b = stacks.${psName};
          ps = patchsets.${psName};
        in
        pkgs.runCommand "deploy-method0-${psName}"
          {
            nativeBuildInputs = with pkgs; [
              bash
              binutils
              coreutils
              git
              jq
              python3
            ];
          }
          ''
            set -euo pipefail
            export HOME="$TMPDIR/home"
            mkdir -p "$HOME" "$TMPDIR/upstreams" "$TMPDIR/pushed" "$TMPDIR/gitcache"
            export GIT_AUTHOR_NAME="nixpilot-test"
            export GIT_AUTHOR_EMAIL="test@nixpilot.invalid"

            # Synthesize local bare upstream repos with real commit SHAs matching the manifest structure
            sub_revs_json="{}"
            local_args=()
            while IFS=$'\t' read -r name path; do
              [ -z "$name" ] && continue
              repo="$TMPDIR/upstreams/$name.git"
              git init -q --bare "$repo"
              wt="$TMPDIR/wt-$name"
              mkdir -p "$wt"
              echo "base-$name" > "$wt/README"
              idx=$(mktemp -u)
              GIT_DIR="$repo" GIT_INDEX_FILE="$idx" git read-tree --empty
              GIT_DIR="$repo" GIT_WORK_TREE="$wt" GIT_INDEX_FILE="$idx" git add -A -f .
              t=$(GIT_DIR="$repo" GIT_INDEX_FILE="$idx" git write-tree)
              rm -f "$idx"
              rev=$(GIT_DIR="$repo" GIT_COMMITTER_NAME="nixpilot-test" GIT_COMMITTER_EMAIL="test@nixpilot.invalid" git commit-tree "$t" -m "upstream base")
              git --git-dir="$repo" update-ref refs/heads/master "$rev"
              sub_revs_json=$(jq --arg n "$name" --arg r "$rev" '. + {($n): $r}' <<<"$sub_revs_json")
              local_args+=(--local-upstream "$name=$repo")
            done < <(jq -r '.submodules[] | "\(.name)\t\(.path)"' ${b.deploy-manifest})

            op_repo="$TMPDIR/upstreams/openpilot.git"
            git init -q --bare "$op_repo"
            op_wt="$TMPDIR/wt-openpilot"
            mkdir -p "$op_wt"
            echo "upstream-base" > "$op_wt/README"
            op_idx=$(mktemp -u)
            GIT_DIR="$op_repo" GIT_INDEX_FILE="$op_idx" git read-tree --empty
            GIT_DIR="$op_repo" GIT_WORK_TREE="$op_wt" GIT_INDEX_FILE="$op_idx" git add -A -f .
            while IFS=$'\t' read -r name path; do
              [ -z "$name" ] && continue
              r=$(jq -r --arg n "$name" '.[$n]' <<<"$sub_revs_json")
              GIT_DIR="$op_repo" GIT_INDEX_FILE="$op_idx" git update-index --add --cacheinfo "160000,$r,$path"
            done < <(jq -r '.submodules[] | "\(.name)\t\(.path)"' ${b.deploy-manifest})
            op_t=$(GIT_DIR="$op_repo" GIT_INDEX_FILE="$op_idx" git write-tree)
            rm -f "$op_idx"
            op_rev=$(GIT_DIR="$op_repo" GIT_COMMITTER_NAME="nixpilot-test" GIT_COMMITTER_EMAIL="test@nixpilot.invalid" git commit-tree "$op_t" -m "upstream openpilot base")
            git --git-dir="$op_repo" update-ref refs/heads/master "$op_rev"
            local_args+=(--local-upstream "openpilot=$op_repo")

            jq --arg op_rev "$op_rev" --argjson sub_revs "$sub_revs_json" '
              .openpilot.rev = $op_rev |
              .submodules |= map(.rev = $sub_revs[.name])
            ' ${b.deploy-manifest} > "$TMPDIR/manifest.json"

            # Run 1: full Method (0) deploy using --fork override
            bash ${../openpilot/deploy/deploy.sh} "$TMPDIR/manifest.json" \
              --fork testuser \
              --cache-dir "$TMPDIR/gitcache" \
              --local-target-dir "$TMPDIR/pushed" \
              "''${local_args[@]}"

            head1=$(git --git-dir="$TMPDIR/pushed/openpilot.git" rev-parse "refs/heads/${psName}")

            # Run 2: idempotency check (must reuse identical commit SHA)
            bash ${../openpilot/deploy/deploy.sh} "$TMPDIR/manifest.json" \
              --fork testuser \
              --cache-dir "$TMPDIR/gitcache" \
              --local-target-dir "$TMPDIR/pushed" \
              "''${local_args[@]}"

            head2=$(git --git-dir="$TMPDIR/pushed/openpilot.git" rev-parse "refs/heads/${psName}")
            test "$head1" = "$head2" || { echo "FAIL: deploy.sh not idempotent ($head1 != $head2)" >&2; exit 1; }

            # Verify fresh recursive clone works (exact installer.comma.ai git workflow)
            git -c protocol.file.allow=always clone -q --recurse-submodules --branch "${psName}" \
              "$TMPDIR/pushed/openpilot.git" "$TMPDIR/cloned"

            test -x "$TMPDIR/cloned/launch_openpilot.sh"
            bash -n "$TMPDIR/cloned/launch_openpilot.sh"
            grep -q "^scons:${psName} " "$TMPDIR/cloned/git_src_commit"

            # Verify bundled static AArch64 tailscaled (and nix if bootstrapNix)
            readelf -h "$TMPDIR/cloned/.nixpilot/tailscaled" | grep -q 'Machine:.*AArch64'
            ! readelf -l "$TMPDIR/cloned/.nixpilot/tailscaled" | grep -q 'INTERP'
            ${lib.optionalString ps.bootstrapNix ''
              readelf -h "$TMPDIR/cloned/.nixpilot/nix" | grep -q 'Machine:.*AArch64'
              ! readelf -l "$TMPDIR/cloned/.nixpilot/nix" | grep -q 'INTERP'
            ''}

            echo "OK deploy-method0-${psName}: commit=$head1 vendored=${lib.boolToString ps.vendored} clone=ok" | tee $out
          '';

      # Method (1) (+ Method 2 os-branch) regression check:
      # Verifies nix-branch-<ps> has ZERO /nix/store symlinks (critical for mkDeviceOverlay),
      # valid launcher/setup scripts, compile_qcom_models.py --dry-run, os-branch.nix agnos.json
      # & AGNOS_VERSION wiring (using a lightweight synthetic manifest so we don't build a 2.8 GB
      # ext4 system image), and offline deploy.sh --tree commit, idempotency, and clone.
      mkDeployMethod1Check =
        psName:
        let
          b = stacks.${psName};
          nixBranch = b.nix-branch;
          mockManifest = pkgs.runCommand "mock-agnos-manifest-${psName}" { } ''
            mkdir -p $out
            echo "99.99-test" > $out/VERSION
            echo '[{"name":"system","size":1024,"hash":"deadbeef","url":"https://example.invalid/system.img.xz"}]' > $out/agnos.json
          '';
          osBranch = pkgs.callPackage ../openpilot/deploy/os-branch.nix {
            name = "${psName}-test";
            branch = nixBranch;
            manifest = mockManifest;
          };
        in
        pkgs.runCommand "deploy-method1-${psName}"
          {
            nativeBuildInputs = with pkgs; [
              bash
              binutils
              coreutils
              git
              jq
              python3
            ];
          }
          ''
            set -euo pipefail
            export HOME="$TMPDIR/home"
            mkdir -p "$HOME" "$TMPDIR/upstreams" "$TMPDIR/pushed" "$TMPDIR/gitcache"
            export GIT_AUTHOR_NAME="nixpilot-test"
            export GIT_AUTHOR_EMAIL="test@nixpilot.invalid"

            # 1. Verify ZERO /nix/store symlinks exist in nix-branch or os-branch
            python3 - ${nixBranch} ${osBranch} <<'PY'
            import os, sys
            for root in sys.argv[1:]:
                bad = []
                for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                    for name in dirnames + filenames:
                        p = os.path.join(dirpath, name)
                        if os.path.islink(p):
                            target = os.readlink(p)
                            if target.startswith("/nix/store"):
                                bad.append((p, target))
                if bad:
                    print(f"FAIL: found {len(bad)} /nix/store symlinks in {root}:", bad[:5], file=sys.stderr)
                    sys.exit(1)
            PY

            # 2. Structural & syntax checks on nix-branch
            test -f ${nixBranch}/prebuilt
            test -x ${nixBranch}/launch_openpilot.sh
            test -x ${nixBranch}/.nixpilot/setup.sh
            test -x ${nixBranch}/.nixpilot/bootstrap-tailscale.sh
            test -x ${nixBranch}/.nixpilot/compile_qcom_models.py
            bash -n ${nixBranch}/launch_openpilot.sh
            bash -n ${nixBranch}/.nixpilot/setup.sh
            bash -n ${nixBranch}/.nixpilot/bootstrap-tailscale.sh
            readelf -h ${nixBranch}/.nixpilot/nix | grep -q 'Machine:.*AArch64'
            ! readelf -l ${nixBranch}/.nixpilot/nix | grep -q 'INTERP'
            grep -q "^nix-branch:${psName} " ${nixBranch}/git_src_commit

            # 3. Verify compile_qcom_models.py --dry-run works directly on nix-branch (read-only)
            PYTHONDONTWRITEBYTECODE=1 python3 ${nixBranch}/.nixpilot/compile_qcom_models.py --dry-run ${nixBranch}

            # 4. Verify Method (2) os-branch layered on top of nix-branch
            jq -e 'type == "array" and length > 0' ${osBranch}/openpilot/common/hardware/comma/agnos.json >/dev/null
            os_ver=$(< ${osBranch.manifest}/VERSION)
            grep -qF "AGNOS_VERSION=\"$os_ver\"" ${osBranch}/launch_env.sh
            if [ -L ${osBranch}/system/hardware/comma/agnos.json ]; then
              cmp -s ${osBranch}/system/hardware/comma/agnos.json ${osBranch.manifest}/agnos.json
            fi

            # 5. Exercise deploy.sh --tree (Method 1 branch commit & idempotency) offline
            op_repo="$TMPDIR/upstreams/openpilot.git"
            git init -q --bare "$op_repo"
            op_wt="$TMPDIR/wt-openpilot"
            mkdir -p "$op_wt"
            echo "upstream-base" > "$op_wt/README"
            op_idx=$(mktemp -u)
            GIT_DIR="$op_repo" GIT_INDEX_FILE="$op_idx" git read-tree --empty
            GIT_DIR="$op_repo" GIT_WORK_TREE="$op_wt" GIT_INDEX_FILE="$op_idx" git add -A -f .
            op_t=$(GIT_DIR="$op_repo" GIT_INDEX_FILE="$op_idx" git write-tree)
            rm -f "$op_idx"
            op_rev=$(GIT_DIR="$op_repo" GIT_COMMITTER_NAME="nixpilot-test" GIT_COMMITTER_EMAIL="test@nixpilot.invalid" git commit-tree "$op_t" -m "upstream base")
            git --git-dir="$op_repo" update-ref refs/heads/master "$op_rev"
            jq --arg op_rev "$op_rev" '.openpilot.rev = $op_rev' ${b.deploy-manifest} > "$TMPDIR/manifest.json"

            bash ${../openpilot/deploy/deploy.sh} "$TMPDIR/manifest.json" \
              --tree ${nixBranch} \
              --branch "${psName}-nix" \
              --fork testuser \
              --cache-dir "$TMPDIR/gitcache" \
              --local-upstream "openpilot=$op_repo" \
              --local-target-dir "$TMPDIR/pushed"

            head1=$(git --git-dir="$TMPDIR/pushed/openpilot.git" rev-parse "refs/heads/${psName}-nix")

            # Run 2: idempotency check (must reuse identical commit SHA)
            bash ${../openpilot/deploy/deploy.sh} "$TMPDIR/manifest.json" \
              --tree ${nixBranch} \
              --branch "${psName}-nix" \
              --fork testuser \
              --cache-dir "$TMPDIR/gitcache" \
              --local-upstream "openpilot=$op_repo" \
              --local-target-dir "$TMPDIR/pushed"

            head2=$(git --git-dir="$TMPDIR/pushed/openpilot.git" rev-parse "refs/heads/${psName}-nix")
            test "$head1" = "$head2" || { echo "FAIL: deploy.sh --tree not idempotent ($head1 != $head2)" >&2; exit 1; }

            # Free gitcache before shallow clone so /build tmpfs stays lean
            rm -rf "$TMPDIR/gitcache"
            git clone -q --depth=1 --branch "${psName}-nix" "file://$TMPDIR/pushed/openpilot.git" "$TMPDIR/cloned-nix"
            test -f "$TMPDIR/cloned-nix/prebuilt"
            test -x "$TMPDIR/cloned-nix/launch_openpilot.sh"

            echo "OK deploy-method1-${psName}: commit=$head1 os_ver=$os_ver symlinks=clean" | tee $out
          '';

      # End-to-end aarch64 QEMU/OVMF UEFI boot test:
      # 1. OVMF runs our compiled LinuxLoader.efi (the exact PE/COFF inside abl-uefi-chainloader.img)
      # 2. LinuxLoader.efi locates \EFI\systemd\systemd-bootaa64.efi on the FAT32 ESP and chainloads it
      # 3. Unmodified upstream systemd-bootaa64.efi decrements boot counting (+3 -> +2-1) on the ESP
      # 4. Linux 7.3 agnos-mainline kernel boots via CONFIG_EFI_STUB=y and reaches early kernel console
      uefiAblBootTest =
        let
          kernel = npPkgsDevice.agnosMainlineKernel;
          chainloader = npPkgsDevice.abl-uefi-chainloader;
          sdBoot = "${pkgsDevice.systemd}/lib/systemd/boot/efi/systemd-bootaa64.efi";
          ovmf = "${pkgsDevice.OVMF.fd}/FV/QEMU_EFI.fd";
        in
        pkgs.runCommand "uefi-abl-boot-test"
          {
            nativeBuildInputs = [
              pkgs.qemu
              pkgs.dosfstools
              pkgs.mtools
              pkgs.gptfdisk
              pkgs.python3
            ];
          }
          ''
            set -euo pipefail
            # Build a 64 MiB GPT disk with a single FAT32 ESP (type EF00)
            truncate -s 64M esp-disk.img
            sgdisk -o -n 1:2048:0 -t 1:EF00 -c 1:cache esp-disk.img
            # Format the partition slice (offset 1 MiB, size 62 MiB) as FAT32
            truncate -s 62M esp-part.img
            mkfs.vfat -F 32 -n ESP esp-part.img

            mmd -i esp-part.img ::/EFI ::/EFI/BOOT ::/EFI/systemd ::/EFI/nixos ::/loader ::/loader/entries
            mcopy -i esp-part.img ${chainloader}/LinuxLoader.efi ::/EFI/BOOT/BOOTAA64.EFI
            mcopy -i esp-part.img ${sdBoot} ::/EFI/systemd/systemd-bootaa64.efi
            mcopy -i esp-part.img ${kernel}/Image ::/EFI/nixos/Image

            cat <<'EOF' > loader.conf
            timeout 0
            default nixos-*
            EOF
            mcopy -i esp-part.img loader.conf ::/loader/loader.conf

            cat <<'EOF' > nixos-good.conf
            title NixOS Blessed Fallback
            sort-key nixos
            version 1
            linux /efi/nixos/Image
            options console=ttyAMA0,115200n8 earlycon=pl011,0x09000000 panic=-1
            EOF
            mcopy -i esp-part.img nixos-good.conf ::/loader/entries/nixos-good.conf

            cat <<'EOF' > nixos-new.conf
            title NixOS Candidate
            sort-key nixos
            version 2
            linux /efi/nixos/Image
            options console=ttyAMA0,115200n8 earlycon=pl011,0x09000000 panic=-1
            EOF
            mcopy -i esp-part.img nixos-new.conf ::/loader/entries/nixos-new+3.conf

            dd if=esp-part.img of=esp-disk.img bs=1M seek=1 conv=notrunc status=none

            # Boot QEMU aarch64 + OVMF and stop as soon as Linux 7.3 prints its banner (or timeout 90s)
            python3 - <<'PY'
            import subprocess, sys, time

            cmd = [
              "qemu-system-aarch64",
              "-machine", "virt",
              "-cpu", "cortex-a57",
              "-m", "1024",
              "-nographic",
              "-no-reboot",
              "-bios", "${ovmf}",
              "-drive", "file=esp-disk.img,format=raw,if=virtio",
            ]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            log_lines = []
            deadline = time.monotonic() + 90.0
            seen_chainload = False
            seen_linux = False
            try:
              while time.monotonic() < deadline:
                line = proc.stdout.readline()
                if not line:
                  if proc.poll() is not None:
                    break
                  continue
                log_lines.append(line)
                if "nixpilot ABL: chainloading" in line:
                  seen_chainload = True
                if "Linux version 7." in line or "Booting Linux on physical CPU" in line:
                  seen_linux = True
                  break
            finally:
              proc.terminate()
              try:
                proc.wait(timeout=5)
              except subprocess.TimeoutExpired:
                proc.kill()

            log_text = "".join(log_lines)
            open("qemu.log", "w").write(log_text)
            if not (seen_chainload and seen_linux):
              print(log_text, file=sys.stderr)
              raise SystemExit(
                f"FAIL: chainload={seen_chainload} linux={seen_linux}"
              )
            PY

            # Extract the ESP partition back out and verify systemd-boot decremented +3 -> +2-1
            dd if=esp-disk.img of=esp-part-after.img bs=1M skip=1 count=62 status=none
            mdir -i esp-part-after.img ::/loader/entries | tee entries-after.txt
            grep -qi "nixos-new+2-1.conf" entries-after.txt || {
              echo "FAIL: expected systemd-boot to decrement nixos-new+3.conf -> nixos-new+2-1.conf" >&2
              cat entries-after.txt >&2
              exit 1
            }

            {
              echo "UEFI ABL -> systemd-boot -> bootCounting (+3 -> +2-1) -> Linux 7.3 EFI_STUB: PASS"
              grep -E "nixpilot ABL:|EFI stub:|Linux version" qemu.log | head -n 10
              cat entries-after.txt
            } | tee $out
          '';

      deployRegressionChecks = {
        deploy-method0-upstream = mkDeployMethod0Check "upstream";
        deploy-method0-starpilot = mkDeployMethod0Check "starpilot";
        deploy-method0-nixpilot = mkDeployMethod0Check "nixpilot";
        deploy-method1-upstream = mkDeployMethod1Check "upstream";
        deploy-method1-starpilot = mkDeployMethod1Check "starpilot";
        deploy-method1-nixpilot = mkDeployMethod1Check "nixpilot";
        nix-branch-test-upstream = stacks.upstream.nix-branch-test;
      };
    in
    {
      checks =
        flatten (
          b:
          {
            inherit (b)
              opendbc-safety-tests
              opendbc-misra
              opendbc-car-tests
              panda-fw
              openpilot-src
              ;
            panda-renode-test = pandaRenodeTest b;
          }
          // lib.optionalAttrs (b ? mapd-preflight) {
            inherit (b) mapd-preflight;
          }
          // lib.optionalAttrs (b ? bundles-preflight) {
            inherit (b) bundles-preflight;
          }
        )
        // invalidCompatChecks
        // vehicleModuleChecks
        // bootImgChecks
        // cameraBackendChecks
        // deployRegressionChecks
        // {
          gpu-isp-math-test-mainline-pix = gpuIspMathTest;
          openpilot-capability-check = capabilityCheck;
          # The unit tests of the crate, and its patches (the device build is a cross build without tests)
          nixos-init-direct-test = npPkgs.nixos-init-direct;
          xbl-uboot-capsule-test = pkgs.callPackage ../tests/device-vm/xbl-uboot-capsule.nix {
            inherit (npPkgsDevice) xbl-uboot;
          };
          nav-bridge-test = navBridgeTest;
          dashcam-viewer-test = dashcamViewerTest;
          panda-enum-control-test = pandaEnumControlTest;
          cruise-switch-test = cruiseSwitchTest;
          cruise-switch-can-firmware-test = cruiseSwitchCanFirmwareTest;
          cruise-switch-can-board-test = cruiseSwitchCanBoardTest;
          cruise-switch-can-checks-test = cruiseSwitchCanChecksTest;
          blendful-test = blendfulTest;
          early-e2e-test = earlyE2ETest;
          lateral-maneuvers-test = lateralManeuversTest;
          sim-viewer-test = simViewerTest;
          drive-index-test = driveIndexTest;
          drive-analyze-test = driveAnalyzeTest;
          open-wifi-test = openWifiTest;
          subaru-auto-lock-test = subaruAutoLockTest;
          modem-data-check-test = modemDataCheckTest;
          wifi-fallback-test = wifiFallbackTest;
          python-tree-test = pythonTreeTest;
          python-bytecode-check = pythonBytecodeCheck;
          controlsd-mads-card-test = controlsdMadsCardTest;
          modeld-turn-blend-test = modeldTurnBlendTest;
          tinygrad-ioctl-eintr-test = tinygradIoctlEintrTest;
          driving-stack-properties-test = drivingStackPropertiesTest;
          driving-stack-smt-test = drivingStackSmtTest;
          driving-stack-tier1-test = drivingStackTier1Test;
          driving-stack-tier2-test = drivingStackTier2Test;
          driving-stack-mutation-test = drivingStackMutationTest;
          subaru-safety-cbmc-check = subaruSafetyCbmcCheck;
          ascent-longitudinal-test = ascentLongitudinalTest;
          opendbc-safety-tests-subaru-gen2-long = ascentLongStack.opendbc-safety-tests;
          opendbc-car-tests-subaru-gen2-long = ascentLongStack.opendbc-car-tests;
          opendbc-misra-subaru-gen2-long = ascentLongStack.opendbc-misra;
          ascent-route-replay-test = ascentRouteReplayTest;
          aa-sender-test = aaSenderTest;
          mapd-profiles-test = mapdProfilesTest;
          dsp-vision-test = dspVisionTest;
          dsp-vision-nixos-check = dspVisionNixosCheck;
          jetlink-test = jetlinkTest;
          jetlink-nixos-check = jetlinkNixosCheck;
          low-latency-controls-test = lowLatencyControlsTest;
          nixpilot-ui-test = nixpilotUiTest;
          nixpilot-ui-clippy = nixpilotUiHost.clippy;
          nixpilot-ui-clippy-aarch64 = nixpilotUiDevice.clippy;
          nixpilot-ui-deny = nixpilotUiHost.deny;
          nixpilot-controls-clippy = npPkgs.nixpilot-controls.clippy;
          nixpilot-controls-deny = npPkgs.nixpilot-controls.deny;
          openpilot-core-tests = openpilotCoreTests;
          panda-fw-determinism = pandaFwDeterminismCheck;
          uefi-abl-boot-test = uefiAblBootTest;
        };
    };
}
