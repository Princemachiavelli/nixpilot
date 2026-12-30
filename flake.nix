{
  description = "openpilot and fork packaging in Nix, plus a native NixOS OS for comma devices";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-parts.url = "github:hercules-ci/flake-parts";
    crane.url = "github:ipetkov/crane";
    treefmt-nix = {
      url = "github:numtide/treefmt-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Pins match commaai/openpilot master and its submodules. Update all pins together with scripts/sync-pins.
    # The git fetcher (not github: tarballs) keeps the LFS pointer files and export-ignore files unchanged.
    # sync-pins: begin
    openpilot = {
      url = "git+https://github.com/commaai/openpilot?rev=be1122d0cb537f0831b505df0b3ed4931d1f3dc6&shallow=1";
      flake = false;
    };
    opendbc = {
      url = "git+https://github.com/commaai/opendbc?rev=6c49ee23d85b2653538b783a544c3a2134ed19cb&shallow=1";
      flake = false;
    };
    panda = {
      url = "git+https://github.com/commaai/panda?rev=2ac5253ddb7f7533b7f082796cb7016ef71fdd1e&shallow=1";
      flake = false;
    };
    msgq = {
      url = "git+https://github.com/commaai/msgq?rev=5ec72fdd99444fc3fc556b38fdc1fd4fea49cb3b&shallow=1";
      flake = false;
    };
    rednose = {
      url = "git+https://github.com/commaai/rednose?rev=b0113ffe5e0cd161275c9216351c75ded5230cdc&shallow=1";
      flake = false;
    };
    teleoprtc = {
      url = "git+https://github.com/commaai/teleoprtc?rev=f19ceb4553d1d9ccd46cc86f47483564814423ec&shallow=1";
      flake = false;
    };
    tinygrad = {
      url = "git+https://github.com/tinygrad/tinygrad?rev=de04bef64717e64cbc1eb4cece95312c40bc61fc&shallow=1";
      flake = false;
    };
    # StarPilot (FrogPilot line): one tree, the submodules vendored; `stable` is a prebuilt branch with the sources
    starpilot = {
      url = "git+https://github.com/StarPilotHQ/StarPilot?ref=stable&rev=3a144892408f48222ade82d74c083ebe53137439&shallow=1";
      flake = false;
    };
    # StarPilot `stable` with Hexagon v65 DSP V-ASM + Vision Speed/STOP Sign models & SNPE 1.61 runtime
    starpilot-dsp = {
      url = "git+https://github.com/StarPilotHQ/StarPilot?ref=stable&rev=fe2b7d289c14d2c12674b3ad40e96f9506caea0e&shallow=1";
      flake = false;
    };
    # sunnypilot: master and its forked submodules (rednose and teleoprtc match the upstream pins above)
    sunnypilot = {
      url = "git+https://github.com/sunnypilot/sunnypilot?rev=a5e55a425449d09d4f977f56d9a513b75b7e183c&shallow=1";
      flake = false;
    };
    sunnypilot-opendbc = {
      url = "git+https://github.com/sunnypilot/opendbc?rev=1ed5c2331c72d832ad39affeb09ad2eb684f75f6&shallow=1";
      flake = false;
    };
    sunnypilot-panda = {
      url = "git+https://github.com/sunnyhaibin/panda?rev=bb6cef0d604324b515f60f48cf1aba281b3f4e9d&shallow=1";
      flake = false;
    };
    sunnypilot-msgq = {
      url = "git+https://github.com/sunnypilot/msgq?rev=5ae2281f6f2af3b3540eacd37c3365db88638b8d&shallow=1";
      flake = false;
    };
    sunnypilot-tinygrad = {
      url = "git+https://github.com/sunnypilot/tinygrad?rev=8ece463716190a5ccc93d6a0f3894b97f726eae2&shallow=1";
      flake = false;
    };
    sunnypilot-nn-data = {
      url = "git+https://github.com/sunnypilot/neural-network-data?rev=03cac2d30e111e0689c0429cb8c1fe6cb5a905af&shallow=1";
      flake = false;
    };
    # sync-pins: end

    # The RustSec advisory database for cargo-deny (pkgs/rust-deny.nix).
    advisory-db = {
      url = "github:rustsec/advisory-db";
      flake = false;
    };

    # The nixpilot openpilot fork and its forked submodules. Update them with scripts/sync-fork-pins.
    nixpilot-openpilot = {
      url = "git+https://github.com/Princemachiavelli/openpilot?ref=nixpilot-main&rev=f7c1da9fdabcdd2a195b5272490c461f7468f838&shallow=1";
      flake = false;
    };
    nixpilot-opendbc = {
      url = "git+https://github.com/Princemachiavelli/opendbc?ref=nixpilot-main&rev=9eb4531bd244064aae90211ade68ba41c914ecf5&shallow=1";
      flake = false;
    };
    nixpilot-panda = {
      url = "git+https://github.com/Princemachiavelli/panda?ref=nixpilot-main&rev=252ebb44342f23b5b56084fa58429d3f89d07730&shallow=1";
      flake = false;
    };
    # Test only: Subaru Gen2 longitudinal control in place of stop-and-go and MADS (flake/checks.nix)
    nixpilot-opendbc-gen2-long = {
      url = "git+https://github.com/Princemachiavelli/opendbc?ref=nixpilot-gen2-long&rev=39fdaf66c8a6bbe2a32d087c6decb2a737efd36e&shallow=1";
      flake = false;
    };

    # Kernel of AGNOS 20.8 (openpilot's agnos.json): agnos-builder 65b6cbf5 pins this commit. For the uapi headers.
    agnos-kernel = {
      url = "github:commaai/agnos-kernel-sdm845/17cbf506c481e84827f309d5f55f7df71a0694f7";
      flake = false;
    };
    # AGNOS 20.8 itself: build scripts, systemd units, comma scripts, boot.img parameters and signing key.
    # The vendor blobs in it are LFS pointers; they come from the AGNOS system image (os/agnos).
    agnos-builder = {
      url = "github:commaai/agnos-builder/65b6cbf5";
      flake = false;
    };
    # commaai/agnos-builder#779 (suburbazine): Linux 7.3 mainline port for comma four (mici) with CAMSS VFE170 PIX.
    agnos-builder-mainline = {
      url = "github:suburbazine/agnos-builder/6e907cde0729d2f575fd48f2ae1bac47a6cb1ed0";
      flake = false;
    };
    # Older nixpkgs snapshots for systemd 257 and 258 (Linux 4.9 support; docs/architecture.md, "systemd vs Linux 4.9").
    nixpkgs-systemd257 = {
      url = "github:NixOS/nixpkgs/nixos-25.05";
      flake = false;
    };
    nixpkgs-systemd258 = {
      url = "github:NixOS/nixpkgs/nixos-25.11";
      flake = false;
    };
    # vamOS: comma's OS on mainline Linux for the comma 3X and four (overlays/kernels/vamos.nix).
    vamos = {
      url = "github:commaai/vamOS/e00a2665a973f544cfaeac9525eec936efa29f4f";
      flake = false;
    };
    # The two camera paths of vamOS: Spectra on 7.2, CAMSS on 6.18.
    vamos-spectra = {
      url = "github:commaai/vamOS/7626c378c3d5762df673dd14d457631057779d27";
      flake = false;
    };
    vamos-camss = {
      url = "github:commaai/vamOS/c6c24d77aaaded0ecc6e657af1bea143b4534134";
      flake = false;
    };
    # Forked tribuchet (Mic92/tribuchet#452): configurable/mandatory features + Linux extra-sandbox-paths.
    tribuchet = {
      url = "github:Princemachiavelli/tribuchet/feat/custom-features-and-sandbox-paths";
    };
    # Jetlink (zoompilot/jetlink v0.11.2): external big-model inference over USB-C / iOS CDC-NCM.
    jetlink = {
      url = "git+https://github.com/zoompilot/jetlink?ref=refs/tags/v0.11.2&rev=c4261f1b319141aee654194625a6d95c15c33667&shallow=1";
      flake = false;
    };
    # JetPack 7 BYOK mainline kernel support for Jetson Orin NX (anduril/jetpack-nixos#581).
    jetpack-nixos = {
      url = "github:Princemachiavelli/jetpack-nixos/6df1c72730069e8ee16417d287ce15efc5fdf15c";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    inputs@{ flake-parts, ... }:
    flake-parts.lib.mkFlake { inherit inputs; } {
      # Host builds, cross-compiled device images, and TCG/container/GPU tests run on x86_64-linux.
      # aarch64-linux KVM test runners are wired explicitly in flake/vms.nix using the cross-built images.
      systems = [ "x86_64-linux" ];

      imports = [
        ./flake/pkgs.nix
        ./flake/stacks.nix
        ./flake/os.nix
        ./flake/orin.nix
        ./flake/vms.nix
        ./flake/apps.nix
        ./flake/checks.nix
        ./flake/devshell.nix
        ./flake/formatting.nix
      ];
    };
}
