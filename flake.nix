{
  description = "openpilot stack built from selectable forks and patchsets";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

    # Pins match commaai/openpilot master and its submodules. Update all pins together with scripts/sync-pins.
    # The git fetcher (not github: tarballs) keeps the LFS pointer files and export-ignore files unchanged.
    # sync-pins: begin
    openpilot = { url = "git+https://github.com/commaai/openpilot?rev=5df3948e31e94c423a7402d06a19d7c3cf64383d&shallow=1"; flake = false; };
    opendbc = { url = "git+https://github.com/commaai/opendbc?rev=66b4002800e30b0ca28f91f73e7dd872da147c76&shallow=1"; flake = false; };
    panda = { url = "git+https://github.com/commaai/panda?rev=2ac5253ddb7f7533b7f082796cb7016ef71fdd1e&shallow=1"; flake = false; };
    msgq = { url = "git+https://github.com/commaai/msgq?rev=42554d0a6f1cb2e87238c994760078be36cfdb27&shallow=1"; flake = false; };
    rednose = { url = "git+https://github.com/commaai/rednose?rev=b0113ffe5e0cd161275c9216351c75ded5230cdc&shallow=1"; flake = false; };
    teleoprtc = { url = "git+https://github.com/commaai/teleoprtc?rev=f19ceb4553d1d9ccd46cc86f47483564814423ec&shallow=1"; flake = false; };
    tinygrad = { url = "git+https://github.com/tinygrad/tinygrad?rev=9ae5c0bd3d41b172e156ad3298b7be17d9321afe&shallow=1"; flake = false; };
    # StarPilot (FrogPilot line): one tree, the submodules vendored; `stable` is a prebuilt branch with the sources
    starpilot = { url = "git+https://github.com/StarPilotHQ/StarPilot?ref=stable&rev=3a144892408f48222ade82d74c083ebe53137439&shallow=1"; flake = false; };
    # sync-pins: end

    # Kernel of AGNOS 20.8 (openpilot's agnos.json): agnos-builder 65b6cbf5 pins this commit. For the uapi headers.
    agnos-kernel = { url = "github:commaai/agnos-kernel-sdm845/17cbf506c481e84827f309d5f55f7df71a0694f7"; flake = false; };
    # AGNOS 20.8 itself: build scripts, systemd units, comma scripts, boot.img parameters and signing key.
    # The vendor blobs in it are LFS pointers, they come from the AGNOS system image (nix/agnos).
    agnos-builder = { url = "github:commaai/agnos-builder/65b6cbf5"; flake = false; };
    # systemd 257 (the last version with cgroup v1 and Linux 4.9 support) for the NixOS image on the AGNOS kernel:
    # its package from the last NixOS release with it (GOAL.md, "systemd vs Linux 4.9")
    nixpkgs-systemd257 = { url = "github:NixOS/nixpkgs/nixos-25.05"; flake = false; };
    nixpkgs-systemd258 = { url = "github:NixOS/nixpkgs/nixos-25.11"; flake = false; };
    # vamOS: comma's OS on mainline Linux (7.2) for the comma 3X and four. Its kernel patches, device trees and config
    # for the vamOS kernel (overlays/default.nix). Cameras and GPU compute are not done there yet.
    vamos = { url = "github:commaai/vamOS/e00a2665a973f544cfaeac9525eec936efa29f4f"; flake = false; };
    # the two camera paths of vamOS (overlays/default.nix, vamosKernelFor): Spectra on 7.2, CAMSS on 6.18
    vamos-spectra = { url = "github:commaai/vamOS/7626c378c3d5762df673dd14d457631057779d27"; flake = false; };
    vamos-camss = { url = "github:commaai/vamOS/c6c24d77aaaded0ecc6e657af1bea143b4534134"; flake = false; };
  };

  outputs = { self, nixpkgs, ... }@inputs:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs {
        inherit system;
        overlays = [ self.overlays.default ];
        # only the Qualcomm blobs of AGNOS (nix/agnos/vendor.nix)
        config.allowUnfreePredicate = p: lib.getName p == "agnos-vendor";
      };
      # comma device: aarch64-linux, cross-compiled
      pkgsDevice = pkgs.pkgsCross.aarch64-multiplatform;
      # the builder of the KVM variants of the VM tests: an aarch64-linux host with /dev/kvm (nix/agnos/kvm.nix)
      pkgsKvm = import nixpkgs { system = "aarch64-linux"; };
      lib = nixpkgs.lib;

      # opendbc requires Python < 3.13 (pycapnp)
      python = pkgs.python312.withPackages (ps: with ps; [
        cffi
        numpy
        pycapnp
        pycryptodome
        tqdm
        zstandard
      ]);

      components = import ./nix/components.nix;
      opPackages = import ./nix/openpilot-python.nix;
      stack = import ./nix/stack.nix { inherit pkgs pkgsDevice lib python components opPackages; };
      patchsets = import ./patchsets { inherit inputs lib pkgs components; };

      # One attrset of derivations for each patchset
      built = lib.mapAttrs (name: ps: stack.mkStack name ps) patchsets;

      # NixOS in place of AGNOS (proof of concept, nix/agnos), one set for each patchset: the AGNOS release of its
      # tree (agnos.json), or the patchset's agnosManifest
      agnosFor = lib.mapAttrs (name: b: import ./nix/agnos {
        inherit pkgs pkgsDevice pkgsKvm lib nixpkgs opPackages;
        inherit (inputs) agnos-builder agnos-kernel;
        overlay = self.overlays.default;
        openpilotSrc = b.openpilot-src;
        inherit (patchsets.${name}) agnosManifest;
      }) built;
      agnosOf = b: agnosFor.${b.name};
      nixosFor = b: (agnosOf b).nixos b.openpilot-device;
      # the image as an openpilot OS update; the .img.xz files go to a GitHub release of the fork, tag = version
      manifestFor = b: let system = nixosFor b; in (agnosOf b).manifest {
        inherit system;
        baseUrl = "https://github.com/${patchsets.${b.name}.fork}/openpilot/releases/download/${system.config.agnos.version}";
      };
      # the nix branch with the NixOS image as its OS (AGNOS_VERSION, agnos.json): installed from the UI or the
      # installer URL, openpilot's updater flashes the image to the inactive slot (GOAL.md, (2) method a)
      osBranchFor = b: osBranchWith b b.nix-branch (manifestFor b);
      osBranchWith = b: branch: m: pkgs.runCommand "openpilot-os-branch-${b.name}" {
        passthru = { manifest = m; inherit (branch) runtime cache; };
      } ''
        cp -r ${branch} $out
        chmod -R u+w $out
        # system/hardware/comma/agnos.json is a link to it
        cp ${m}/agnos.json $out/openpilot/common/hardware/comma/agnos.json
        sed -i 's|export AGNOS_VERSION="[^"]*"|export AGNOS_VERSION="'"$(< ${m}/VERSION)"'"|' $out/launch_env.sh
        grep -q "AGNOS_VERSION=\"$(< ${m}/VERSION)\"" $out/launch_env.sh
      '';
      # the comma system with openpilot on a recorded drive, in a container on the PC (nix/sim)
      simFor = b: import ./nix/sim { inherit pkgs lib; agnos = agnosOf b; stack = b; };
      # Springbok, the chestnut driving model of openpilot 1.0: the tree has it only compiled for chestnut (AMD GPU on
      # USB, big_driving_tinygrad.pkl), its ONNX is on Hugging Face. The checkpoint of that pkl
      # (f22e06e5-.../56320/96459b27-.../32768), the inputs of the 1.0 driving model: sim-test-springbok-upstream
      springbok = {
        name = "springbok";
        onnx = pkgs.fetchurl {
          name = "springbok_driving_supercombo.onnx";
          url = "https://huggingface.co/commaai/openpilot_driving_models/resolve/main/96459b27-133d-440c-9c50-3eb0f95bcb58/32768/big_driving_supercombo.onnx";
          sha256 = "833d8f965c5db6dcfdf4ef6a5ac29e1470283b3e10bb6c0fd9094c3cca5b6432";
        };
      };
      # the patchset's panda firmware on an emulated STM32H725 (Renode), through its panda library (nix/panda-renode)
      pandaRenodeTest = b: pkgs.callPackage ./nix/panda-renode {
        inherit (b) name;
        pandaFw = b.panda-fw;
        pandaSrc = b.panda-src;
        opendbcSrc = b.opendbc-src;
      };

      # Flatten to "<component>-<patchset>" for nix build/flake check
      flatten = sel: lib.concatMapAttrs
        (psName: b: lib.mapAttrs' (n: v: lib.nameValuePair "${n}-${psName}" v) (sel b))
        built;
    in
    {
      inherit patchsets;

      # Package changes against nixpkgs, also for use in other flakes
      overlays.default = import ./overlays { inherit (inputs) agnos-kernel nixpkgs-systemd257 nixpkgs-systemd258 vamos vamos-spectra vamos-camss; };

      # The VM tests with KVM in place of TCG (nix/agnos/kvm.nix): their derivations are for an aarch64-linux builder
      # with the kvm feature (a bare-metal arm64 host as a remote builder of this x86_64 host); the images in them
      # are the cross-built ones of packages.x86_64-linux. Real timing for the comparison with AGNOS.
      packages.aarch64-linux = flatten (b: let a = agnosOf b; in {
        agnos-vm-test-kvm = a.vm-test-kvm (nixosFor b);
        agnos-vm-test-vamos-kvm = a.vm-test-kvm (a.nixosWith b.openpilot-device [ { agnos.kernel = "vamos"; } ]);
        # the NixOS image against AGNOS: boot, memory, CPU placement and use, latency (nix/agnos/baseline.nix)
        agnos-baseline-kvm = a.baseline-kvm (nixosFor b);
        agnos-stock-vm-test-kvm = a.stock-vm-test-kvm { branch = b.nix-branch-vm; kernel = pkgsDevice.agnosKernel; };
        agnos-ab-vm-test-kvm = let
          m = a.manifest { system = nixosFor b; baseUrl = "http://127.0.0.1:8000"; };
        in a.ab-vm-test-kvm {
          system = nixosFor b;
          osBranch = osBranchWith b b.nix-branch-vm m;
          manifest = m;
          kernel = pkgsDevice.agnosKernel;
        };
      });

      packages.${system} = flatten (b: {
        inherit (b) opendbc-src panda-fw openpilot-tree openpilot-src;
        panda-renode-test = pandaRenodeTest b;
      } // lib.optionalAttrs (b ? mapd) {
        # StarPilot's map service, built by Nix (nix/starpilot/mapd.nix), and its launch check
        inherit (b) mapd mapd-preflight;
      } // lib.optionalAttrs (b ? bundles) {
        # StarPilot's vendored runtime programs, built by Nix (nix/starpilot/bundles.nix), and their checks
        inherit (b) bundles bundles-preflight;
      } // {
        openpilot-host-minimal = b.openpilot-host { };
        openpilot-host = b.openpilot-host { minimal = false; };
        inherit (b) openpilot-device;
        # the Nix build as a branch for stock AGNOS (store in /data/nix), and its install test on an Ubuntu root
        inherit (b) nix-branch nix-branch-test;
        # NixOS for the device with this patchset: system closure and system partition image
        agnos-nixos = (nixosFor b).config.system.build.toplevel;
        # the stock AGNOS release of the patchset, unpacked
        agnos-reference = (agnosOf b).reference;
        agnos-system-img = (agnosOf b).system-img (nixosFor b);
        agnos-compare = (agnosOf b).compare (nixosFor b);
        # the device image (systemd 257) on the AGNOS 4.9 kernel in QEMU's virt machine
        agnos-vm-test = (agnosOf b).vm-test (nixosFor b);
        # the same image with nixpkgs' systemd in place of 257 (258+ needs Linux 5.4, 260+ 5.10): does it boot on 4.9?
        agnos-vm-test-systemd-current = (agnosOf b).vm-test ((agnosOf b).nixosWith b.openpilot-device [ { agnos.systemd = "current"; } ]);
        agnos-vm-test-systemd257 = (agnosOf b).vm-test ((agnosOf b).nixosWith b.openpilot-device [ { agnos.systemd = "257"; } ]);
        # the image on the vamOS mainline kernel (7.3) with nixpkgs' systemd, no 4.9 patches
        agnos-vm-test-vamos = (agnosOf b).vm-test ((agnosOf b).nixosWith b.openpilot-device [ { agnos.kernel = "vamos"; } ]);
        # the two camera paths of vamOS: the camera does not probe in QEMU, the image must still boot
        agnos-vm-test-vamos-spectra = (agnosOf b).vm-test ((agnosOf b).nixosWith b.openpilot-device [ { agnos.kernel = "vamos"; agnos.camera = "spectra"; } ]);
        agnos-vm-test-vamos-camss = (agnosOf b).vm-test ((agnosOf b).nixosWith b.openpilot-device [ { agnos.kernel = "vamos"; agnos.camera = "camss"; } ]);
        # install method (1): stock AGNOS (the reference image) on the 4.9 kernel in QEMU, the nix branch installed
        agnos-stock-vm-test = (agnosOf b).stock-vm-test { branch = b.nix-branch-vm; kernel = pkgsDevice.agnosKernel; };
        # openpilot OS update of the image (agnos.json, boot and system .img.xz) and its install test with agnos.py
        agnos-manifest = manifestFor b;
        agnos-manifest-check = (agnosOf b).manifest-check (manifestFor b);
        os-branch = osBranchFor b;
        # method (2) in QEMU: the OS update of stock AGNOS to slot b, then the boot of slot b (nix/agnos/ab-vm.nix)
        agnos-ab-vm-test = let
          m = (agnosOf b).manifest { system = nixosFor b; baseUrl = "http://127.0.0.1:8000"; };
        in (agnosOf b).ab-vm-test {
          system = nixosFor b;
          osBranch = osBranchWith b b.nix-branch-vm m;
          manifest = m;
          kernel = pkgsDevice.agnosKernel;
        };
        # NixOS tests: the comma system and openpilot on the demo route in a container. CPU models (sandbox),
        # CUDA models (driver outside the sandbox, see README)
        sim-test = (simFor b).test { };
        sim-test-cuda = (simFor b).test { modelDevice = "CUDA:PTX"; };
        # current NixOS modules with systemd 257 (the version for the AGNOS 4.9 kernel), cgroup v1, in a VM
        agnos-systemd257-test = (simFor b).systemd257-test;
      }) // {
        default = built.ascent-2023.panda-fw;
        # Python for the openpilot processes on the comma device (aarch64), cross-compiled
        openpilot-device-python = pkgsDevice.python312.withPackages opPackages.run;
        # AGNOS kernel (cross-compiled) and the parts of the NixOS replacement that do not depend on the patchset
        agnos-kernel = pkgsDevice.agnosKernel;
        agnos-boot-img = agnosFor.upstream.boot-img;
        # the vamOS mainline kernel (vamOS: Linux 7.2; here nixpkgs 7.3) and its boot.img
        vamos-kernel = pkgsDevice.vamosKernel;
        vamos-kernel-spectra = pkgsDevice.vamosKernelFor "spectra";
        vamos-kernel-camss = pkgsDevice.vamosKernelFor "camss";
        vamos-spectra-camera = (pkgsDevice.vamosKernelPackagesFor "spectra").spectra-camera;
        vamos-boot-img = agnosFor.upstream.vamos-boot-img;
        agnos-vendor = agnosFor.upstream.vendor;
        agnos-comma-userspace = agnosFor.upstream.commaUserspace;
        # comma's AGNOS (upstream pin) against StarPilot's: versions, boot image, files, units, venv packages
        agnos-reference-diff = pkgs.callPackage ./nix/agnos/reference-diff.nix {
          a = agnosFor.upstream.reference;
          b = agnosFor.starpilot.reference;
        };
      };

      checks.${system} = flatten (b: { inherit (b) opendbc-safety-tests opendbc-misra opendbc-car-tests panda-fw openpilot-src; panda-renode-test = pandaRenodeTest b; }
        // lib.optionalAttrs (b ? mapd-preflight) { inherit (b) mapd-preflight; }
        // lib.optionalAttrs (b ? bundles-preflight) { inherit (b) bundles-preflight; });

      # nix run .#deploy-<patchset> [-- --dry-run]: push the patchset as an installable openpilot branch
      apps.${system} = flatten (b: {
        deploy = { type = "app"; program = "${b.deploy}/bin/deploy-${b.name}"; };
        # nix run .#deploy-nix-<patchset>: the Nix build as branch <patchset>-nix, the closure to the binary cache
        deploy-nix = { type = "app"; program = "${pkgs.writeShellScript "deploy-nix-${b.name}" ''
          exec ${b.deploy}/bin/deploy-${b.name} --tree ${b.nix-branch} --branch ${b.name}-nix \
            --closure ${b.nix-branch.runtime} --cache ${b.nix-branch.cache} "$@"
        ''}"; };
        # nix run .#deploy-os-<patchset>: the same with the NixOS image (branch <patchset>-os, release <version>)
        deploy-os = let o = osBranchFor b; in { type = "app"; program = "${pkgs.writeShellScript "deploy-os-${b.name}" ''
          exec ${b.deploy}/bin/deploy-${b.name} --tree ${o} --branch ${b.name}-os \
            --closure ${b.nix-branch.runtime} --cache ${b.nix-branch.cache} \
            --release ${o.manifest} --tag ${o.manifest.version} "$@"
        ''}"; };
        # nix run .#flash-<patchset> -- <ssh destination> [--reboot]: the NixOS image to the inactive slot (development)
        flash = { type = "app"; program = "${pkgs.writeShellApplication {
          name = "flash-${b.name}";
          runtimeInputs = with pkgs; [ openssh jq python3 ];
          text = ''exec bash ${./nix/agnos/flash.sh} ${manifestFor b} "$@"'';
        }}/bin/flash-${b.name}"; };
        # nix run .#model-runner-<patchset>: models on a tinygrad device (CUDA) against the CPU reference
        model-runner = { type = "app"; program = "${b.model-runner}/bin/model-runner-${b.name}"; };
        # nix run .#ui-replay-<patchset>: the openpilot UI on the PC with a replayed route (default: demo route)
        ui-replay = { type = "app"; program = "${b.ui-replay}/bin/ui-replay-${b.name}"; };
        # nix run .#sim-test-<patchset> [-- OUT_DIR]: the container test with CUDA models, outside the sandbox
        sim-test = let r = (simFor b).runTest { modelDevice = "CUDA:PTX"; }; in { type = "app"; program = "${r}/bin/${r.name}"; };
        # the same with the relaxed personality: no AccelBoost (0.11), the plan of the recorded 0.10.4 drive
        # nix run .#gpu-vm-model-test-<patchset>: model-runner bench (CUDA against the CPU reference) in the GPU guest
        gpu-vm-model-test = let vm = import ./nix/gpu/vm.nix {
          inherit nixpkgs lib; memory = 8192; test = "${b.model-runner}/bin/model-runner-${b.name} bench";
        }; in { type = "app"; program = "${pkgs.writeShellScript "gpu-vm-model-test-${b.name}" ''
          exec ${pkgs.bash}/bin/bash ${./nix/gpu/gpu-vm-test.sh} ${vm}/bin/run-nixos-vm ${lib.escapeShellArgs vm.functions}
        ''}"; };
        sim-test-relaxed = let r = (simFor b).runTest { modelDevice = "CUDA:PTX"; personality = "relaxed"; }; in { type = "app"; program = "${r}/bin/${r.name}"; };
      } // lib.optionalAttrs (b.name == "upstream") {
        # the same with Springbok in place of the on-device model (Scarab): the model inputs of openpilot 1.0
        sim-test-springbok = let r = (simFor b).runTest { modelDevice = "CUDA:PTX"; drivingModel = springbok; }; in { type = "app"; program = "${r}/bin/${r.name}"; };
      }) // {
        # nix run .#gpu-vm-test: the GPU (on vfio-pci) in a KVM guest, nvidia-smi and a CUDA kernel (outside the sandbox)
        gpu-vm-test = let vm = import ./nix/gpu/vm.nix { inherit nixpkgs lib; }; in { type = "app"; program = "${pkgs.writeShellScript "gpu-vm-test" ''
          exec ${pkgs.bash}/bin/bash ${./nix/gpu/gpu-vm-test.sh} ${vm}/bin/run-nixos-vm ${lib.escapeShellArgs vm.functions}
        ''}"; };
        # nix run .#gpu-driver -- nvidia|vfio|status: the GPU for CUDA on the host (nspawn tests) or for the VMs (root)
        gpu-driver = { type = "app"; program = "${pkgs.writeShellApplication {
          name = "gpu-driver";
          runtimeInputs = with pkgs; [ kmod psmisc coreutils ];
          text = ''exec bash ${./nix/gpu/gpu-driver.sh} "$@"'';
        }}/bin/gpu-driver"; };
      };

      devShells.${system}.default = pkgs.mkShell {
        # opendbc builds libsafety with -O0 -Werror, fortify warns without optimization
        hardeningDisable = [ "fortify" ];
        packages = [
          python
          pkgs.scons
          pkgs.gcc-arm-embedded
          pkgs.cppcheck
          pkgs.gcovr
          pkgs.ruff
          pkgs.codespell
          pkgs.git-lfs
          pkgs.uv
        ];
        shellHook = ''
          # Use the nix python, do not let uv download one
          export UV_PYTHON_PREFERENCE=only-system
          export UV_PYTHON=${python}/bin/python
        '';
      };
    };
}
