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
#   unifyPandaSafety (NOT YET IMPLEMENTED, default false) future opt-in to unify opendbc/safety/ across
#                  specialisations (e.g. base/sng/long) behind runtime `safety_param` bitflags to eliminate
#                  inter-specialisation STM32H7 flashes. Prerequisite before enabling: add live cryptographic
#                  verification that the panda sees the expected `safety_param` bitflags (e.g. have the panda
#                  emit a PCR-like measurement hash of `(memory, safety_param_bitflags)` verified against a
#                  value statically calculated in the specialisation's `boot.json`/`build.json`, rather than
#                  assuming flash state from closure-to-closure transition metadata).
#
# To try a different fork temporarily:
#   nix build .#panda-fw-upstream --override-input opendbc git+https://github.com/<owner>/opendbc?rev=<rev>
{
  inputs,
  lib,
  pkgs,
  components,
}:
let
  defaultFork = "Princemachiavelli";
  compat = import ../os/modules/compat.nix;

  mkPatchset =
    ps:
    let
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
      osMapd = ps.osMapd or false;
      osMapdRegion = ps.osMapdRegion or "southern-california";
      osSubarulink = ps.osSubarulink or false;
      baseDevicePatchset = ps.baseDevicePatchset or null;
      # Future gate for Option 1 (unified opendbc/safety/ across specialisations to eliminate inter-spec flashes).
      # Guarded until panda emits a PCR-like hash of (memory, safety_param_bitflags) verified against the
      # specialisation's statically computed boot.json/build.json.
      unifyPandaSafety =
        assert lib.assertMsg (!(ps.unifyPandaSafety or false))
          "unifyPandaSafety is not yet implemented: requires live panda PCR-like measurement of (memory, safety_param_bitflags) verified against boot.json/build.json";
        false;
    }
    // lib.optionalAttrs (ps ? nixCache) { inherit (ps) nixCache; }
    // lib.mapAttrs (
      name: _:
      let
        c = {
          src = inputs.${name};
          repo = components.${name}.repo;
          patches = [ ];
        }
        // (ps.${name} or { });
      in
      # vendored: the submodules are directories of the openpilot tree, not forks of their own
      c
      // {
        modified =
          !(ps.vendored or false && name != "openpilot")
          && (
            c.patches != [ ] || (c.repo == components.${name}.repo && c.src.outPath != inputs.${name}.outPath)
          );
      }
    ) components;

  # All *.patch files in dir, in file-name order (0001-, 0002-, ...)
  patchesIn =
    dir:
    map (n: dir + "/${n}") (
      lib.sort lib.lessThan (lib.filter (lib.hasSuffix ".patch") (lib.attrNames (builtins.readDir dir)))
    );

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
      fork = defaultFork;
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
    fork = defaultFork;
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
    fork = defaultFork;
    deviceKernel = "vamos";
    osCamera = "spectra";
    openpilot.patches = patchesIn ./mainline/openpilot;
    msgq.patches = patchesIn ./mainline/msgq;
  };

  # Mainline CAMSS V4L2 camera path (nixpilot.camera = "camss"): mainline + camerad V4L2 camera
  # (camera_mainline.cc) in place of the Spectra request manager.
  mainline-camss = mkPatchset {
    kind = "platform";
    fork = defaultFork;
    deviceKernel = "vamos";
    osCamera = "camss";
    openpilot.patches = patchesIn ./mainline/openpilot ++ patchesIn ./mainline-camss/openpilot;
    msgq.patches = patchesIn ./mainline/msgq;
  };

  # Suburbazine Linux 7.3 mainline stack (commaai/agnos-builder#779, commaai/openpilot#39649,
  # commaai/msgq#726, tinygrad/tinygrad#19877): CAMSS VFE170 PIX + GLES 3.1 GPU / NEON ISP (mici only).
  mainline-pix = mkPatchset {
    kind = "platform";
    fork = defaultFork;
    deviceKernel = "agnos-mainline";
    osCamera = "camss-pix";
    osDevice = "mici";
    openpilot.patches = patchesIn ./mainline-pix/openpilot;
    msgq.patches = patchesIn ./mainline-pix/msgq;
    tinygrad.patches = patchesIn ./mainline-pix/tinygrad;
  };

  # --- Optional vehicle-specific patchsets (isolated under patchsets/vehicles/) ---
  # Subaru Ascent 2023: elkoled angle LKAS stack + local enable, FW versions, and rebase fixes + offline mapd (SoCal).
  ascent-2023 = mkPatchset {
    kind = "vehicle";
    fork = defaultFork;
    bootstrapNix = true;
    osMapd = true;
    osMapdRegion = "southern-california";
    osSubarulink = true;
    openpilot.patches =
      patchesIn ./features/mapd/openpilot
      ++ patchesIn ./features/nixos-profiles-ui/openpilot
      ++ patchesIn ./features/subaru-gen2-mads/openpilot
      ++ patchesIn ./vehicles/ascent-2023/openpilot;
    opendbc.patches =
      elkoledAngleLkas
      ++ [
        # commaai/opendbc #4128: don't raise wrongGear in CVT manual (paddle-shift) mode
        (githubCommit "commaai/opendbc" "a748b0a42c18f85b37f4664bb2328ae81c9cfb38"
          "sha256-DIUWDGE3eHphJpM6YXOXxRLKUe/6O8uEnZZ5Og8SplU="
        )
      ]
      ++ patchesIn ./vehicles/ascent-2023/opendbc/local;
  };

  # Subaru Ascent 2023 + Gen2 SNG auto-resume (keeps stock EyeSight ACC & AEB/RAB).
  ascent-2023-sng = mkPatchset {
    kind = "vehicle";
    fork = defaultFork;
    baseDevicePatchset = "ascent-2023";
    bootstrapNix = true;
    osMapd = true;
    osMapdRegion = "southern-california";
    osSubarulink = true;
    openpilot.patches =
      patchesIn ./features/mapd/openpilot
      ++ patchesIn ./features/nixos-profiles-ui/openpilot
      ++ patchesIn ./features/subaru-gen2-mads/openpilot
      ++ patchesIn ./vehicles/ascent-2023/openpilot;
    opendbc.patches =
      elkoledAngleLkas
      ++ [
        (githubCommit "commaai/opendbc" "a748b0a42c18f85b37f4664bb2328ae81c9cfb38"
          "sha256-DIUWDGE3eHphJpM6YXOXxRLKUe/6O8uEnZZ5Og8SplU="
        )
      ]
      ++ patchesIn ./vehicles/ascent-2023/opendbc/local
      ++ patchesIn ./features/subaru-gen2-sng/opendbc
      ++ patchesIn ./features/subaru-gen2-mads/opendbc;
  };

  # Subaru Ascent 2023 + full openpilot longitudinal (DISABLE_EYESIGHT, speed-dependent limits, 0x22A Auto High Beam).
  ascent-2023-long = mkPatchset {
    kind = "vehicle";
    fork = defaultFork;
    baseDevicePatchset = "ascent-2023";
    bootstrapNix = true;
    osMapd = true;
    osMapdRegion = "southern-california";
    osSubarulink = true;
    openpilot.patches =
      patchesIn ./features/mapd/openpilot
      ++ patchesIn ./features/nixos-profiles-ui/openpilot
      ++ patchesIn ./features/subaru-gen2-mads/openpilot
      ++ patchesIn ./vehicles/ascent-2023/openpilot;
    opendbc.patches =
      elkoledAngleLkas
      ++ [
        (githubCommit "commaai/opendbc" "a748b0a42c18f85b37f4664bb2328ae81c9cfb38"
          "sha256-DIUWDGE3eHphJpM6YXOXxRLKUe/6O8uEnZZ5Og8SplU="
        )
      ]
      ++ patchesIn ./vehicles/ascent-2023/opendbc/local
      ++ patchesIn ./features/subaru-gen2-long/opendbc;
  };

  # Subaru Ascent 2023 on suburbazine Linux 7.3 mainline (agnos-mainline + camss-pix, mici only) + offline mapd.
  ascent-2023-mainline-pix = mkPatchset {
    kind = "vehicle";
    fork = defaultFork;
    deviceKernel = "agnos-mainline";
    osCamera = "camss-pix";
    osDevice = "mici";
    osMapd = true;
    osMapdRegion = "southern-california";
    osSubarulink = true;
    openpilot.patches =
      patchesIn ./mainline-pix/openpilot
      ++ patchesIn ./features/mapd/openpilot
      ++ patchesIn ./features/nixos-profiles-ui/openpilot
      ++ patchesIn ./features/subaru-gen2-mads/openpilot
      ++ patchesIn ./vehicles/ascent-2023/openpilot;
    msgq.patches = patchesIn ./mainline-pix/msgq;
    tinygrad.patches = patchesIn ./mainline-pix/tinygrad;
    opendbc.patches =
      elkoledAngleLkas
      ++ [
        (githubCommit "commaai/opendbc" "a748b0a42c18f85b37f4664bb2328ae81c9cfb38"
          "sha256-DIUWDGE3eHphJpM6YXOXxRLKUe/6O8uEnZZ5Og8SplU="
        )
      ]
      ++ patchesIn ./vehicles/ascent-2023/opendbc/local;
  };

  # Subaru Ascent 2023 on Linux 7.3 mainline + Gen2 SNG auto-resume (keeps stock EyeSight ACC & AEB/RAB).
  ascent-2023-mainline-pix-sng = mkPatchset {
    kind = "vehicle";
    fork = defaultFork;
    baseDevicePatchset = "ascent-2023-mainline-pix";
    deviceKernel = "agnos-mainline";
    osCamera = "camss-pix";
    osDevice = "mici";
    osMapd = true;
    osMapdRegion = "southern-california";
    osSubarulink = true;
    openpilot.patches =
      patchesIn ./mainline-pix/openpilot
      ++ patchesIn ./features/mapd/openpilot
      ++ patchesIn ./features/nixos-profiles-ui/openpilot
      ++ patchesIn ./features/subaru-gen2-mads/openpilot
      ++ patchesIn ./vehicles/ascent-2023/openpilot;
    msgq.patches = patchesIn ./mainline-pix/msgq;
    tinygrad.patches = patchesIn ./mainline-pix/tinygrad;
    opendbc.patches =
      elkoledAngleLkas
      ++ [
        (githubCommit "commaai/opendbc" "a748b0a42c18f85b37f4664bb2328ae81c9cfb38"
          "sha256-DIUWDGE3eHphJpM6YXOXxRLKUe/6O8uEnZZ5Og8SplU="
        )
      ]
      ++ patchesIn ./vehicles/ascent-2023/opendbc/local
      ++ patchesIn ./features/subaru-gen2-sng/opendbc
      ++ patchesIn ./features/subaru-gen2-mads/opendbc;
  };

  # Subaru Ascent 2023 on Linux 7.3 mainline + full openpilot longitudinal (DISABLE_EYESIGHT, 0x22A Auto High Beam).
  ascent-2023-mainline-pix-long = mkPatchset {
    kind = "vehicle";
    fork = defaultFork;
    baseDevicePatchset = "ascent-2023-mainline-pix";
    deviceKernel = "agnos-mainline";
    osCamera = "camss-pix";
    osDevice = "mici";
    osMapd = true;
    osMapdRegion = "southern-california";
    osSubarulink = true;
    openpilot.patches =
      patchesIn ./mainline-pix/openpilot
      ++ patchesIn ./features/mapd/openpilot
      ++ patchesIn ./features/nixos-profiles-ui/openpilot
      ++ patchesIn ./features/subaru-gen2-mads/openpilot
      ++ patchesIn ./vehicles/ascent-2023/openpilot;
    msgq.patches = patchesIn ./mainline-pix/msgq;
    tinygrad.patches = patchesIn ./mainline-pix/tinygrad;
    opendbc.patches =
      elkoledAngleLkas
      ++ [
        (githubCommit "commaai/opendbc" "a748b0a42c18f85b37f4664bb2328ae81c9cfb38"
          "sha256-DIUWDGE3eHphJpM6YXOXxRLKUe/6O8uEnZZ5Og8SplU="
        )
      ]
      ++ patchesIn ./vehicles/ascent-2023/opendbc/local
      ++ patchesIn ./features/subaru-gen2-long/opendbc;
  };
}
