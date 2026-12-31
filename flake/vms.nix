# All VM and container test environments, consistent across x86_64-linux (TCG / NixOS VM / nspawn)
# and aarch64-linux (KVM runners wrapping the x86_64-linux cross-compiled device images).
#
# Only sensible patchset x OS combinations are instantiated:
#   - AGNOS 4.9 patchsets (upstream, starpilot): 4.9 boot, stock-install, ab-update (+ KVM baseline)
#   - Mainline patchsets (mainline -> vamos/spectra, mainline-camss -> vamos/camss, mainline-pix -> agnos-mainline/camss-pix): matched boot
#   - OS compatibility matrix: generated from os/modules/compat.nix for every valid (kernel, camera) pair,
#     plus legacy systemd 257/current and x86_64 NixOS systemd-257 on upstream
{
  lib,
  withSystem,
  ...
}:
let
  compat = import ../os/modules/compat.nix;

  mkDeviceVmSet =
    {
      runner,
      includeBaseline,
      stacks,
      patchsets,
      osFor,
      nixosFor,
      osBranchWith,
      npPkgsDevice,
    }:
    lib.mapAttrs (
      name: b:
      let
        ps = patchsets.${name};
        os = osFor.${name};
        sys = nixosFor b;
        vms = runner name;
      in
      if ps.deviceKernel == "agnos" then
        {
          boot = vms.boot sys;
          stock-install = vms.stock-install {
            branch = b.nix-branch-vm;
            kernel = npPkgsDevice.agnosKernel;
          };
          ab-update =
            let
              m = os.manifest {
                system = sys;
                baseUrl = "http://127.0.0.1:8000";
              };
            in
            vms.ab-update {
              system = sys;
              osBranch = osBranchWith b b.nix-branch-vm m;
              manifest = m;
              kernel = npPkgsDevice.agnosKernel;
            };
        }
        // lib.optionalAttrs includeBaseline {
          baseline = vms.baseline sys;
        }
      else
        {
          # Mainline patchset (vamos spectra/camss or agnos-mainline camss-pix): boots matched kernel & camera config
          boot = vms.boot sys;
        }
    ) stacks;

  # Generate one os-matrix.<kernel>-<camera> boot test per valid pair in os/modules/compat.nix
  mkCompatMatrix =
    {
      runnerFor,
      stacks,
      patchsets,
      osFor,
      nixosFor,
    }:
    let
      upstreamOs = osFor.upstream;
      upstreamDev = stacks.upstream.openpilot-device;
      matchingPatchset =
        kernel: camera:
        lib.findFirst (
          n:
          let
            ps = patchsets.${n};
          in
          lib.elem ps.kind [
            "reference"
            "platform"
          ]
          && ps.deviceKernel == kernel
          && ps.osCamera == camera
        ) null (lib.attrNames patchsets);
    in
    lib.concatMapAttrs (
      kernel: spec:
      lib.listToAttrs (
        map (
          camera:
          let
            psName = matchingPatchset kernel camera;
            sys =
              if psName != null then
                nixosFor stacks.${psName}
              else
                upstreamOs.nixosWith upstreamDev [
                  {
                    nixpilot.kernel = kernel;
                    nixpilot.camera = camera;
                    # upstream openpilot has no mainline support: this test is only for the OS
                    nixpilot.allowUnsupportedKernel = true;
                  }
                ];
            vmRunner = runnerFor (if psName != null then psName else "upstream");
          in
          lib.nameValuePair "${kernel}-${camera}" (vmRunner.boot sys)
        ) spec.cameras
      )
    ) compat;
in
{
  perSystem =
    {
      pkgs,
      npPkgs,
      npPkgsDevice,
      stacks,
      patchsets,
      osFor,
      nixosFor,
      osBranchWith,
      deviceVmsFor,
      simFor,
      ...
    }:
    let
      upstreamOs = osFor.upstream;
      upstreamDev = stacks.upstream.openpilot-device;
      upstreamTcg = deviceVmsFor.upstream.tcg;
    in
    {
      legacyPackages.vms = {
        # Type 1 (TCG): aarch64 QEMU device VMs emulated on x86_64 via TF-A
        device-tcg = mkDeviceVmSet {
          runner = name: deviceVmsFor.${name}.tcg;
          includeBaseline = false;
          inherit
            stacks
            patchsets
            osFor
            nixosFor
            osBranchWith
            npPkgsDevice
            ;
        };

        # OS-layer compatibility matrix: every valid (kernel, camera) pair from compat.nix + legacy systemd checks
        os-matrix =
          mkCompatMatrix {
            runnerFor = name: deviceVmsFor.${name}.tcg;
            inherit
              stacks
              patchsets
              osFor
              nixosFor
              ;
          }
          // {
            # U-Boot -> systemd-boot -> Linux, with the ESP that NixOS writes
            uefi-boot = deviceVmsFor.nixpilot.tcg.uefi-boot (nixosFor stacks.nixpilot);
            # /firmware and /dsp of the other slot (nixos-init reads androidboot.slot_suffix=)
            slot-b = deviceVmsFor.nixpilot.tcg.boot-slot-b (nixosFor stacks.nixpilot);
            systemd-257 = upstreamTcg.boot (upstreamOs.nixosWith upstreamDev [ { nixpilot.systemd = "257"; } ]);
            # Type 2: x86_64 NixOS VM on Linux 6.1 testing comma-system + systemd-legacy + isolation
            nixos-systemd-257 = import ../tests/nixos-vm/systemd-legacy.nix {
              inherit pkgs npPkgs;
              os = upstreamOs;
              stack = stacks.upstream;
            };
            # Type 2: x86_64 NixOS VM testing the live switch between profiles with a fake openpilot
            nixos-live-switch = import ../tests/nixos-vm/live-switch.nix {
              inherit pkgs npPkgs;
              os = osFor.nixpilot;
              stack = stacks.nixpilot;
            };
            # Type 2: x86_64 NixOS VM testing open Wi-Fi networks and captive portals (mac80211_hwsim)
            nixos-open-wifi = import ../tests/nixos-vm/open-wifi.nix { inherit pkgs; };
            # Type 2: x86_64 NixOS VM testing the band choice and the LTE fallback of Wi-Fi (mac80211_hwsim)
            nixos-wifi-fallback = import ../tests/nixos-vm/wifi-fallback.nix { inherit pkgs; };
            # Type 2: x86_64 NixOS VM testing standalone V-ASM (emulated dsp_runner + libvasm_prep)
            # and Vision Speed/STOP Signs (live VisionIPC + OpenCV ONNX + cereal)
            nixos-dsp-vision = import ../tests/nixos-vm/dsp-vision.nix {
              inherit pkgs npPkgs;
              os = osFor.nixpilot;
              stack = stacks.nixpilot;
            };
          };

        # Interactive comma four (mici) QEMU + noVNC mockup (waits for browser GUI click to start boot)
        ui-mockup = deviceVmsFor.nixpilot.tcg.ui-mockup (nixosFor stacks.nixpilot);

        # Type 3: systemd-nspawn container live simulation on the demo route
        sim = lib.mapAttrs (_: s: {
          cpu = s.test { };
          cuda = s.test { modelDevice = "CUDA:PTX"; };
        }) simFor;
      };
    };

  # Type 1 (KVM): consistent structure on aarch64-linux for an arm64 remote builder with /dev/kvm.
  # Images are the x86_64-linux cross-compiled ones (no native arm64 rebuild of openpilot or kernels).
  flake.legacyPackages.aarch64-linux.vms = withSystem "x86_64-linux" (
    {
      npPkgsDevice,
      stacks,
      patchsets,
      osFor,
      nixosFor,
      osBranchWith,
      deviceVmsFor,
      ...
    }:
    {
      device-kvm = mkDeviceVmSet {
        runner = name: deviceVmsFor.${name}.kvm;
        includeBaseline = true;
        inherit
          stacks
          patchsets
          osFor
          nixosFor
          osBranchWith
          npPkgsDevice
          ;
      };

      os-matrix = mkCompatMatrix {
        runnerFor = name: deviceVmsFor.${name}.kvm;
        inherit
          stacks
          patchsets
          osFor
          nixosFor
          ;
      };

      ui-mockup = deviceVmsFor.nixpilot.kvm.ui-mockup (nixosFor stacks.nixpilot);
    }
  );
}
