# A patchset selects a source and an ordered patch list for each component (nix/components.nix).
# Components that a patchset does not name use the pinned input without patches.
# `agnosManifest`: an agnos.json to use in place of the fork's own (swap the AGNOS release).
# `fork` is the GitHub owner that `nix run .#deploy-<patchset>` pushes to. `nixCache`: the binary cache of the
# Nix closure for `deploy --nix` (default: https://<fork>.cachix.org).
# To try a different fork, add a flake input and set `src` to it, or run
#   nix build .#panda-fw-ascent-2023 --override-input opendbc git+https://github.com/<owner>/opendbc?rev=<rev>
{ inputs, lib, pkgs, components }:
let
  mkPatchset = ps:
    {
      fork = ps.fork or null;
      vendored = ps.vendored or false;
      # StarPilot's map service (mapd_repo, Go): built by Nix in place of the committed binary (nix/starpilot/mapd.nix)
      mapd = ps.mapd or false;
      # StarPilot's vendored runtime programs (galaxy/bin, soloist): built by Nix (nix/starpilot/bundles.nix)
      bundles = ps.bundles or false;
      pythonPackages = ps.pythonPackages or (_: [ ]);
      # agnos.json of the AGNOS release for the NixOS image and the VM tests; null: the one of the fork's tree
      agnosManifest = ps.agnosManifest or null;
      # the kernel of the device build: "agnos" (4.9, ION, the AGNOS headers) or "vamos" (mainline, DMA-BUF heap)
      deviceKernel = ps.deviceKernel or "agnos";
    } // lib.optionalAttrs (ps ? nixCache) { inherit (ps) nixCache; }
    // lib.mapAttrs
      (name: _:
        let c = { src = inputs.${name}; patches = [ ]; } // (ps.${name} or { });
        # vendored: the submodules are directories of the openpilot tree, not forks of their own
        in c // { modified = !(ps.vendored or false && name != "openpilot") && (c.patches != [ ] || c.src.outPath != inputs.${name}.outPath); })
      components;

  # All *.patch files in dir, in file-name order (0001-, 0002-, ...)
  patchesIn = dir:
    map (n: dir + "/${n}")
      (lib.sort lib.lessThan
        (lib.filter (lib.hasSuffix ".patch")
          (lib.attrNames (builtins.readDir dir))));

  # A commit of github:<owner>/<repo> that applies to the pinned source without changes
  githubCommit = repo: rev: hash: pkgs.fetchpatch {
    name = "${lib.replaceStrings [ "/" ] [ "-" ] repo}-${lib.substring 0 8 rev}.patch";
    url = "https://github.com/${repo}/commit/${rev}.patch";
    inherit hash;
  };

  # Angle LKAS stack, commaai/opendbc #3945-#3949 (elkoled), branches subaru-es-status ->
  # subaru-angle-safety -> -control -> -release -> -filter, one commit each.
  # The safety commit conflicts with the pinned opendbc, the rebased version is vendored.
  elkoledAngleLkas = [
    # subaru-es-status: Subaru: use ES_Status for angle LKAS cruise state
    (githubCommit "commaai/opendbc" "e61eb0036c96f072a7d5694b54c6a44943ff5bc7" "sha256-hUDLjm3f3h+RrWkWeQljYK7cTqj+dFBm+DuVzsE0cvQ=")
    # subaru-angle-safety: Subaru: angle LKAS safety (rebased d20e588b)
    ./ascent-2023/opendbc/elkoled-3946-angle-LKAS-safety-rebased.patch
    # subaru-angle-control: Subaru: angle LKAS control
    (githubCommit "commaai/opendbc" "b6beb9f74e2a14795e1a59223bb5d425c9c7e048" "sha256-cQtlK0+iabyIahX0epQU1d94w8WVXyMRSywb1iEClU4=")
    # subaru-angle-release: Subaru: wait for driver release before angle steering
    (githubCommit "commaai/opendbc" "a23b3deb4d24565a905b0b1b762c187848d5f9e8" "sha256-HhevIZs4rnEsA7bcmR8thKPtifNYltPpvF/UjHyET1Y=")
    # subaru-angle-filter: Subaru: filter angle steering at low speed
    (githubCommit "commaai/opendbc" "68c83ccc142187cc0a211725be7317fa9a93cfa1" "sha256-/kSqgYQ29kqsXv67S+MdwZF4TO0u8aXhO4nuBLzGnRg=")
  ];
  # A fork with its submodules vendored in its tree (no .gitmodules): each component is its directory
  vendoredFrom = src: lib.mapAttrs (name: c:
    { src = if c.path == null then src else { outPath = "${src}/${c.path}"; inherit (src) rev lastModified; }; })
    components;

in
{
  # Unmodified pins, the reference for each test
  upstream = mkPatchset { };

  # The camera on the vamOS mainline kernel (agnos.kernel = "vamos"; Spectra: agnos.camera = "spectra"), from
  # dorapilot/openpilot liberation-day-7.2 and dorapilot/msgq (Andrei Radulescu): VisionIPC buffers from the
  # DMA-BUF heap (mainline has no ION) with CPU access synchronization, and its users in camerad and the encoders.
  # msgq 0002: the Python API (cpu_access, is_dma_buf, server_id) ported from Cython to msgq's nanobind binding.
  mainline = mkPatchset {
    fork = "Princemachiavelli";
    deviceKernel = "vamos";
    openpilot.patches = patchesIn ./mainline/openpilot;
    msgq.patches = patchesIn ./mainline/msgq;
  };
  # the CAMSS camera (agnos.camera = "camss"): mainline and camerad's V4L2 camera of dorapilot/openpilot
  # liberation-day-camerad (camera_mainline.cc) in place of the Spectra request manager
  mainline-camss = mkPatchset {
    fork = "Princemachiavelli";
    deviceKernel = "vamos";
    openpilot.patches = patchesIn ./mainline/openpilot ++ patchesIn ./mainline-camss/openpilot;
    msgq.patches = patchesIn ./mainline/msgq;
  };

  # elkoled angle LKAS stack + our commits (Ascent 2023 enable, FW versions, rebase fixes)
  ascent-2023 = mkPatchset {
    fork = "Princemachiavelli";
    opendbc.patches = elkoledAngleLkas ++ patchesIn ./ascent-2023/opendbc/local;
  };

  # StarPilot `stable`: the prebuilt branch, built from its sources (the committed binaries are removed)
  starpilot = mkPatchset (let v = vendoredFrom inputs.starpilot; in v // {
    # safety tests only (no safety code): the pytest-style tests under unittest (the coverage gate runs unittest
    # discover, which skips module-level test functions) and new tests for the AOL modes without any, for the
    # 100% line gate of test.sh
    opendbc = v.opendbc // { patches = patchesIn ./starpilot/opendbc; };
    fork = "Princemachiavelli";
    vendored = true;
    mapd = true;
    bundles = true;
    # the dependencies of its pyproject.toml that upstream does not have; not pyzmq: only a msgq example uses it
    # (and it does not cross-compile)
    pythonPackages = p: with p; [ pillow sentry-sdk ];
  });
}
