# Host-side interactive, deploy, flash, container-sim, and VFIO GPU-VM apps (`nix run .#<name>`).
{ inputs, lib, ... }:
{
  perSystem =
    {
      pkgs,
      pkgsDevice,
      stacks,
      deviceVmsFor,
      nixosFor,
      nixosWithModelsFor,
      manifestFor,
      manifestWithModelsFor,
      osBranchFor,
      osBranchWithModelsFor,
      simFor,
      flatten,
      ...
    }:
    let
      springbok = pkgs.callPackage ../tests/sim-container/springbok.nix { };

      mkGpuVmApp =
        {
          name,
          description,
          memory ? 4096,
          test ? null,
        }:
        let
          vm = import ../tests/gpu-vm/vm.nix {
            inherit (inputs) nixpkgs;
            inherit lib memory test;
          };
        in
        {
          type = "app";
          meta.description = description;
          program = "${pkgs.writeShellScript name ''
            exec ${pkgs.bash}/bin/bash ${../tests/gpu-vm/gpu-vm-test.sh} ${vm}/bin/run-nixos-vm ${lib.escapeShellArgs vm.functions}
          ''}";
        };
    in
    {
      apps =
        flatten (
          b:
          let
            sim = simFor.${b.name};
            simApp =
              description: args:
              let
                r = sim.runTest args;
              in
              {
                type = "app";
                meta.description = description;
                program = "${r}/bin/${r.name}";
              };
          in
          {
            # nix run .#flash-<ps> -- <ssh destination> [--reboot]: flash NixOS image to inactive slot (dev)
            flash = {
              type = "app";
              meta.description = "Flash the ${b.name} NixOS image to the device's inactive A/B slot over SSH";
              program = "${
                pkgs.writeShellApplication {
                  name = "flash-${b.name}";
                  runtimeInputs = with pkgs; [
                    openssh
                    jq
                    python3
                  ];
                  text = ''exec bash ${../os/image/flash.sh} ${manifestFor b} "$@"'';
                }
              }/bin/flash-${b.name}";
            };
            # nix run .#switch-<ps> -- <ssh destination> [--boot]: fast incremental NixOS update on a running NixOS device
            switch = {
              type = "app";
              meta.description = "Incrementally update a running Native NixOS device to ${b.name} over SSH";
              program = "${
                pkgs.writeShellApplication {
                  name = "switch-${b.name}";
                  runtimeInputs = with pkgs; [
                    openssh
                    zstd
                    nix
                  ];
                  text = ''exec bash ${../os/image/switch.sh} ${(nixosFor b).config.system.build.toplevel} "$@"'';
                }
              }/bin/switch-${b.name}";
            };
          }
          // lib.optionalAttrs (b ? openpilot-device-with-models) {
            flash-with-models = {
              type = "app";
              meta.description = "Flash the ${b.name} NixOS image (with pre-compiled QCOM models) to the device's inactive A/B slot over SSH";
              program = "${
                pkgs.writeShellApplication {
                  name = "flash-with-models-${b.name}";
                  runtimeInputs = with pkgs; [
                    openssh
                    jq
                    python3
                  ];
                  text = ''exec bash ${../os/image/flash.sh} ${manifestWithModelsFor b} "$@"'';
                }
              }/bin/flash-with-models-${b.name}";
            };
            switch-with-models = {
              type = "app";
              meta.description = "Incrementally update a running Native NixOS device to ${b.name} (with pre-compiled QCOM models) over SSH";
              program = "${
                pkgs.writeShellApplication {
                  name = "switch-with-models-${b.name}";
                  runtimeInputs = with pkgs; [
                    openssh
                    zstd
                    nix
                  ];
                  text = ''exec bash ${../os/image/switch.sh} ${(nixosWithModelsFor b).config.system.build.toplevel} "$@"'';
                }
              }/bin/switch-with-models-${b.name}";
            };
          }
          // {

            # Host evaluation & replay tools
            model-runner = {
              type = "app";
              meta.description = "Compile and evaluate ${b.name} driving/DM models on CUDA:PTX vs CPU reference";
              program = "${b.model-runner}/bin/model-runner-${b.name}";
            };
            ui-replay = {
              type = "app";
              meta.description = "Replay a route in the ${b.name} openpilot UI (--web for noVNC, --live for live decisions)";
              program = "${b.ui-replay}/bin/ui-replay-${b.name}";
            };

            # Type 3 (host GPU): systemd-nspawn container test with CUDA:PTX models outside the sandbox
            sim-test = simApp "Run ${b.name} systemd-nspawn drive simulation with host CUDA" {
              modelDevice = "CUDA:PTX";
            };
            sim-test-relaxed =
              simApp "Run ${b.name} systemd-nspawn drive simulation with host CUDA (relaxed personality)"
                {
                  modelDevice = "CUDA:PTX";
                  personality = "relaxed";
                };

            # Type 4: model-runner bench (CUDA vs CPU) inside the VFIO GPU KVM guest
            gpu-vm-model-test = mkGpuVmApp {
              name = "gpu-vm-model-test-${b.name}";
              description = "Run ${b.name} model-runner bench inside a VFIO GPU KVM guest";
              memory = 8192;
              test = "${b.model-runner}/bin/model-runner-${b.name} bench";
            };
          }
          # Deploy apps (pass `--fork <owner>` for patchsets without a default fork)
          // {
            # Method (0): push patched source branch (stock AGNOS builds with scons on device)
            deploy = {
              type = "app";
              meta.description = "Push ${b.name} patched source branch to GitHub fork (Method 0: on-device scons)";
              program = "${b.deploy}/bin/deploy-${b.name}";
            };
            # Method (1): push Nix branch (<ps>-nix) and upload closure to binary cache
            deploy-nix = {
              type = "app";
              meta.description = "Push ${b.name}-nix branch and upload /data/nix closure (Method 1: stock AGNOS)";
              program = "${pkgs.writeShellScript "deploy-nix-${b.name}" ''
                exec ${b.deploy}/bin/deploy-${b.name} --tree ${b.nix-branch} --branch ${b.name}-nix \
                  --closure ${b.nix-branch.runtime} --cache ${lib.escapeShellArg b.nix-branch.cache} "$@"
              ''}";
            };
            # Method (2): push OS branch (<ps>-os) and publish NixOS image release
            deploy-os =
              let
                o = osBranchFor b;
              in
              {
                type = "app";
                meta.description = "Push ${b.name}-os branch and publish NixOS OTA release (Method 2: native NixOS)";
                program = "${pkgs.writeShellScript "deploy-os-${b.name}" ''
                  exec ${b.deploy}/bin/deploy-${b.name} --tree ${o} --branch ${b.name}-os \
                    --closure ${b.nix-branch.runtime} --cache ${lib.escapeShellArg b.nix-branch.cache} \
                    --release ${o.manifest} --tag ${o.manifest.version} "$@"
                ''}";
              };
          }
          // lib.optionalAttrs (b ? openpilot-device-with-models) {
            deploy-nix-with-models = {
              type = "app";
              meta.description = "Push ${b.name}-nix branch with pre-compiled QCOM models and upload closure (Method 1)";
              program = "${pkgs.writeShellScript "deploy-nix-with-models-${b.name}" ''
                exec ${b.deploy}/bin/deploy-${b.name} --tree ${b.nix-branch-with-models} --branch ${b.name}-nix \
                  --closure ${b.nix-branch-with-models.runtime} --cache ${lib.escapeShellArg b.nix-branch-with-models.cache} "$@"
              ''}";
            };
            deploy-os-with-models =
              let
                o = osBranchWithModelsFor b;
              in
              {
                type = "app";
                meta.description = "Push ${b.name}-os branch and publish NixOS OTA release with pre-compiled QCOM models (Method 2)";
                program = "${pkgs.writeShellScript "deploy-os-with-models-${b.name}" ''
                  exec ${b.deploy}/bin/deploy-${b.name} --tree ${o} --branch ${b.name}-os \
                    --closure ${b.nix-branch-with-models.runtime} --cache ${lib.escapeShellArg b.nix-branch-with-models.cache} \
                    --release ${o.manifest} --tag ${o.manifest.version} "$@"
                ''}";
              };
          }
          // lib.optionalAttrs (b.name == "upstream") {
            # Springbok (openpilot 1.0 chestnut driving model) in place of the on-device model
            sim-test-springbok =
              simApp "Run upstream systemd-nspawn drive simulation with the Springbok 1.0 model on host CUDA"
                {
                  modelDevice = "CUDA:PTX";
                  drivingModel = springbok;
                };
          }
        )
        // {
          # Type 4: VFIO GPU KVM guest smoke test (nvidia-smi + CUDA SAXPY)
          gpu-vm-test = mkGpuVmApp {
            name = "gpu-vm-test";
            description = "Boot VFIO GPU KVM guest and verify nvidia-smi and CUDA SAXPY";
          };

          # Switch host GPU between nvidia (nspawn CUDA tests) and vfio-pci (GPU KVM guest)
          gpu-driver = {
            type = "app";
            meta.description = "Switch host NVIDIA GPU between nvidia (host CUDA) and vfio-pci (KVM guest)";
            program = "${
              pkgs.writeShellApplication {
                name = "gpu-driver";
                runtimeInputs = with pkgs; [
                  kmod
                  psmisc
                  coreutils
                ];
                text = ''exec bash ${../tests/gpu-vm/gpu-driver.sh} "$@"'';
              }
            }/bin/gpu-driver";
          };

          # Bootstrap persistent static aarch64 Nix (/data/nix -> /nix) on a stock AGNOS comma device over SSH
          bootstrap-nix = {
            type = "app";
            meta.description = "Install static aarch64 Nix (/data/nix -> /nix) on a stock AGNOS comma device over SSH";
            program = "${
              pkgs.writeShellApplication {
                name = "bootstrap-nix";
                runtimeInputs = with pkgs; [
                  openssh
                  coreutils
                  gawk
                ];
                text = ''exec bash ${../openpilot/deploy/bootstrap-nix-ssh.sh} ${pkgsDevice.pkgsStatic.nix}/bin/nix ${../openpilot/deploy/bootstrap-nix.sh} "$@"'';
              }
            }/bin/bootstrap-nix";
          };

          # Bootstrap and register Tailscale (/data/tailscale) on a comma device over SSH (stock AGNOS or NixOS)
          bootstrap-tailscale = {
            type = "app";
            meta.description = "Install and register Tailscale (/data/tailscale) on a comma device over SSH";
            program = "${
              pkgs.writeShellApplication {
                name = "bootstrap-tailscale";
                runtimeInputs = with pkgs; [
                  openssh
                  coreutils
                  gawk
                  curl
                  jq
                ];
                text = ''exec bash ${../openpilot/deploy/bootstrap-tailscale-ssh.sh} ${pkgsDevice.tailscale-static}/bin/tailscaled ${../openpilot/deploy/bootstrap-tailscale.sh} "$@"'';
              }
            }/bin/bootstrap-tailscale";
          };

          # Interactive comma four (mici) QEMU + noVNC hardware mockup showing full boot + Rust nixpilot-ui
          vm-ui =
            let
              runner =
                deviceVmsFor.example-ascent-2023-mainline-pix-sng.tcg.ui-mockup
                  (nixosFor stacks.example-ascent-2023-mainline-pix-sng);
            in
            {
              type = "app";
              meta.description = "Interactive comma four (mici) QEMU + noVNC mockup showing full boot sequence and Rust nixpilot-ui";
              program = "${runner}/bin/nixpilot-vm-ui";
            };

          # Interactive web viewer & deterministic GIF recorder for real closed-loop sim JSONs and QEMU/Renode HIL logs
          sim-viewer =
            let
              viewerPython = pkgs.python312.withPackages (ps: [ ps.pillow ]);
            in
            {
              type = "app";
              meta.description = "Interactive browser viewer and GIF exporter for closed-loop turn sim JSONs and QEMU/Renode HIL logs";
              program = "${
                pkgs.writeShellApplication {
                  name = "sim-viewer";
                  runtimeInputs = [ viewerPython ];
                  text = ''
                    export NIXPILOT_FONT_DIR="${pkgs.dejavu_fonts}/share/fonts/truetype"
                    exec python3 ${../tools/sim-viewer}/viewer.py "$@"
                  '';
                }
              }/bin/sim-viewer";
            };

          # Deterministic drive segment classifier, DuckDB Parquet + Cloudflare R2 catalog, and interactive web explorer
          drive-index =
            let
              drivePython = pkgs.python312.withPackages (ps: [ ps.boto3 ]);
            in
            {
              type = "app";
              meta.description = "Classify, sync to Cloudflare R2 + DuckDB Parquet, query, and browse openpilot drive segments";
              program = "${
                pkgs.writeShellApplication {
                  name = "drive-index";
                  runtimeInputs = [
                    drivePython
                    pkgs.duckdb
                    pkgs.ffmpeg-headless
                    pkgs.openssh
                  ];
                  text = ''
                    exec python3 ${../tools/drive-index}/drive_index.py "$@"
                  '';
                }
              }/bin/drive-index";
            };
        };
    };
}
