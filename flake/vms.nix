# All VM and container test environments, consistent across x86_64-linux (TCG / NixOS VM / nspawn)
# and aarch64-linux (KVM runners wrapping the x86_64-linux cross-compiled device images).
#
# Only sensible patchset x OS combinations are instantiated:
#   - AGNOS 4.9 patchsets (upstream, ascent-2023, starpilot): 4.9 boot, stock-install, ab-update (+ KVM baseline)
#   - vamOS mainline patchsets (mainline -> spectra, mainline-camss -> camss): matched vamOS boot
#   - OS compatibility matrix (systemd 257/current, vamOS without camera, x86_64 NixOS systemd-257): once on upstream
{
  lib,
  withSystem,
  ...
}:
let
  mkDeviceVmSet =
    {
      runner,
      includeBaseline,
      stacks,
      patchsets,
      osFor,
      nixosFor,
      osBranchWith,
      pkgsDevice,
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
            kernel = pkgsDevice.agnosKernel;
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
              kernel = pkgsDevice.agnosKernel;
            };
        }
        // lib.optionalAttrs includeBaseline {
          baseline = vms.baseline sys;
        }
      else
        {
          # vamOS mainline patchset (spectra or camss): boots the matched vamOS kernel & camera config
          boot = vms.boot sys;
        }
    ) stacks;
in
{
  perSystem =
    {
      pkgs,
      pkgsDevice,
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
            pkgsDevice
            ;
        };

        # OS-layer compatibility matrix (evaluated once against upstream, not duplicated per patchset)
        os-matrix = {
          systemd-257 = upstreamTcg.boot (upstreamOs.nixosWith upstreamDev [ { nixpilot.systemd = "257"; } ]);
          systemd-current = upstreamTcg.boot (
            upstreamOs.nixosWith upstreamDev [ { nixpilot.systemd = "current"; } ]
          );
          vamos-none = upstreamTcg.boot (upstreamOs.nixosWith upstreamDev [ { nixpilot.kernel = "vamos"; } ]);
          # Type 2: x86_64 NixOS VM on Linux 6.1 testing comma-system + systemd-legacy + isolation
          nixos-systemd-257 = import ../tests/nixos-vm/systemd-legacy.nix {
            inherit pkgs;
            os = upstreamOs;
            stack = stacks.upstream;
          };
        };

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
      pkgsDevice,
      stacks,
      patchsets,
      osFor,
      nixosFor,
      osBranchWith,
      deviceVmsFor,
      ...
    }:
    let
      upstreamOs = osFor.upstream;
      upstreamDev = stacks.upstream.openpilot-device;
    in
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
          pkgsDevice
          ;
      };

      os-matrix = {
        vamos-none = deviceVmsFor.upstream.kvm.boot (
          upstreamOs.nixosWith upstreamDev [ { nixpilot.kernel = "vamos"; } ]
        );
      };
    }
  );
}
