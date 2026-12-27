# Selectable forks, platform patchsets, and optional vehicle patchsets.
#
# Each patchset selects a source and ordered patch list for each component (openpilot/components.nix).
# Components not named use the pinned upstream input without patches.
#
# Options:
#   kind           category: "reference" | "fork" | "platform" | "vehicle"
#   fork           GitHub owner that `nix run .#deploy-<patchset>` pushes to
#   nixCache       binary cache URL for `deploy-nix` (default: https://<fork>.cachix.org)
#   vendored       true if submodules live as directories inside one monorepo tree (e.g. StarPilot)
#   mapd           true to build StarPilot's Go map service from source (pkgs/starpilot/mapd.nix)
#   bundles        true to build StarPilot's vendored runtime programs from source (pkgs/starpilot/bundles.nix)
#   pythonPackages extra Python packages (p: [ ... ]) added by the fork on top of openpilot/python-env.nix
#   extraSubmodules additional submodules ({ <name> = { path, src, repo }; }) beyond openpilot/components.nix
#   agnosManifest  optional agnos.json override (null: use the fork tree's own agnos.json)
#   bootstrapNix   true to bundle static aarch64 nix + boot mount hook in Method (0) source branch
#   deviceKernel   "agnos" (downstream 4.9, ION), "vamos" (mainline 7.3), or "agnos-mainline" (Linux 7.3 mici)
#   osCamera       camera driver for deviceKernel (checked against os/modules/compat.nix)
#   osDevice       comma device board type: "mici" (comma four, default) or "tizi" (comma 3X)
#   baseDevicePatchset optional patchset whose compiled openpilot-device tree is reused via a thin overlay
#                  (for vehicle/feature variants that only change opendbc and/or panda)
#
# To try a different fork temporarily:
#   nix build .#panda-fw-upstream --override-input opendbc git+https://github.com/<owner>/opendbc?rev=<rev>
{
  inputs,
  lib,
  pkgs,
  components,
  vehicles ? import ./vehicles { inherit lib; },
}:
let
  exampleAscent = import ../examples/ascent-2023 { inherit lib; };
  compat = import ../os/modules/compat.nix;

  mkPatchset =
    ps:
    let
      vehicle = ps.vehicle or null;
      deviceKernel = ps.deviceKernel or "agnos";
      kernelCompat =
        assert lib.assertMsg (compat ? ${deviceKernel})
          "unknown deviceKernel \"${deviceKernel}\" (allowed: ${lib.concatStringsSep ", " (lib.attrNames compat)})";
        compat.${deviceKernel};
      osCamera = ps.osCamera or kernelCompat.default;
      osDevice = ps.osDevice or "mici";
    in
    assert lib.assertMsg (lib.elem osCamera kernelCompat.cameras)
      "osCamera \"${osCamera}\" is not supported by deviceKernel \"${deviceKernel}\" (allowed: ${lib.concatStringsSep ", " kernelCompat.cameras})";
    assert lib.assertMsg (lib.elem osDevice kernelCompat.devices)
      "osDevice \"${osDevice}\" is not supported by deviceKernel \"${deviceKernel}\" (supported devices: ${lib.concatStringsSep ", " kernelCompat.devices})";
    {
      kind = ps.kind or "reference";
      fork = ps.fork or null;
      inherit vehicle;
      vendored = ps.vendored or false;
      mapd = ps.mapd or false;
      bundles = ps.bundles or false;
      pythonPackages = ps.pythonPackages or (_: [ ]);
      extraSubmodules = ps.extraSubmodules or { };
      agnosManifest = ps.agnosManifest or null;
      bootstrapNix = ps.bootstrapNix or false;
      inherit
        deviceKernel
        osCamera
        osDevice
        ;
      osMapd = ps.osMapd or (if vehicle != null then vehicle.os.mapd else false);
      osMapdRegion = ps.osMapdRegion or (if vehicle != null then vehicle.os.mapdRegion else null);
      osQcomBuilder = ps.osQcomBuilder or (if vehicle != null then vehicle.os.qcomBuilder else false);
      baseDevicePatchset = ps.baseDevicePatchset or null;
    }
    // lib.optionalAttrs (ps ? nixCache) { inherit (ps) nixCache; }
    // lib.optionalAttrs (ps ? nixCachePublicKey) { inherit (ps) nixCachePublicKey; }
    // lib.mapAttrs (
      name: _:
      let
        compIn = ps.${name} or { };
        vPatches = if vehicle != null then vehicle.patches.${name} or [ ] else [ ];
        vPostPatch = if vehicle != null then vehicle.postPatch.${name} or "" else "";
        c = {
          src = compIn.src or inputs.${name};
          repo = compIn.repo or components.${name}.repo;
          patches = (compIn.patches or [ ]) ++ vPatches ++ (compIn.extraPatches or [ ]);
          postPatch = lib.concatStringsSep "\n" (
            lib.filter (s: s != "") [
              vPostPatch
              (compIn.postPatch or "")
            ]
          );
        };
      in
      # vendored: the submodules are directories of the openpilot tree, not forks of their own
      c
      // {
        modified =
          !(ps.vendored or false && name != "openpilot")
          && (
            c.patches != [ ]
            || c.postPatch != ""
            || (c.repo == components.${name}.repo && c.src.outPath != inputs.${name}.outPath)
          );
      }
    ) components;

  # All *.patch files in dir, in file-name order (0001-, 0002-, ...), shared with vehicle modules.
  inherit (vehicles.ascent-2023) patchesIn;

  # A commit of github:<owner>/<repo> that applies to the pinned source without changes
  githubCommit =
    repo: rev: hash:
    pkgs.fetchpatch {
      name = "${lib.replaceStrings [ "/" ] [ "-" ] repo}-${lib.substring 0 8 rev}.patch";
      url = "https://github.com/${repo}/commit/${rev}.patch";
      inherit hash;
    };

  # A fork with its submodules vendored in its tree (no .gitmodules): each component is its directory
  vendoredFrom =
    src:
    lib.mapAttrs (_name: c: {
      src =
        if c.path == null then
          src
        else
          {
            outPath = "${src}/${c.path}";
            inherit (src) rev lastModified;
          };
    }) components;

  # Angle LKAS stack, commaai/opendbc #3945-#3949 (elkoled), branches subaru-es-status ->
  # subaru-angle-safety -> -control -> -release -> -filter, one commit each.
  # The safety commit conflicts with the pinned opendbc, so the rebased version is vendored.
  elkoledAngleLkas = [
    # subaru-es-status: Subaru: use ES_Status for angle LKAS cruise state
    (githubCommit "commaai/opendbc" "e61eb0036c96f072a7d5694b54c6a44943ff5bc7"
      "sha256-hUDLjm3f3h+RrWkWeQljYK7cTqj+dFBm+DuVzsE0cvQ="
    )
    # subaru-angle-safety: Subaru: angle LKAS safety (rebased d20e588b)
    ./vehicles/ascent-2023/opendbc/elkoled-3946-angle-LKAS-safety-rebased.patch
    # subaru-angle-control: Subaru: angle LKAS control
    (githubCommit "commaai/opendbc" "b6beb9f74e2a14795e1a59223bb5d425c9c7e048"
      "sha256-cQtlK0+iabyIahX0epQU1d94w8WVXyMRSywb1iEClU4="
    )
    # subaru-angle-release: Subaru: wait for driver release before angle steering
    (githubCommit "commaai/opendbc" "a23b3deb4d24565a905b0b1b762c187848d5f9e8"
      "sha256-HhevIZs4rnEsA7bcmR8thKPtifNYltPpvF/UjHyET1Y="
    )
    # subaru-angle-filter: Subaru: filter angle steering at low speed
    (githubCommit "commaai/opendbc" "68c83ccc142187cc0a211725be7317fa9a93cfa1"
      "sha256-/kSqgYQ29kqsXv67S+MdwZF4TO0u8aXhO4nuBLzGnRg="
    )
  ];

  # Surgical upstream openpilot bugfixes & low-risk hardening PRs (all single-commit, clean apply).
  upstreamOpenpilotFixes = [
    # commaai/openpilot #39681: avoid locationdTemporaryError at startup
    (githubCommit "commaai/openpilot" "628538f1f31e6b3c12daab58d7510bea82d22c92"
      "sha256-GOgkYpXz3ldj97r766iUurvOTzKSRXZScwaJXp6yl3k="
    )
    # commaai/openpilot #39690: set ControlsReady in passive mode so panda exits ELM327
    (githubCommit "commaai/openpilot" "bc8ac34654c3f998c43ca879850b78ca8e37ef00"
      "sha256-yO/fslXSXYtaOg1E+8xdAYNuOl8YbRMI/I4ien7so4w="
    )
    # commaai/openpilot #39693: prevent NaN from latching a_cruise in longitudinal_planner
    (githubCommit "commaai/openpilot" "f3d5abbe5885278f5f423b5921e773feca5810fa"
      "sha256-zC51U4GZjRq9QMeLc4Sgf8OJ8S+BUs1bK2JL2vBIPUc="
    )
    # commaai/openpilot #39694: recreate acados solver on reset to recover from QP failures
    (githubCommit "commaai/openpilot" "40bb2582d9f58ca1cc42c82754bdd30999db7555"
      "sha256-afnGc0pWhupk+w7PDoHwS+YDW8T0Lhvb8891NUGjZ0g="
    )
    # commaai/openpilot #39695: check covariance finiteness and refresh P after NaN reset in paramsd
    (githubCommit "commaai/openpilot" "61c24fe5ecee79b869f2a5ae75cea70aedf59d7e"
      "sha256-xuhbo7QRUqxxj+zZy+tJVdODvrlqoXprFodgr4n+IR4="
    )
    # commaai/openpilot #39639: replay newer IMU readings once per camera frame in locationd
    (githubCommit "commaai/openpilot" "772a2319243d7ea7ba668e6001a09443545ed8a0"
      "sha256-ZlkheTNheGsZ2N+/BpIEasjIjfbBe+04GrKrs4UhDms="
    )
    # commaai/openpilot #39659: don't miss short steeringPressed/latActive events in torqued/lagd
    (githubCommit "commaai/openpilot" "19099e0f9c13ef36b27e0bd676c32f7fde022fdc"
      "sha256-D7E7ligM87eEbbe3ia4IjWrHEe7VroPDYvsO6RxbtOU="
    )
    # commaai/openpilot #39680: reuse ZSTD_CStream across segment rotations in loggerd
    (githubCommit "commaai/openpilot" "7b10c8ea2d8f841061ab4f709501cff3da79817c"
      "sha256-TNbefwMDkMCB52Q1dsA+KbBZPh19hy2DK64045kFuvA="
    )
    # commaai/openpilot #39697: clear transient button fields on stale carState in selfdrived
    (githubCommit "commaai/openpilot" "8ee32e9b58d538a1cebdc2125ef1fc0b57c8e1f9"
      "sha256-BozjYuAwh3Q+oaIV0R8YFOsuaF91iBevEAqwn4rk8ow="
    )
    # commaai/openpilot #39698: disable preEnabled on SOFT_DISABLE events
    (githubCommit "commaai/openpilot" "25a1ac8f26f41b852129d6d2e14933c4a46cd3ee"
      "sha256-TWYsEDXn7Mn5ruSUVB8sjMYFRUzhN2AUCNunwvuB0og="
    )
  ];

  # Upstream opendbc Subaru fixes applied on top of elkoled's angle-LKAS stack.
  upstreamOpendbcSubaruFixes = [
    # commaai/opendbc #4128: don't raise wrongGear in CVT manual (paddle-shift) mode
    (githubCommit "commaai/opendbc" "a748b0a42c18f85b37f4664bb2328ae81c9cfb38"
      "sha256-DIUWDGE3eHphJpM6YXOXxRLKUe/6O8uEnZZ5Og8SplU="
    )
    # commaai/opendbc #3957: fuzzy match incomplete EyeSight fwdCamera FW on cold startup (values.py only)
    (pkgs.fetchpatch {
      name = "commaai-opendbc-0fe79044.patch";
      url = "https://github.com/commaai/opendbc/commit/0fe790443a616089c4ebe9271ee08a264c8ce916.patch";
      includes = [ "opendbc/car/subaru/values.py" ];
      hash = "sha256-iCNjot3kQPj60hKLiNEbTMRc1N0/9mS1mLwQAxWc9UY=";
    })
  ];

  # Surgical upstream panda fixes (harness orientation tie & permanent fault silent lock)
  # plus hardware-preloaded TIM1/TIM8 0.1 ms FSYNC period control (0xe9) for safe camera-CAN PLL.
  upstreamPandaFixes = [
    # commaai/panda #2540: keep previous orientation on equal SBU voltages
    (githubCommit "commaai/panda" "425e9658b42246035899e07888389468bd84e93d"
      "sha256-afl5eLnhJ5BBaVKlClzTdHVXh3u+f1qJFT2mF41O4PU="
    )
    # commaai/panda #2537: keep permanent faults in silent mode
    (githubCommit "commaai/panda" "7224856d80d3a831006eed093a7b2071552d8398"
      "sha256-Rb6evOOhlhWKzulIGi+6MpzFYRAg5EP+w2VE435y2r8="
    )
    ./features/low-latency-controls/panda/0001-clock-source-arpe-tenths-ms.patch
    ./features/low-latency-controls/panda/0002-recover-transient-can-irq-rate-fault.patch
  ];

  # Suburbazine Linux 7.3 mainline stack (commaai/openpilot#39649, commaai/msgq#726, tinygrad/tinygrad#19877).
  # Fetched directly via pkgs.fetchpatch by exact commit SHA + SRI hash so upstream changes are explicit.
  mainlinePixOpenpilot = [
    # [MICI] system: port platform bring-up to Linux 7.3 (gpio.py superseded by upstream commaai/openpilot#39714)
    (pkgs.fetchpatch {
      name = "commaai-openpilot-c9c4c827-no-gpio.patch";
      url = "https://github.com/commaai/openpilot/commit/c9c4c8278cfe971dda0618f40650ae9a6d761b35.patch";
      excludes = [ "openpilot/common/gpio.py" ];
      hash = "sha256-ro3De6UcEABHMYUoGKcam84xRed2oGbeAkbr6rcGOAA=";
    })
    # [MICI] camerad: add mainline CAMSS NEON backend
    (githubCommit "commaai/openpilot" "2c8fb99489c3407a6d6b54cbfe0dcd29d2c52ca3"
      "sha256-ha0djAet7JPMYFhryeAh60rWWrNCrxQYth05GbvqB2k="
    )
    # [MICI] loggerd: support mainline Venus V4L2
    (githubCommit "commaai/openpilot" "59b2f0d6c842140ffe58005a1433bd3c08c7ab41"
      "sha256-D0GaGlTvAprbZZEH0X9jjFg1TFsejn5S2VlYmq3Ec/g="
    )
    # [MICI] modeld: add mainline MSM DMABUF ingest (rebased onto openpilot be1122d0c safetensors)
    ./mainline-pix/d54be480-modeld-mainline-msm-dmabuf-ingest-rebased.patch
    # [MICI] hardware: add Panda 12V power telemetry
    (githubCommit "commaai/openpilot" "fd4e529161a06ff9c79229cb5ac3c0f1adeca09f"
      "sha256-qZ7hHImNRWU+IoFVdvPu1AWMW8k3vWG9GvWQeAhDSf0="
    )
    # [MICI] hardware: read Adreno GPU usage via DRM
    (githubCommit "commaai/openpilot" "5745390b3e0ba750b817dbd4c1d2f30cfced46db"
      "sha256-MHC04JFnIOvyXoY82kOQMQcckX9wCx+KXAoQ3v7zcfw="
    )
    # [MICI] lint: fix ty and codespell diagnostics
    (githubCommit "commaai/openpilot" "6340f44c2a6ebe68e4c30b3c77065b02137dd0ef"
      "sha256-CY/sVKVE9qOqoeh8NDhfxqhON/37TW8lWwkp71DsNiA="
    )
    # [MICI] modeld: satisfy ruff B009 in dmabuf_qcom
    (githubCommit "commaai/openpilot" "03f574a88f52ef115239712d8021489fb4b0685d"
      "sha256-HAmVSz64vnpD7D1cL78vygAw/Vy5Xuvuut8iOXWehV8="
    )
    # [MICI] camerad: set SCHED_FIFO 54 so CAMSS workers are not preempted by UI/plannerd
    (githubCommit "commaai/openpilot" "b4871f4b02417c2ebf3207cbf5e9695e76e350c7"
      "sha256-nf0RXrIk1QGrPrtItN0HnJ6hLiyLF7khGGDcod19WIo="
    )
    # [MICI] camerad/hardware: add hybrid Titan 170 PIX + zero-copy Adreno 630 GPU ISP and mainline DVFS
    (githubCommit "commaai/openpilot" "10544b38f3bc2249e03465385ad15a1f91b830ef"
      "sha256-C2XWQXaMpeRae/Vifav/UplXlUFcvL3+RQsN4qOIgEc="
    )
    # [MICI] encoderd: discover Venus encoder by VIDIOC_QUERYCAP instead of hardcoded video-index1
    (githubCommit "commaai/openpilot" "8a514e73600b344a03352aa3cca7a7c99502b7b8"
      "sha256-HwdlzOqU9jvx9Jy2NSOS4s5oVIfNyiEmwuN5zJ82H+A="
    )
    # [MICI] camerad: lower GpuIsp EGL context priority
    (githubCommit "commaai/openpilot" "3a6d72e0910f49fafd2ec750240494f518efd49f"
      "sha256-+hjXtGpRGnibwTAW3OPB01Io+CcOeBjiT7DiFkSf460="
    )
  ]
  ++ patchesIn ./mainline-pix/openpilot;

  # commaai/msgq #726 (visionbuf_dmabuf.cc) is merged in pinned msgq 5ec72fdd.
  mainlinePixMsgq = [ ];

  # QCOM tinygrad perf patches (mixed IR3/CL, EINTR retry, KGSL+MSM QCOM_GPU_PRIO + barrier-only sync,
  # bilinear/ring/fused driving + fused DM compile, offline x86_64 QCOM:IR3 cross-compile) —
  # shared between AGNOS (KGSL) and mainline (MSM).
  qcomPerfTinygrad = [
    ./mainline-pix/tinygrad/0001-qcom-support-mixed-IR3-and-CL-binaries.patch
    ./mainline-pix/tinygrad/0002-qcom-retry-EINTR-EAGAIN-in-qcom_submit.patch
    ./mainline-pix/tinygrad/0003-qcom-msm-submitqueue-prio-and-barrier-sync.patch
    ./mainline-pix/tinygrad/0004-openpilot-bilinear-warp-ring-and-fused-compile.patch
    ./mainline-pix/tinygrad/0006-qcom-offline-x86-cross-compile.patch
  ];

  # Mainline MSM tinygrad patches (includes 0005-dsp-mainline-fastrpc alongside qcomPerfTinygrad).
  mainlinePixTinygrad = patchesIn ./mainline-pix/tinygrad;

  # AGNOS KGSL modeld + dmonitoring parity patches (zero-copy from_blob, fused warp+model, ring buffer,
  # QCOM_GPU_PRIO=0/2, 10 Hz DM, sliced compile_copy, Core 0-3 DM affinity).
  agnosVisionPerfOpenpilotPatches = [
    ./mainline-pix/d54be480-modeld-mainline-msm-dmabuf-ingest-rebased.patch
    ./features/vision-perf/openpilot/0001-services-dmonitoring-10hz.patch
    ./features/vision-perf/openpilot/0002-modeld-fused-dmabuf-ring-gpu-prio.patch
    ./features/vision-perf/openpilot/0003-dmonitoring-10hz-low-gpu-priority.patch
  ];

  # Minimal comma-side Jetlink checkout (zoompilot/jetlink v0.11.2, docs/porting.md) patched for Linux 7.3 mainline.
  jetlinkCommaSrc =
    let
      patched = pkgs.applyPatches {
        name = "jetlink-comma-patched";
        src = inputs.jetlink;
        patches = patchesIn ./features/jetlink/jetlink;
      };
    in
    pkgs.runCommand "jetlink-comma-src" { passthru = { inherit (inputs.jetlink) rev; }; } ''
      mkdir -p $out
      cp -r ${patched}/jetlink ${patched}/LICENSE ${patched}/pyproject.toml ${patched}/README.md $out/
    '';

  jetlinkSubmodules = {
    jetlink = {
      path = "jetlink_repo";
      src = jetlinkCommaSrc;
      repo = "zoompilot/jetlink";
    };
  };

  # Upstream-targeted modernization patchsets (MODERNIZE.md): evdev joystick, nlohmann/json, acados v0.6.2.
  modernizeOpenpilot = patchesIn ./modernize/openpilot;
  # systemd-networkd Varlink + wpa_supplicant WifiManager (#37752) for agnos-mainline (no NetworkManager/D-Bus).
  modernizeOpenpilotNetworkd = patchesIn ./modernize/openpilot-networkd;

  # Opt-in low-latency control loop patches (all gated by NIXPILOT_* env vars; zero effect when disabled):
  #   0001: Fix 1 — card.py same-tick carControl wait (NIXPILOT_CARD_SYNC_TX=1)
  #   0002: Fix 2 + Fix 4 — fused_controlsd + native Rust engine (NIXPILOT_FUSED_CONTROLS=1 / NIXPILOT_NATIVE_CONTROLS=1)
  #   0003: Fix 3 — camerad CAMSS VBLANK phase-lock to 100 Hz CAN (NIXPILOT_CAM_CAN_PLL=1)
  #   0004: Mainline CPU isolation & RT priority hierarchy (pandad Core 4 RT 55, camerad Core 6 RT 54,
  #         encoderd & Silver estimators demoted to CFS on Silver 2-3 off IRQ cores 0-1)
  #   0005: Constant-time RT memory hardening (mallopt/mlockall/prefault, NIXPILOT_RT_MEMLOCK=1)
  #         and Adreno 630 GPU TDMA phase-lock (dmonitoringmodeld after modelV2, NIXPILOT_DM_PHASE_LOCK=1)
  lowLatencyControlsPatches = [
    ./features/low-latency-controls/openpilot/0001-card-same-tick-carcontrol-wait.patch
    ./features/low-latency-controls/openpilot/0002-fused-controls-and-native-engine.patch
  ];
  lowLatencyCameraPllPatch = [
    ./features/low-latency-controls/openpilot/0003-camerad-can-phase-pll.patch
    ./features/low-latency-controls/openpilot/0004-rt-cpu-pinning-hierarchy.patch
    ./features/low-latency-controls/openpilot/0005-constant-time-rt-hardening-and-gpu-tdma.patch
    ./features/low-latency-controls/openpilot/0006-phase2-zero-disk-rt-loops.patch
    ./features/low-latency-controls/openpilot/0007-phase4-rust-subaru-can-fastpath.patch
    ./features/low-latency-controls/openpilot/0008-gold-cpu-max-freq.patch
    ./features/low-latency-controls/openpilot/0009-pandad-fsync-phase-pll.patch
  ];

  ascentOpenpilotPatches =
    upstreamOpenpilotFixes
    ++ modernizeOpenpilot
    ++ patchesIn ./features/mapd/openpilot
    ++ patchesIn ./features/dsp-vision/openpilot
    ++ patchesIn ./features/nixos-profiles-ui/openpilot
    ++ patchesIn ./features/subaru-gen2-mads/openpilot
    ++ patchesIn ./features/early-e2e/openpilot
    ++ patchesIn ./features/blendful/openpilot
    ++ patchesIn ./features/mici-hud-polish/openpilot
    ++ patchesIn ./features/driver-ir-cap/openpilot
    ++ patchesIn ./features/jetlink/openpilot
    ++ lowLatencyControlsPatches;

  # Mainline vision pipeline performance patches (applied after ascentOpenpilotPatches
  # because services.py and modeld.py stack on top of dsp-vision / early-e2e / blendful / jetlink).
  visionPerfOpenpilotPatches = patchesIn ./features/vision-perf/openpilot;

  ascentOpendbcBasePatches = elkoledAngleLkas ++ upstreamOpendbcSubaruFixes;
in
{
  # --- Reference ---
  # Unmodified upstream commaai/openpilot pins. Reference for builds, tests, and OS matrix.
  upstream = mkPatchset {
    kind = "reference";
  };

  # --- Downstream forks ---
  # StarPilot `stable`: prebuilt monorepo branch rebuilt from its sources (committed binaries stripped).
  starpilot = mkPatchset (
    let
      v = vendoredFrom inputs.starpilot;
    in
    v
    // {
      kind = "fork";
      # safety tests only (no safety code): pytest-style tests under unittest (coverage gate runs unittest
      # discover) and new tests for AOL modes without any, for the 100% line gate of test.sh
      opendbc = v.opendbc // {
        patches = patchesIn ./starpilot/opendbc;
      };
      vendored = true;
      mapd = true;
      bundles = true;
      # dependencies of its pyproject.toml beyond upstream; not pyzmq (only a msgq example uses it, no cross)
      pythonPackages =
        p: with p; [
          pillow
          sentry-sdk
        ];
    }
  );

  # sunnypilot `master`: community fork with MADS, speed/turn control, and sunnylink.
  sunnypilot = mkPatchset {
    kind = "fork";
    openpilot = {
      src = inputs.sunnypilot;
      repo = "sunnypilot/sunnypilot";
    };
    opendbc = {
      src = inputs.sunnypilot-opendbc;
      repo = "sunnypilot/opendbc";
    };
    panda = {
      src = inputs.sunnypilot-panda;
      repo = "sunnyhaibin/panda";
    };
    msgq = {
      src = inputs.sunnypilot-msgq;
      repo = "sunnypilot/msgq";
    };
    tinygrad = {
      src = inputs.sunnypilot-tinygrad;
      repo = "sunnypilot/tinygrad";
    };
    extraSubmodules = {
      neural_network_data = {
        path = "openpilot/sunnypilot/neural_network_data";
        src = inputs.sunnypilot-nn-data;
        repo = "sunnypilot/neural-network-data";
      };
    };
    pythonPackages = p: [ p.pyzmq ];
  };

  # --- Mainline kernel / camera platform patchsets (vamOS) ---
  # Camera on vamOS mainline (nixpilot.kernel = "vamos", nixpilot.camera = "spectra"), from dorapilot/openpilot
  # liberation-day-7.2 and dorapilot/msgq: VisionIPC DMA-BUF heap buffers with CPU sync.
  mainline = mkPatchset {
    kind = "platform";
    deviceKernel = "vamos";
    osCamera = "spectra";
    openpilot.patches = patchesIn ./mainline/openpilot;
    msgq.patches = patchesIn ./mainline/msgq;
  };

  # Mainline CAMSS V4L2 camera path (nixpilot.camera = "camss"): mainline + camerad V4L2 camera
  # (camera_mainline.cc) in place of the Spectra request manager.
  mainline-camss = mkPatchset {
    kind = "platform";
    deviceKernel = "vamos";
    osCamera = "camss";
    openpilot.patches = patchesIn ./mainline/openpilot ++ patchesIn ./mainline-camss/openpilot;
    msgq.patches = patchesIn ./mainline/msgq;
  };

  # Suburbazine Linux 7.3 mainline stack (commaai/agnos-builder#779, commaai/openpilot#39649,
  # commaai/msgq#726, tinygrad/tinygrad#19877): CAMSS VFE170 PIX + GLES 3.1 GPU / NEON ISP (mici only).
  mainline-pix = mkPatchset {
    kind = "platform";
    deviceKernel = "agnos-mainline";
    osCamera = "camss-pix";
    osDevice = "mici";
    openpilot.patches = mainlinePixOpenpilot ++ modernizeOpenpilot ++ modernizeOpenpilotNetworkd;
    msgq.patches = mainlinePixMsgq;
    tinygrad.patches = mainlinePixTinygrad;
  };

  # --- Personal vehicle examples (see examples/ascent-2023/ and patchsets/vehicles/) ---
  # Subaru Ascent 2023: elkoled angle LKAS stack + typed vehicle constants & FW/quirk patches + mapd + Jetlink.
  example-ascent-2023 = mkPatchset {
    kind = "vehicle";
    inherit (exampleAscent) fork;
    vehicle = vehicles.ascent-2023;
    bootstrapNix = true;
    extraSubmodules = jetlinkSubmodules;
    openpilot.patches = ascentOpenpilotPatches ++ agnosVisionPerfOpenpilotPatches;
    panda.patches = upstreamPandaFixes;
    tinygrad.patches = qcomPerfTinygrad;
    opendbc.patches = ascentOpendbcBasePatches;
  };

  # Subaru Ascent 2023 + Gen2 SNG auto-resume + MADS (keeps stock EyeSight ACC & AEB/RAB).
  example-ascent-2023-sng = mkPatchset {
    kind = "vehicle";
    inherit (exampleAscent) fork;
    vehicle = vehicles.ascent-2023;
    baseDevicePatchset = "example-ascent-2023";
    bootstrapNix = true;
    extraSubmodules = jetlinkSubmodules;
    openpilot.patches = ascentOpenpilotPatches ++ agnosVisionPerfOpenpilotPatches;
    panda.patches = upstreamPandaFixes;
    tinygrad.patches = qcomPerfTinygrad;
    opendbc = {
      patches = ascentOpendbcBasePatches;
      extraPatches =
        patchesIn ./features/subaru-gen2-sng/opendbc ++ patchesIn ./features/subaru-gen2-mads/opendbc;
    };
  };

  # Subaru Ascent 2023 + full openpilot longitudinal (DISABLE_EYESIGHT, speed-dependent limits, 0x22A Auto High Beam).
  example-ascent-2023-long = mkPatchset {
    kind = "vehicle";
    inherit (exampleAscent) fork;
    vehicle = vehicles.ascent-2023;
    baseDevicePatchset = "example-ascent-2023";
    bootstrapNix = true;
    extraSubmodules = jetlinkSubmodules;
    openpilot.patches = ascentOpenpilotPatches ++ agnosVisionPerfOpenpilotPatches;
    panda.patches = upstreamPandaFixes;
    tinygrad.patches = qcomPerfTinygrad;
    opendbc = {
      patches = ascentOpendbcBasePatches;
      extraPatches = patchesIn ./features/subaru-gen2-long/opendbc;
    };
  };

  # Subaru Ascent 2023 on suburbazine Linux 7.3 mainline (agnos-mainline + camss-pix, mici only) + mapd + Jetlink.
  example-ascent-2023-mainline-pix = mkPatchset {
    kind = "vehicle";
    inherit (exampleAscent) fork;
    vehicle = vehicles.ascent-2023;
    deviceKernel = "agnos-mainline";
    osCamera = "camss-pix";
    osDevice = "mici";
    extraSubmodules = jetlinkSubmodules;
    openpilot.patches =
      mainlinePixOpenpilot
      ++ ascentOpenpilotPatches
      ++ visionPerfOpenpilotPatches
      ++ lowLatencyCameraPllPatch
      ++ modernizeOpenpilotNetworkd;
    panda.patches = upstreamPandaFixes;
    msgq.patches = mainlinePixMsgq;
    tinygrad.patches = mainlinePixTinygrad;
    opendbc.patches = ascentOpendbcBasePatches;
  };

  # Subaru Ascent 2023 on Linux 7.3 mainline + Gen2 SNG auto-resume + MADS (keeps stock EyeSight ACC & AEB/RAB).
  example-ascent-2023-mainline-pix-sng = mkPatchset {
    kind = "vehicle";
    inherit (exampleAscent) fork;
    vehicle = vehicles.ascent-2023;
    baseDevicePatchset = "example-ascent-2023-mainline-pix";
    deviceKernel = "agnos-mainline";
    osCamera = "camss-pix";
    osDevice = "mici";
    extraSubmodules = jetlinkSubmodules;
    openpilot.patches =
      mainlinePixOpenpilot
      ++ ascentOpenpilotPatches
      ++ visionPerfOpenpilotPatches
      ++ lowLatencyCameraPllPatch
      ++ modernizeOpenpilotNetworkd;
    panda.patches = upstreamPandaFixes;
    msgq.patches = mainlinePixMsgq;
    tinygrad.patches = mainlinePixTinygrad;
    opendbc = {
      patches = ascentOpendbcBasePatches;
      extraPatches =
        patchesIn ./features/subaru-gen2-sng/opendbc ++ patchesIn ./features/subaru-gen2-mads/opendbc;
    };
  };

  # Subaru Ascent 2023 on Linux 7.3 mainline + full openpilot longitudinal (DISABLE_EYESIGHT, 0x22A Auto High Beam).
  example-ascent-2023-mainline-pix-long = mkPatchset {
    kind = "vehicle";
    inherit (exampleAscent) fork;
    vehicle = vehicles.ascent-2023;
    baseDevicePatchset = "example-ascent-2023-mainline-pix";
    deviceKernel = "agnos-mainline";
    osCamera = "camss-pix";
    osDevice = "mici";
    extraSubmodules = jetlinkSubmodules;
    openpilot.patches =
      mainlinePixOpenpilot
      ++ ascentOpenpilotPatches
      ++ visionPerfOpenpilotPatches
      ++ lowLatencyCameraPllPatch
      ++ modernizeOpenpilotNetworkd;
    panda.patches = upstreamPandaFixes;
    msgq.patches = mainlinePixMsgq;
    tinygrad.patches = mainlinePixTinygrad;
    opendbc = {
      patches = ascentOpendbcBasePatches;
      extraPatches = patchesIn ./features/subaru-gen2-long/opendbc;
    };
  };
}
