# The comma system (nix/agnos/system.nix) with openpilot on a recorded drive (openpilot.nix), on the PC.
#
#   module         the NixOS module of the test machine, for a container or a VM
#   test           NixOS test with a systemd-nspawn container: the units start, every decision process sends,
#                  the UI renders (screenshot), check.py compares with the recorded drive (JSON in $out).
#                  modelDevice "CPU" runs in the Nix sandbox. "CUDA:PTX" binds the NVIDIA devices and the host
#                  driver into the container: run the driver outside the sandbox (README).
#
# What this does not test: the device boot (AGNOS 4.9 kernel, systemd version, boot.img), the Qualcomm blobs,
# the aarch64 build, the hardware units. The container uses the kernel of the PC.
{ pkgs, lib, agnos, stack }:
let
  route = pkgs.callPackage ./demo-route.nix { };
  tree = stack.openpilot-host-full;
  python = stack.runPython;
  env = stack.hostEnvVars tree;
  commaUserspace = pkgs.callPackage ../agnos/comma-userspace.nix { inherit (agnos) reference; inherit python; };

  check = pkgs.writeShellScriptBin "openpilot-sim-check" ''
    ${lib.concatStrings (lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}\n") env)}
    export HOME=/home/comma
    exec ${python}/bin/python ${./check.py} ${route} "$@"
  '';

  module = { modelDevice ? "CPU", web ? false }: { lib, ... }: {
    imports = [ ../agnos/system.nix ./openpilot.nix ];
    agnos = { inherit commaUserspace python; openpilot = tree; };
    openpilotSim = {
      inherit tree python env route modelDevice;
      modelRunner = ../model_runner.py;
      web.enable = web;
    };
    environment.systemPackages = [ check ];
    # no hardware, no network management in the machine
    networking.networkmanager.enable = false;
    services.timesyncd.enable = false;
    # the container uses the resolv.conf of the host
    services.resolved.enable = lib.mkForce false;
    system.stateVersion = "26.11";
  };

  nixosTest = { modelDevice ? "CPU" }: let cuda = modelDevice != "CPU"; in pkgs.testers.runNixOSTest {
    name = "openpilot-sim-${stack.name or "openpilot"}${lib.optionalString cuda "-cuda"}";
    containers.comma = {
      imports = [ (module { inherit modelDevice; }) ];
      # CUDA without PCI passthrough: the container uses the driver of the host kernel. libcuda must be the
      # one of the host (the same version as the kernel module), so /run/opengl-driver comes from the host.
      virtualisation.systemd-nspawn.options = lib.optionals cuda [
        "--bind=/dev/nvidia0" "--bind=/dev/nvidiactl" "--bind=/dev/nvidia-uvm" "--bind=/dev/nvidia-uvm-tools"
        "--bind-ro=/run/opengl-driver"
      ];
    };
    testScript = ''
      comma.start()
      comma.wait_for_unit("openpilot.target")
      for u in ["openpilot-modeld", "openpilot-dmonitoringmodeld", "openpilot-selfdrived", "openpilot-controlsd",
                "openpilot-plannerd", "openpilot-radard", "openpilot-dmonitoringd", "openpilot-replay", "openpilot-ui"]:
          comma.wait_for_unit(u + ".service")
      # the models load (CUDA: compile) before modelV2 starts
      comma.wait_until_succeeds("journalctl -u openpilot-modeld | grep -q 'modeld starting'", timeout=1800)
      comma.wait_until_succeeds("journalctl -u openpilot-dmonitoringmodeld | grep -q 'dmonitoringmodeld starting'", timeout=1800)
      comma.sleep(20)
      comma.succeed("DISPLAY=:0 xwd -root -silent | magick xwd:- /tmp/ui.png")
      comma.copy_from_machine("/tmp/ui.png")
      # model_runner.py logs (and saves) the first non-finite model output
      nan = comma.execute("journalctl -u openpilot-modeld -o cat | grep nan-debug: | head -n 3")[1]
      if nan:
          print(nan)
          if comma.execute("test -e /var/cache/openpilot/nan-dump.npz")[0] == 0:
              comma.copy_from_machine("/var/cache/openpilot/nan-dump.npz")
      # as the user of the openpilot units: msgq makes its shared memory files for that user
      status, out = comma.execute("setpriv --reuid=comma --regid=comma --init-groups openpilot-sim-check --seconds 30 ${lib.optionalString cuda "--expect-engaged"}")
      print(out)
      comma.succeed("cat > /tmp/check.json << 'EOF'\n" + out + "\nEOF")
      comma.copy_from_machine("/tmp/check.json")
      assert not nan, "modeld produced non-finite values"
      assert status == 0, "openpilot-sim-check failed"
    '';
  };

  # The comma system (system.nix, without openpilot's units) with systemd 257, the version for the AGNOS 4.9 kernel
  # (hardware.nix), in a VM: boots with cgroup v1 forced (the mode that systemd 258 removed) on the oldest kernel of
  # nixpkgs. Tests current NixOS modules with systemd 257; not the 4.9 kernel itself.
  systemd257-test = pkgs.testers.runNixOSTest {
    name = "agnos-systemd257";
    nodes.comma = { lib, pkgs, ... }: {
      imports = [ ../agnos/system.nix ../agnos/systemd257.nix ];
      agnos = { inherit commaUserspace python; openpilot = tree; };
      boot.kernelPackages = pkgs.linuxPackages_6_1;
      # the VM boots with an initrd (the device does not): the current systemd there, 257 after switch-root
      boot.initrd.systemd.package = lib.mkForce pkgs.systemd;
      boot.kernelParams = [ "systemd.unified_cgroup_hierarchy=0" "SYSTEMD_CGROUP_ENABLE_LEGACY_FORCE=1" ];
      networking.networkmanager.enable = false;
      services.timesyncd.enable = false;
      virtualisation.memorySize = 2048;
      system.stateVersion = "26.11";
    };
    testScript = ''
      comma.wait_for_unit("multi-user.target")
      version = comma.succeed("systemctl --version | head -1")
      print(version)
      assert "systemd 257" in version, version
      # cgroup v1: /sys/fs/cgroup is a tmpfs with one hierarchy per controller
      assert comma.succeed("stat -fc %T /sys/fs/cgroup").strip() == "tmpfs"
      comma.succeed("test -d /sys/fs/cgroup/cpu,cpuacct -o -d /sys/fs/cgroup/cpu")
      print(comma.succeed("systemctl list-units --failed --no-legend --plain || true"))
      # the comma user and its paths (system.nix)
      comma.succeed("id comma")
      comma.succeed("test -L /usr/comma -a -L /usr/local/venv")
      # comma's units: loaded from commaUserspace
      comma.succeed("systemctl cat comma.service > /dev/null")
      # failed units, except comma's units without the hardware (ssh-param-watcher: no params yet) and the AF_VSOCK
      # ssh socket that systemd-ssh-generator adds in a VM (the device has no vsock)
      comma.execute("systemctl is-system-running --wait")
      failed = [l for l in comma.succeed("systemctl --failed --no-legend --plain").splitlines()
                if l.strip() and not any(k in l for k in ["comma", "ssh-param", "avahi-ssh", "sshd-vsock"])]
      assert not failed, failed
    '';
  };

  # The test derivation of runNixOSTest, with one change: sandbox-paths of the host under /var (here
  # /var/cache/ccache) make /var in the sandbox owned by the real root, and the test driver cannot make /var/run
  # for systemd-nspawn. A tmpfs on /var (own mount namespace of the sandbox) hides them.
  test = args: let t = nixosTest args; in pkgs.runCommand t.name
    {
      requiredSystemFeatures = [ "nixos-test" "uid-range" ];
      passthru = { inherit (t) driver driverInteractive; nixosTest = t; };
    } ''
      if [ -e /var ] && [ ! -w /var ]; then ${pkgs.util-linux}/bin/mount -t tmpfs none /var; fi
      mkdir -p $out
      export LOGFILE=/dev/null
      ${t.driver}/bin/nixos-test-driver -o $out
    '';

  # The test outside the Nix sandbox (run-test.sh), for the GPU of the host
  runTest = args: let t = nixosTest args; in pkgs.writeShellApplication {
    name = "${t.name}-run";
    # store paths: the script hides /run (and /run/current-system) in the namespace
    runtimeInputs = with pkgs; [ util-linux coreutils findutils bash systemd ];
    text = ''
      export DRIVER=${t.driver}
      exec bash ${./run-test.sh} "$@"
    '';
  };
in
{
  inherit route module test runTest check systemd257-test;
}
