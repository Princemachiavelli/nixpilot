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
#   provides       openpilot features that OS modules need (os/modules/capabilities.nix)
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
      provides = ps.provides or [ ];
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
  inherit (vehicles) patchesIn;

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

  # Mainline MSM tinygrad patches (mixed IR3/CL, EINTR retry, QCOM_GPU_PRIO + barrier-only sync,
  # bilinear/ring/fused driving + fused DM compile, mainline fastrpc, offline x86_64 cross-compile).
  mainlinePixTinygrad = patchesIn ./mainline-pix/tinygrad;

  # Minimal comma-side Jetlink checkout (zoompilot/jetlink v0.11.2, docs/porting.md) patched for Linux 7.3 mainline.
  jetlinkCommaSrc =
    let
      patched = pkgs.applyPatches {
        name = "jetlink-comma-patched";
        src = inputs.jetlink;
        patches = patchesIn ./jetlink;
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
      version = lib.head (
        builtins.match ".*__version__ = ['\"]([^'\"]+)['\"].*" (
          builtins.readFile "${inputs.jetlink}/jetlink/__init__.py"
        )
      );
      repo = "zoompilot/jetlink";
    };
  };

  # What `mainlinePixOpenpilot` and `modernizeOpenpilot` give to the OS modules (os/modules/capabilities.nix)
  mainlinePixProvides = [
    "agnos-mainline"
    "external-ui"
    "sd-notify"
  ];

  # Upstream-targeted modernization patchsets (MODERNIZE.md): evdev joystick, nlohmann/json, acados v0.6.2.
  modernizeOpenpilot = patchesIn ./modernize/openpilot;
  # systemd-networkd Varlink + wpa_supplicant WifiManager (#37752) for agnos-mainline (no NetworkManager/D-Bus).
  modernizeOpenpilotNetworkd = patchesIn ./modernize/openpilot-networkd;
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
    provides = [ "vamos" ];
    openpilot.patches = patchesIn ./mainline/openpilot;
    msgq.patches = patchesIn ./mainline/msgq;
  };

  # Mainline CAMSS V4L2 camera path (nixpilot.camera = "camss"): mainline + camerad V4L2 camera
  # (camera_mainline.cc) in place of the Spectra request manager.
  mainline-camss = mkPatchset {
    kind = "platform";
    deviceKernel = "vamos";
    osCamera = "camss";
    provides = [ "vamos" ];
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
    provides = mainlinePixProvides;
    openpilot.patches = mainlinePixOpenpilot ++ modernizeOpenpilot ++ modernizeOpenpilotNetworkd;
    msgq.patches = mainlinePixMsgq;
    tinygrad.patches = mainlinePixTinygrad;
  };

  # --- The nixpilot openpilot fork ---
  # Princemachiavelli/openpilot `nixpilot-main` (Linux 7.3 mainline, mici only). Its commits include the
  # patches of `mainline-pix` and `modernize`, so only the tinygrad patches are applied here.
  # It has angle LKAS, MADS and stop-and-go for the Subaru Ascent 2023, Early E2E, Blendful, mapd, DSP vision,
  # Jetlink and the opt-in low-latency controls.
  nixpilot = mkPatchset {
    kind = "fork";
    fork = "Princemachiavelli";
    bootstrapNix = true;
    deviceKernel = "agnos-mainline";
    osCamera = "camss-pix";
    osDevice = "mici";
    osMapd = true;
    provides = mainlinePixProvides ++ [
      "blendful"
      "driver-ir-cap"
      "early-e2e"
      "jetlink"
      "low-latency-controls"
    ];
    extraSubmodules = jetlinkSubmodules;
    openpilot = {
      src = inputs.nixpilot-openpilot;
      repo = "Princemachiavelli/openpilot";
    };
    opendbc = {
      src = inputs.nixpilot-opendbc;
      repo = "Princemachiavelli/opendbc";
    };
    panda = {
      src = inputs.nixpilot-panda;
      repo = "Princemachiavelli/panda";
    };
    msgq.patches = mainlinePixMsgq;
    tinygrad.patches = mainlinePixTinygrad;
  };
}
