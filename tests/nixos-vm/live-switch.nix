# NixOS VM test of the live switch (os/modules/live-switch.nix), with a fake openpilot on real msgq topics:
#   - drive with cruise on: the switch waits, and nothing changes
#   - cruise off: ready -> updating (openpilot stopped) -> ready, and only after the model sends messages
#   - Park: no wait. No messages: no switch.
#   - a switch that fails after the stop starts openpilot again
#   - the socket of the UI, and last-working in the system profile
{
  pkgs,
  npPkgs,
  os,
  stack,
}:
let
  python = stack.runPython;
  tree = stack.openpilot-host { };
  commaUserspace = pkgs.callPackage ../../os/agnos/comma-userspace.nix {
    inherit (os) reference;
    inherit python;
  };
  # comma.service of this test. /run/fake/{gear,main,mute} is the driver.
  fakeOpenpilot = pkgs.writeText "fake-openpilot.py" ''
    import time
    from pathlib import Path
    from openpilot.cereal import messaging

    def read(name, default):
      p = Path("/run/fake") / name
      return p.read_text().strip() if p.is_file() else default

    pm = messaging.PubMaster(["deviceState", "carState", "selfdriveState", "carControl", "pandaStates", "modelV2"])
    start = time.monotonic()
    while True:
      main = read("main", "0") == "1"
      msgs = {n: messaging.new_message(n, valid=True) for n in ("deviceState", "carState", "selfdriveState", "carControl")}
      msgs["pandaStates"] = messaging.new_message("pandaStates", 1, valid=True)
      msgs["deviceState"].deviceState.started = True
      msgs["carState"].carState.gearShifter = read("gear", "drive")
      msgs["carState"].carState.cruiseState.available = main
      msgs["pandaStates"].pandaStates[0].controlsAllowed = main
      # The model loads for some time
      if time.monotonic() - start > 4:
        msgs["modelV2"] = messaging.new_message("modelV2", valid=True)
      if read("mute", "0") == "0":
        for name, msg in msgs.items():
          pm.send(name, msg)
      time.sleep(0.05)
  '';
in
pkgs.testers.runNixOSTest {
  name = "os-nixos-live-switch";
  nodes.comma =
    { config, lib, ... }:
    {
      imports = [
        ../../os/modules/comma-system.nix
        ../../os/modules/live-switch.nix
      ];
      nixpilot = {
        basePkgs = npPkgs;
        inherit commaUserspace python;
        openpilot = tree;
      };
      environment.etc."ui-switch".source = pkgs.writeScript "ui-switch" ''
        #!${pkgs.python3}/bin/python3
        # As request_profile_switch() in pkgs/nixpilot-ui/src/network.rs
        import json, socket, sys
        s = socket.socket(socket.AF_UNIX)
        s.connect("/run/nixpilot-profiled/sock")
        s.sendall(json.dumps({"profile": sys.argv[1]}).encode() + b"\n")
        print(s.recv(4096).decode())
      '';
      system.switch.enable = true;
      boot.loader.grub.enable = false;
      # Its switch fails after openpilot stopped
      specialisation.broken.configuration.system.preSwitchChecks.broken = ''
        [ "''${2-}" != test ]
      '';
      specialisation.sport.configuration.systemd.services.comma.environment.PROFILE = lib.mkForce "sport";

      systemd.services.comma = {
        environment = {
          PROFILE = "base";
          PYTHONPATH = config.nixpilot.openpilotPythonPath;
          PYTHONDONTWRITEBYTECODE = "1";
        };
        serviceConfig = {
          Type = lib.mkOverride 40 "simple";
          RemainAfterExit = lib.mkForce false;
          ExecStartPre = lib.mkForce [ "" ];
          ExecStart = lib.mkOverride 40 [
            ""
            "${python}/bin/python3 ${fakeOpenpilot}"
          ];
          ExecStop = lib.mkForce [ "" ];
          KillMode = lib.mkForce "mixed";
        };
      };
      systemd.services.nixpilot-disengaged.environment.NIXPILOT_DISENGAGE_TIMEOUT = "20";
      systemd.tmpfiles.rules = [ "d /run/fake 0755 root root -" ];

      networking.networkmanager.enable = false;
      services.timesyncd.enable = false;
      services.chrony.enable = false;
      virtualisation.memorySize = 3072;
      virtualisation.cores = 4;
      system.stateVersion = "26.11";
    };

  testScript = ''
    BANNER = "/dev/shm/nixpilot-live-switch-armed"

    def show(unit, prop="ActiveState"):
        return comma.succeed(f"systemctl show -P {prop} {unit}").strip()

    def profile():
        return "sport" if "PROFILE=sport" in show("comma.service", "Environment") else "base"

    def set_car(**state):
        for k, v in state.items():
            comma.succeed(f"echo {v} > /run/fake/{k}")

    def stamp(unit, prop):
        return int(show(unit, prop + "TimestampMonotonic"))

    comma.wait_for_unit("multi-user.target")
    comma.wait_for_unit("nixpilot-ready.target")
    base = comma.succeed("readlink -f /run/current-system").strip()
    comma.succeed(f"nix-env -p /nix/var/nix/profiles/system --set {base}")
    comma.succeed("mkdir -p /data/params/d && echo -n 0 > /data/params/d/IsOffroad")
    # A normal boot does not wait for the model
    assert show("nixpilot-ready.service", "ConditionResult") == "no"

    with subtest("cruise on: the switch waits"):
        set_car(gear="drive", main=1)
        pid = show("comma.service", "MainPID")
        comma.succeed(f"systemd-run --unit=caller nixpilot-switch {base} sport")
        comma.wait_until_succeeds(f"grep -q 'state=armed' {BANNER} && grep -q 'Turn Main CC OFF' {BANNER}", timeout=30)
        comma.sleep(3)
        assert show("comma.service", "MainPID") == pid
        assert show("nixpilot-ready.target") == "active"
        assert show("nixpilot-updating.target") == "inactive"

    with subtest("cruise off: updating, then ready after the model"):
        set_car(main=0)
        comma.wait_until_succeeds("systemctl show -P ActiveState nixpilot-updating.target | grep -x active", timeout=20)
        comma.wait_until_succeeds(f"grep -q 'Loading driving model' {BANNER}", timeout=60)
        assert show("nixpilot-ready.target") != "active"
        assert show("nixpilot-updating.target") == "inactive"
        comma.wait_for_unit("nixpilot-ready.target", timeout=60)
        comma.succeed(f"grep -q 'state=done' {BANNER}")
        assert profile() == "sport"
        assert show("comma.service", "MainPID") != pid
        # stopped before "updating", and ready 4 s after the start (the model of the fake)
        assert stamp("nixpilot-ready.target", "ActiveEnter") - stamp("comma.service", "ActiveEnter") > 4_000_000
        assert stamp("nixpilot-updating.target", "ActiveEnter") < stamp("comma.service", "ActiveEnter")
        comma.wait_until_succeeds("systemctl show -P ActiveState caller.service | grep -x inactive", timeout=30)

    with subtest("Park: no wait, through the socket of the UI"):
        set_car(gear="park", main=1)
        comma.wait_until_fails("systemctl is-active nixpilot-switch.service", timeout=30)
        out = comma.succeed("su comma -s /bin/sh -c '/etc/ui-switch base'")
        assert '"ok": true' in out, out
        assert profile() == "base"
        assert show("nixpilot-ready.target") == "active"

    with subtest("no messages: no switch"):
        set_car(gear="park", main=0, mute=1)
        comma.sleep(3)
        pid = show("comma.service", "MainPID")
        comma.fail(f"nixpilot-switch {base} sport")
        assert show("comma.service", "MainPID") == pid
        assert show("nixpilot-ready.target") == "active"
        # In Park, the user can skip the wait
        comma.succeed(f"NIXOS_NO_CHECK=1 nixpilot-switch {base} sport")
        assert profile() == "sport"
        set_car(mute=0)

    with subtest("a failed switch starts openpilot again"):
        pid = show("comma.service", "MainPID")
        comma.fail(f"nixpilot-switch {base} broken")
        assert show("comma.service", "MainPID") != pid
        comma.wait_for_unit("nixpilot-ready.target", timeout=60)
        comma.wait_for_unit("comma.service")
        assert profile() == "sport"

    with subtest("an unknown profile changes nothing"):
        comma.fail(f"nixpilot-switch {base} nothing")
        comma.fail("nixpilot-profile nothing")

    with subtest("last-working is in the system profile"):
        comma.succeed(f"ln -sfn {base}/specialisation/sport /nix/var/nix/gcroots/nixpilot-last-working")
        comma.succeed("NIXOS_NO_CHECK=1 nixpilot-profile base")
        assert profile() == "base"
        comma.succeed("nixpilot-profile last-working --no-params")
        assert profile() == "sport"
        assert comma.succeed("readlink -f /nix/var/nix/profiles/system").strip() == base

    with subtest("GC is only offroad"):
        comma.succeed("systemctl start nixpilot-gc.service")
        assert "deleting" not in comma.succeed("journalctl -b -u nixpilot-gc.service -o cat")
        comma.succeed("echo -n 1 > /data/params/d/IsOffroad; systemctl start nixpilot-gc.service")
        assert "deleting" in comma.succeed("journalctl -b -u nixpilot-gc.service -o cat")
  '';
}
