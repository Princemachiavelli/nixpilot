# Type 2: x86_64 NixOS VM test (runNixOSTest) of the shared comma system (comma-system.nix) with
# systemd 257 and AGNOS CPU/I/O placement (isolation.nix) on the oldest nixpkgs kernel (Linux 6.1).
# Verifies current NixOS modules against systemd 257 without running the 4.9 kernel itself.
{
  pkgs,
  npPkgs,
  os,
  stack,
}:
let
  python = stack.runPython;
  tree = stack.openpilot-host-full;
  commaUserspace = pkgs.callPackage ../../os/agnos/comma-userspace.nix {
    inherit (os) reference;
    inherit python;
  };
in
pkgs.testers.runNixOSTest {
  name = "os-nixos-systemd257";
  nodes.comma =
    { lib, pkgs, ... }:
    {
      imports = [
        ../../os/modules/comma-system.nix
        ../../os/modules/systemd-legacy.nix
        ../../os/modules/isolation.nix
      ];
      nixpilot = {
        basePkgs = npPkgs;
        inherit commaUserspace python;
        openpilot = tree;
        systemd = "257";
      };
      boot.kernelPackages = pkgs.linuxPackages_6_1;
      # the VM boots with an initrd (the device does not): the current systemd there, 257 after switch-root
      boot.initrd.systemd.package = lib.mkForce pkgs.systemd;
      networking.networkmanager.enable = false;
      services.timesyncd.enable = false;
      services.chrony.enable = false;
      virtualisation.memorySize = 2048;
      # the background CPUs are 0,1
      virtualisation.cores = 4;
      system.stateVersion = "26.11";
    };
  testScript = ''
    comma.wait_for_unit("multi-user.target")
    version = comma.succeed("systemctl --version | head -1")
    print(version)
    assert "systemd 257" in version, version
    # the AGNOS layout: unified mode (not hybrid)
    assert comma.succeed("stat -fc %T /sys/fs/cgroup").strip() == "cgroup2fs"
    comma.fail("test -e /sys/fs/cgroup/unified")
    # the background group of AGNOS as systemd settings: PID 1 and the services on CPUs 0,1, nice 10, idle I/O
    assert comma.succeed("grep Cpus_allowed_list /proc/1/status").split()[1] == "0-1"
    out = comma.succeed("systemd-run -q --wait -P -E PATH sh -c 'grep Cpus_allowed_list /proc/self/status; nice; ionice; prlimit --rtprio --noheadings -o SOFT'").split()
    assert out[1:] == ["0-1", "10", "idle", "0"], out
    # the app units: all CPUs, best-effort I/O 4
    out = comma.succeed("systemctl show -p CPUAffinity -p Nice -p IOSchedulingClass -p IOSchedulingPriority comma.service | sort").split()
    assert out == ["CPUAffinity=0-7", "IOSchedulingClass=2", "IOSchedulingPriority=4", "Nice=0"], out
    print(comma.succeed("systemctl list-units --failed --no-legend --plain || true"))
    # the comma user and NixOS system profile Python (no legacy /usr/comma or /usr/local/venv symlinks)
    comma.succeed("id comma")
    comma.succeed("test -x /run/current-system/sw/bin/python3")
    comma.fail("test -e /usr/comma -o -e /usr/local/venv")
    # comma's units: loaded from commaUserspace
    comma.succeed("systemctl cat comma.service > /dev/null")
    # native avahi static service file replaces avahi-ssh-publish.service
    comma.succeed("test -f /etc/avahi/services/comma-ssh.service")
    # failed units, except comma's units without the hardware (ssh-param-watcher: no params yet) and the AF_VSOCK
    # ssh socket that systemd-ssh-generator adds in a VM (the device has no vsock)
    comma.execute("systemctl is-system-running --wait")
    failed = [l for l in comma.succeed("systemctl --failed --no-legend --plain").splitlines()
              if l.strip() and not any(k in l for k in ["comma", "ssh-param", "sshd-vsock"])]
    assert not failed, failed
  '';
}
