# Type 3: systemd-nspawn container simulation of the comma system (os/modules/comma-system.nix)
# with live openpilot daemons (openpilot.nix) on a recorded drive on the PC.
#
#   module   the NixOS module of the test machine, for a container or a VM
#   test     NixOS test with a systemd-nspawn container: the units start, every decision process sends,
#            the UI renders (screenshot), check.py compares with the recorded drive (JSON in $out).
#            modelDevice "CPU" runs in the Nix sandbox. "CUDA:PTX" binds the NVIDIA devices and the host
#            driver into the container: run the driver outside the sandbox (README).
#
# What this does not test: the device boot (AGNOS 4.9 kernel, systemd version, boot.img), the Qualcomm blobs,
# the aarch64 build, the hardware units. The container uses the kernel of the PC.
{
  pkgs,
  npPkgs,
  lib,
  os,
  stack,
}:
let
  route = pkgs.callPackage ./demo-route.nix { };
  tree = stack.openpilot-host-full;
  python = stack.runPythonWith tree;
  env = stack.hostEnvVars tree // {
    # own params and IPC namespace, for the units and the check; StarPilot's replay writes CarParams (modeld,
    # radard and plannerd wait for it) only in a replay- prefix
    OPENPILOT_PREFIX = "replay-sim";
  };
  commaUserspace = pkgs.callPackage ../../os/agnos/comma-userspace.nix {
    inherit (os) reference;
    python = stack.runPython;
  };

  check = pkgs.writeShellScriptBin "openpilot-sim-check" ''
    ${lib.concatStrings (lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}\n") env)}
    export HOME=/home/comma
    exec ${python}/bin/python ${./check.py} ${route} "$@"
  '';

  module =
    {
      modelDevice ? "CPU",
      web ? false,
      personality ? null,
      drivingModel ? null,
    }:
    { lib, ... }:
    {
      imports = [
        ../../os/modules/comma-system.nix
        ./openpilot.nix
      ];
      nixpilot = {
        basePkgs = npPkgs;
        inherit commaUserspace;
        python = stack.runPython;
        openpilot = tree;
      };
      openpilotSim = {
        inherit
          tree
          python
          env
          route
          modelDevice
          personality
          drivingModel
          ;
        modelRunner = ../../openpilot/tools/model_runner.py;
        web.enable = web;
      };
      environment.systemPackages = [ check ];
      # no hardware, no network management in the machine
      networking.networkmanager.enable = false;
      services.timesyncd.enable = false;
      services.chrony.enable = false;
      # the container uses the resolv.conf of the host
      services.resolved.enable = lib.mkForce false;
      system.stateVersion = "26.11";
    };

  # drivingModel: { name, onnx } (openpilot.nix), the name for the test name
  nixosTest =
    {
      modelDevice ? "CPU",
      personality ? null,
      drivingModel ? null,
    }:
    let
      cuda = modelDevice != "CPU";
    in
    pkgs.testers.runNixOSTest {
      name = "openpilot-sim-${stack.name or "openpilot"}${lib.optionalString cuda "-cuda"}${
        lib.optionalString (personality != null) "-${personality}"
      }${lib.optionalString (drivingModel != null) "-${drivingModel.name}"}";
      containers.comma = {
        imports = [
          (module {
            inherit modelDevice personality;
            drivingModel = drivingModel.onnx or null;
          })
        ];
        # CUDA without PCI passthrough: the container uses the driver of the host kernel. libcuda must be the
        # one of the host (the same version as the kernel module), so /run/opengl-driver comes from the host.
        virtualisation.systemd-nspawn.options = lib.optionals cuda [
          "--bind=/dev/nvidia0"
          "--bind=/dev/nvidiactl"
          "--bind=/dev/nvidia-uvm"
          "--bind=/dev/nvidia-uvm-tools"
          "--bind-ro=/run/opengl-driver"
        ];
      };
      testScript = ''
        comma.start()
        comma.wait_for_unit("openpilot.target")
        for u in ["openpilot-modeld", "openpilot-dmonitoringmodeld", "openpilot-selfdrived", "openpilot-controlsd",
                  "openpilot-plannerd", "openpilot-radard", "openpilot-dmonitoringd", "openpilot-replay", "openpilot-ui"]:
            # openpilot-replay waits for the model compile (CUDA: minutes, openpilot.nix)
            comma.wait_for_unit(u + ".service", timeout=1800)
        # the models load (CUDA: compile) before modelV2 starts
        comma.wait_until_succeeds("journalctl -u openpilot-modeld | grep -q 'modeld starting'", timeout=1800)
        comma.wait_until_succeeds("journalctl -u openpilot-dmonitoringmodeld | grep -q 'dmonitoringmodeld starting'", timeout=1800)
        # poll live telemetry (modelV2, carControl, selfdriveState) instead of blind sleep
        comma.wait_until_succeeds(
            "setpriv --reuid=comma --regid=comma --init-groups openpilot-sim-check --wait-ready 10",
            timeout=120,
        )
        comma.succeed("DISPLAY=:0 xwd -root -silent | magick xwd:- /tmp/ui.png")
        comma.copy_from_machine("/tmp/ui.png")
        # model_runner.py logs (and saves) the first non-finite model output
        nan = comma.execute("journalctl -u openpilot-modeld -o cat | grep nan-debug: | head -n 3")[1]
        if nan:
            print(nan)
            if comma.execute("test -e /var/cache/openpilot/nan-dump.npz")[0] == 0:
                comma.copy_from_machine("/var/cache/openpilot/nan-dump.npz")
        # as the user of the openpilot units: msgq makes its shared memory files for that user
        comma.execute("rm -f /tmp/check.json")
        status, out = comma.execute("setpriv --reuid=comma --regid=comma --init-groups openpilot-sim-check --seconds 30 --output /tmp/check.json ${lib.optionalString cuda "--expect-engaged"}")
        print(out)
        if comma.execute("test -f /tmp/check.json")[0] == 0:
            comma.copy_from_machine("/tmp/check.json")
        assert not nan, "modeld produced non-finite values"
        assert status == 0, "openpilot-sim-check failed"
      '';
    };

  # The test derivation of runNixOSTest, with one change: sandbox-paths of the host under /var (here
  # /var/cache/ccache) make /var in the sandbox owned by the real root, and the test driver cannot make /var/run
  # for systemd-nspawn. A tmpfs on /var (own mount namespace of the sandbox) hides them.
  test =
    args:
    let
      t = nixosTest args;
    in
    pkgs.runCommand t.name
      {
        requiredSystemFeatures = [
          "nixos-test"
          "uid-range"
        ];
        passthru = {
          inherit (t) driver driverInteractive;
          nixosTest = t;
        };
      }
      ''
        if [ -e /var ] && [ ! -w /var ]; then ${pkgs.util-linux}/bin/mount -t tmpfs none /var; fi
        mkdir -p $out
        export LOGFILE=/dev/null
        ${t.driver}/bin/nixos-test-driver -o $out
      '';

  # The test outside the Nix sandbox (run-test.sh), for the GPU of the host
  runTest =
    args:
    let
      t = nixosTest args;
    in
    pkgs.writeShellApplication {
      name = "${t.name}-run";
      # store paths: the script hides /run (and /run/current-system) in the namespace
      runtimeInputs = with pkgs; [
        util-linux
        coreutils
        findutils
        bash
        systemd
      ];
      text = ''
        export DRIVER=${t.driver}
        exec bash ${./run-test.sh} "$@"
      '';
    };
in
{
  inherit
    route
    module
    test
    runTest
    check
    ;
}
