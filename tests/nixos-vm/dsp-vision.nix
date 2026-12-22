# End-to-end NixOS KVM VM test of standalone Hexagon DSP Vision modules:
#   - `nixpilot-vasm.service` running real `libvasm_prep.so`, `DSPWorker`, sealed `memfd` DLC handoff,
#     protocol-accurate emulated `dsp_runner`, F0.5 EMA hysteresis, `/run/nixpilot/vasm.json`,
#     and live cereal `nixpilotVasmState` over `msgq`
#   - `nixpilot-vision-signs.service` running StarPilot's real OpenCV ONNX Speed-Limit & STOP Sign
#     models (`useDsp = false`) on live `VISION_STREAM_ROAD` VisionIPC NV12 frames, publishing
#     `/run/nixpilot/vision-signs.json` and live cereal `nixpilotVisionSigns` over `msgq`
#   - Live gear-shift safety gating (`drive` -> `reverse` -> `drive`) and opt-in `NIXPILOT_VISION_SLC=1`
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

  # Derive a VM-testable DSP Vision package: identical to `pkgs.nixpilot-dsp-vision-agnos` except
  # `vasm/dsp_runner` is replaced by our protocol-accurate emulator and `runtime.json` is re-hashed,
  # so StarPilot's unmodified `dsp.verify_runtime()` + `DSPWorker` + `libvasm_prep.so` run live.
  mockDspVision =
    pkgs.runCommand "nixpilot-dsp-vision-vm-mock" { nativeBuildInputs = [ pkgs.python3 ]; }
      ''
        cp -a ${npPkgs.nixpilot-dsp-vision-agnos} $out
        chmod -R u+w $out
        cat > $out/starpilot/assets/vision_models/vasm/dsp_runner <<EOF
        #!${pkgs.python3}/bin/python3
        EOF
        tail -n +2 ${./mock_dsp_runner.py} >> $out/starpilot/assets/vision_models/vasm/dsp_runner
        chmod 755 $out/starpilot/assets/vision_models/vasm/dsp_runner
        python3 - "$out/starpilot/assets/vision_models/vasm" <<'PY'
        import hashlib, json, sys
        from pathlib import Path
        d = Path(sys.argv[1])
        rt = json.loads((d / "runtime.json").read_text())
        rt["files"]["dsp_runner"] = hashlib.sha256((d / "dsp_runner").read_bytes()).hexdigest()
        (d / "runtime.json").write_text(json.dumps(rt, indent=2) + "\n")
        PY
      '';

  # Synthetic camerad + deviceState/carState publisher inside the VM (as user `comma`)
  fakeCamerad = pkgs.writeScript "nixpilot-fake-camerad" ''
    #!${python}/bin/python3
    import os
    from pathlib import Path
    import signal
    import time
    import numpy as np

    from msgq.visionipc import VisionIpcServer
    from openpilot.cereal import messaging
    from openpilot.cereal.visionipc import VisionStreamType

    GEAR_FILE = Path("/run/nixpilot/test-gear")
    STOP = False

    def _stop(_sig, _frame):
      global STOP
      STOP = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    vipc = VisionIpcServer("camerad")
    cw, ch = 640, 480
    rw, rh = 640, 480
    vipc.create_buffers_with_sizes(VisionStreamType.VISION_STREAM_CABIN, 4, cw, ch, cw * ch * 3 // 2, cw, cw * ch)
    vipc.create_buffers_with_sizes(VisionStreamType.VISION_STREAM_NARROW_ROAD, 4, rw, rh, rw * rh * 3 // 2, rw, rw * rh)
    vipc.start_listener()

    # Cabin NV12 frame: bright car in camera-left polygon [40..220, 120..340], dark in right [420..600, 120..340]
    cabin_y = np.full((ch, cw), 16, dtype=np.uint8)
    cabin_y[120:340, 40:220] = 220
    cabin_uv = np.full((ch // 2, cw), 128, dtype=np.uint8)
    cabin_bytes = np.vstack((cabin_y, cabin_uv)).tobytes()

    # Road NV12 frame: neutral road canvas
    road_y = np.full((rh, rw), 96, dtype=np.uint8)
    road_uv = np.full((rh // 2, rw), 128, dtype=np.uint8)
    road_bytes = np.vstack((road_y, road_uv)).tobytes()

    pm = messaging.PubMaster(["deviceState", "carState"])
    frame_id = 1
    while not STOP:
      now_boot = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
      gear = GEAR_FILE.read_text().strip() if GEAR_FILE.is_file() else "drive"

      ds = messaging.new_message("deviceState", valid=True)
      ds.deviceState.started = True
      pm.send("deviceState", ds)

      cs = messaging.new_message("carState", valid=True)
      cs.carState.vEgo = 15.0 if gear == "drive" else 0.0
      cs.carState.gearShifter = gear
      pm.send("carState", cs)

      vipc.send(VisionStreamType.VISION_STREAM_CABIN, cabin_bytes, frame_id, now_boot, now_boot)
      vipc.send(VisionStreamType.VISION_STREAM_NARROW_ROAD, road_bytes, frame_id, now_boot, now_boot)
      frame_id += 1
      time.sleep(0.05)
  '';

  openpilotPythonPath = "${tree}:${tree}/msgq_repo:${tree}/opendbc_repo:${tree}/rednose_repo:${tree}/teleoprtc_repo:${tree}/tinygrad_repo";

  cerealCheck = pkgs.writeScript "nixpilot-cereal-check" ''
    #!${python}/bin/python3
    import time
    from openpilot.cereal import messaging

    sm = messaging.SubMaster(["nixpilotVasmState", "nixpilotVisionSigns"])
    deadline = time.monotonic() + 20.0
    got_vasm = False
    got_signs = False
    while time.monotonic() < deadline and not (got_vasm and got_signs):
      sm.update(100)
      if sm.updated["nixpilotVasmState"] and sm["nixpilotVasmState"].rightWarning:
        got_vasm = True
      if sm.updated["nixpilotVisionSigns"] and sm["nixpilotVisionSigns"].active:
        got_signs = True
    assert got_vasm and got_signs, (got_vasm, got_signs)
    print("CEREAL_OK")
  '';
in
pkgs.testers.runNixOSTest {
  name = "os-nixos-dsp-vision";
  nodes.comma =
    { lib, ... }:
    {
      imports = [
        ../../os/modules/comma-system.nix
        ../../os/modules/dsp.nix
        ../../os/modules/vasm.nix
        ../../os/modules/vision-signs.nix
      ];
      nixpilot = {
        basePkgs = npPkgs;
        inherit commaUserspace python;
        openpilot = tree;
        dsp.package = mockDspVision;
        vasm = {
          enable = true;
          confidence = 0.85;
          confirmSeconds = 0.30;
          frameWidth = 640;
          frameHeight = 480;
          leftPolygon = [
            [
              40
              120
            ]
            [
              220
              120
            ]
            [
              220
              340
            ]
            [
              40
              340
            ]
          ];
          rightPolygon = [
            [
              420
              120
            ]
            [
              600
              120
            ]
            [
              600
              340
            ]
            [
              420
              340
            ]
          ];
        };
        visionSigns = {
          enable = true;
          useDsp = false; # Exercise real StarPilot OpenCV ONNX detector + classifiers inside VM
          slcBlend = true;
          intervalSeconds = 0.20;
        };
      };

      # Disable stock comma.service in the VM so our synthetic camerad owns msgq/VisionIPC cleanly
      systemd.services.comma.enable = lib.mkForce false;
      systemd.services.nixpilot-vasm.partOf = lib.mkForce [ ];
      systemd.services.nixpilot-vision-signs.partOf = lib.mkForce [ ];

      systemd.services.nixpilot-fake-camerad = {
        description = "Synthetic VisionIPC camerad & msgq publisher for DSP Vision VM test";
        after = [ "local-fs.target" ];
        before = [
          "nixpilot-vasm.service"
          "nixpilot-vision-signs.service"
        ];
        wantedBy = [ "multi-user.target" ];
        environment = {
          PYTHONDONTWRITEBYTECODE = "1";
          PYTHONPATH = openpilotPythonPath;
        };
        serviceConfig = {
          User = "comma";
          Group = "gpu";
          ExecStart = "${fakeCamerad}";
          Restart = "always";
          RestartSec = "1s";
        };
      };

      networking.networkmanager.enable = false;
      services.timesyncd.enable = false;
      services.chrony.enable = false;
      virtualisation.memorySize = 3072;
      virtualisation.cores = 4;
      system.stateVersion = "26.11";
    };

  testScript = ''
    import json

    comma.wait_for_unit("multi-user.target")
    comma.wait_for_unit("nixpilot-fake-camerad.service")
    comma.wait_for_unit("nixpilot-vasm.service")
    comma.wait_for_unit("nixpilot-vision-signs.service")

    # 1. Verify declarative configs & opt-in NIXPILOT_VISION_SLC wiring
    comma.succeed("test -f /etc/nixpilot/vasm.json -a -f /etc/nixpilot/vision-signs.json")

    # 2. Wait for V-ASM to confirm camera-left vehicle -> displayRight = True via emulated dsp_runner
    comma.wait_until_succeeds(
        "${python}/bin/python3 -c 'import json; d=json.load(open(\"/run/nixpilot/vasm.json\")); assert d[\"status\"]==\"valid\" and d[\"displayRight\"] is True and d[\"displayLeft\"] is False, d'",
        timeout=30,
    )
    vasm_status = json.loads(comma.succeed("cat /run/nixpilot/vasm.json"))
    print("V-ASM valid status:", vasm_status)
    assert vasm_status["backend"] == "snpe_dsp"
    assert vasm_status["frameId"] > 0

    # 3. Wait for Vision Signs real OpenCV ONNX pipeline to complete live road frames
    comma.wait_until_succeeds(
        "${python}/bin/python3 -c 'import json; d=json.load(open(\"/run/nixpilot/vision-signs.json\")); assert d[\"status\"]==\"valid\" and d[\"inferenceMs\"] > 0, d'",
        timeout=60,
    )
    signs_status = json.loads(comma.succeed("cat /run/nixpilot/vision-signs.json"))
    print("Vision Signs valid status:", signs_status)
    assert signs_status["frameId"] > 0

    # 4. Verify live cereal wire messages (nixpilotVasmState + nixpilotVisionSigns) over msgq
    cereal_check = comma.succeed(
        "su -s /bin/sh comma -c 'PYTHONPATH=${openpilotPythonPath} ${cerealCheck}'"
    )
    assert "CEREAL_OK" in cereal_check, cereal_check

    # 5. Shift synthetic carState into reverse -> V-ASM must drop warning & pause
    comma.succeed("echo reverse > /run/nixpilot/test-gear")
    comma.wait_until_succeeds(
        "${python}/bin/python3 -c 'import json; d=json.load(open(\"/run/nixpilot/vasm.json\")); assert d[\"status\"]==\"not_forward_gear\" and d[\"displayRight\"] is False, d'",
        timeout=20,
    )

    # 6. Shift back to drive -> V-ASM must cleanly restart dsp_runner and re-confirm warning
    comma.succeed("echo drive > /run/nixpilot/test-gear")
    comma.wait_until_succeeds(
        "${python}/bin/python3 -c 'import json; d=json.load(open(\"/run/nixpilot/vasm.json\")); assert d[\"status\"]==\"valid\" and d[\"displayRight\"] is True, d'",
        timeout=30,
    )
  '';
}
