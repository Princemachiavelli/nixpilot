# openpilot on recorded drives, as systemd units of a NixOS system (container or VM on the PC). The same set as
# `ui-replay --live`: replay sends the recorded camera frames, CAN, carState and localizer outputs; this build
# runs the decision processes (modeld, dmonitoringmodeld, dmonitoringd, radard, plannerd, controlsd, selfdrived)
# and the UI on a virtual display (Xvfb :0), optionally served as a web page (noVNC).
#
# Not the device boot: the comma units that need the hardware (hardware.nix) and manager.py are not used.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.openpilotSim;
  inherit (cfg) tree;
  op = "${tree}/openpilot";
  python = "${cfg.python}/bin/python";

  # replay does not send what this system computes (a second publisher stops the process with
  # MultiplePublishersError). The StarPilot topics of the same processes, replay ignores names it does not have.
  outputs = [
    "modelV2"
    "drivingModelData"
    "cameraOdometry"
    "driverStateV2"
    "driverMonitoringState"
    "radarState"
    "longitudinalPlan"
    "driverAssistance"
    "carControl"
    "controlsState"
    "selfdriveState"
    "onroadEvents"
    "modelIdentity"
    "laneChangeAssistWire"
    "chestnutGpuState"
    "starpilotRadarState"
    "starpilotLongitudinalPlan"
    "slcState"
    "starpilotLateralState"
    "starpilotSelfdriveState"
    "aolAxisState"
  ];
  models = [
    "selfdrive.modeld.modeld"
    "selfdrive.modeld.dmonitoringmodeld"
  ];
  procs = [
    "selfdrive.monitoring.dmonitoringd"
    "selfdrive.controls.radard"
    "selfdrive.controls.plannerd"
    "selfdrive.controls.controlsd"
    "selfdrive.selfdrived.selfdrived"
  ];
  unitName = m: "openpilot-${lib.last (lib.splitString "." m)}";
  # model_runner.py makes it when the models are compiled
  modelsReady = "/var/cache/openpilot/models-ready";

  common = {
    after = [ "openpilot-params.service" ];
    requires = [ "openpilot-params.service" ];
    wantedBy = [ "openpilot.target" ];
    partOf = [ "openpilot.target" ];
    # selfdrived's startup alert reads the branch with git (there is no .git: the default branch name)
    path = [ pkgs.git ];
    environment = cfg.env // {
      HOME = "/home/comma";
      # as openpilot's process replay: selfdrived does not expect a running car interface
      REPLAY = "1";
      XDG_CACHE_HOME = "/var/cache/openpilot";
    };
    serviceConfig = {
      User = "comma";
      WorkingDirectory = op;
      Restart = "on-failure";
      RestartSec = 2;
      CacheDirectory = "openpilot";
      CacheDirectoryMode = "0755";
    };
  };
  unit = attrs: lib.recursiveUpdate common attrs;
  waitInputs = pkgs.writeText "wait-inputs.py" ''
    import openpilot.cereal.messaging as messaging
    # alive, not valid: some of their inputs come from selfdrived
    sm = messaging.SubMaster(["modelV2", "driverStateV2", "radarState", "longitudinalPlan", "carState"])
    ok = 0
    while ok < 40:
      sm.update(100)
      ok = ok + 1 if sm.all_alive() else 0
  '';
in
{
  options.openpilotSim = {
    tree = lib.mkOption {
      type = lib.types.package;
      description = "openpilot PC build tree (with the UI)";
    };
    python = lib.mkOption {
      type = lib.types.package;
      description = "Python environment for the tree";
    };
    env = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      description = "environment of the tree (hostEnvVars)";
    };
    modelRunner = lib.mkOption {
      type = lib.types.path;
      description = "openpilot/tools/model_runner.py";
    };
    route = lib.mkOption {
      type = lib.types.package;
      description = "route files in the --data_dir layout (demo-route.nix)";
    };
    modelDevice = lib.mkOption {
      type = lib.types.str;
      default = "CPU";
      description = ''
        tinygrad device of the models. CPU: the models of the tree (too slow for 20 Hz, selfdrived reports
        commIssue). CUDA:PTX: compiled at the first start (model-runner run), needs /dev/nvidia* and the
        host driver at /run/opengl-driver.
      '';
    };
    drivingModel = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = ''
        driving model ONNX in place of the tree's (not with CPU), with the same inputs: e.g. Springbok, the
        chestnut model of openpilot 1.0 (model_runner.py, NIXPILOT_DRIVING_ONNX)
      '';
    };
    personality = lib.mkOption {
      type = lib.types.nullOr (
        lib.types.enum [
          "aggressive"
          "standard"
          "relaxed"
        ]
      );
      default = null;
      description = ''
        LongitudinalPersonality (null: openpilot's default, standard). relaxed: no AccelBoost on the e2e plan
        (0.11 and newer), the plan of the recorded 0.10.4 drive.
      '';
    };
    web = {
      enable = lib.mkEnableOption "the UI as a web page (noVNC)";
      port = lib.mkOption {
        type = lib.types.port;
        default = 6080;
      };
    };
  };

  config = {
    assertions = [
      {
        assertion = cfg.drivingModel == null || cfg.modelDevice != "CPU";
        message = "openpilotSim.drivingModel needs a modelDevice other than CPU";
      }
    ];
    systemd.targets.openpilot = {
      description = "openpilot on a recorded drive";
      wantedBy = [ "multi-user.target" ];
    };

    systemd.services =
      lib.listToAttrs (
        map (
          m:
          lib.nameValuePair (unitName m) (unit {
            path = common.path ++ [ pkgs.clangStdenv.cc.cc ];
            serviceConfig.ExecStart =
              if cfg.modelDevice == "CPU" then
                "${python} -m openpilot.${m}"
              else
                "${python} ${cfg.modelRunner} run --dev ${cfg.modelDevice} openpilot.${m}";
            # compiling the models takes minutes
            serviceConfig.TimeoutStartSec = "infinity";
            # log the first non-finite model input or output (model_runner.py)
            environment.NIXPILOT_NAN_DEBUG = "1";
            environment.NIXPILOT_MODELS_READY = modelsReady;
            # the dump copies the recurrent state to the CPU before each run: with Springbok (feature state 128 x 16384) 40 ms
            # of each frame, modelV2 at 10.7 Hz. Not with a drivingModel: the outputs are still checked
            environment.NIXPILOT_NAN_DUMP = lib.mkIf (
              cfg.drivingModel == null
            ) "/var/cache/openpilot/nan-dump.npz";
            environment.NIXPILOT_DRIVING_ONNX = lib.mkIf (cfg.drivingModel != null) "${cfg.drivingModel}";
          })
        ) models
      )
      // lib.listToAttrs (
        map (
          m:
          lib.nameValuePair (unitName m) (
            unit (
              lib.recursiveUpdate
                {
                  serviceConfig.ExecStart = "${python} -m openpilot.${m}";
                }
                (
                  lib.optionalAttrs (m == "selfdrive.selfdrived.selfdrived") {
                    # With REPLAY, selfdrived takes the engaged state of the recording (pandaStates.controlsAllowed) when it
                    # initializes; the recording has no new engage edge after that. It initializes when its inputs are valid or
                    # after 6 s: start it when the models and planners send, as a driver engages after start-up. In ExecStart,
                    # so that the boot does not wait.
                    serviceConfig.ExecStart = pkgs.writeShellScript "selfdrived" "${python} ${waitInputs} && exec ${python} -m openpilot.${m}";
                  }
                )
            )
          )
        ) procs
      )
      // {
        # first start done (terms, training), as openpilot's UI tests do
        openpilot-params = unit {
          requires = lib.mkForce [ ];
          after = lib.mkForce [ ];
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
            Restart = lib.mkForce "no";
          };
          script = ''
            rm -f ${modelsReady}
            # the IPC directory of the prefix (openpilot's OpenpilotPrefix makes it)
            mkdir -p /dev/shm/msgq_$OPENPILOT_PREFIX
            ${python} - <<'EOF'
            from openpilot.common.params import Params
            from openpilot.common.version import terms_version, training_version
            p = Params()
            p.put("HasAcceptedTerms", terms_version, block=True)
            p.put("CompletedTrainingVersion", training_version, block=True)
            ${lib.optionalString (cfg.personality != null) ''
              from openpilot.cereal import log
              p.put("LongitudinalPersonality", int(log.LongitudinalPersonality.schema.enumerants["${cfg.personality}"]), block=True)
            ''}
            EOF
          '';
        };
        openpilot-replay = unit {
          # the frames are for the model processes
          after = [ "openpilot-params.service" ] ++ map (m: "${unitName m}.service") models;
          # the route starts when the models are compiled (CUDA: minutes), not during the compile: else the window
          # of the check can pass the end of the demo route (no frames, commIssue)
          serviceConfig.ExecStartPre = lib.mkIf (
            cfg.modelDevice != "CPU"
          ) "${pkgs.bash}/bin/bash -c 'until [ -e ${modelsReady} ]; do sleep 1; done'";
          serviceConfig.TimeoutStartSec = "infinity";
          # replay decompresses the rlog with python3 -m openpilot.tools.lib.file_downloader
          path = common.path ++ [ cfg.python ];
          # the replay console (ncurses)
          environment.TERM = "xterm";
          environment.TERMINFO_DIRS = "${pkgs.ncurses}/share/terminfo";
          # replay streams only with a terminal (its console UI): a pseudo-terminal from script
          serviceConfig.ExecStart = "${pkgs.util-linux}/bin/script -qfec ${
            lib.escapeShellArg (
              lib.escapeShellArgs [
                "${op}/tools/replay/replay"
                "--data_dir"
                cfg.route
                "--wide-road"
                "--cabin"
                "--block"
                (lib.concatStringsSep "," outputs)
                cfg.route.route
              ]
            )
          } /dev/null";
        };

        xvfb = {
          wantedBy = [ "openpilot.target" ];
          serviceConfig.ExecStart = "${pkgs.xvfb}/bin/Xvfb :0 -screen 0 1080x240x24 -nolisten tcp";
        };
        openpilot-ui = unit {
          after = [ "xvfb.service" ];
          requires = [ "xvfb.service" ];
          environment.DISPLAY = ":0";
          serviceConfig.WorkingDirectory = lib.mkForce "${op}/selfdrive/ui";
          serviceConfig.ExecStart = "${python} ui.py";
        };
        openpilot-watch3 = unit {
          after = [
            "xvfb.service"
            "openpilot-ui.service"
          ];
          requires = [ "xvfb.service" ];
          environment.DISPLAY = ":0";
          serviceConfig.WorkingDirectory = lib.mkForce "${op}/selfdrive/ui";
          # no window manager: the cameras right of the UI
          serviceConfig.ExecStart = "${python} watch3.py";
          serviceConfig.ExecStartPost = "${pkgs.xdotool}/bin/xdotool search --sync --name ^watch3$ windowmove 560 0";
        };
      }
      // lib.optionalAttrs cfg.web.enable {
        x11vnc = {
          after = [ "xvfb.service" ];
          requires = [ "xvfb.service" ];
          wantedBy = [ "openpilot.target" ];
          serviceConfig.ExecStart = "${pkgs.x11vnc}/bin/x11vnc -display :0 -localhost -forever -shared -nopw -quiet -rfbport 5900";
        };
        novnc = {
          after = [ "x11vnc.service" ];
          wantedBy = [ "openpilot.target" ];
          serviceConfig.ExecStart = "${pkgs.novnc}/bin/novnc --vnc localhost:5900 --listen 0.0.0.0:${toString cfg.web.port}";
        };
      };

    environment.systemPackages = [
      cfg.python
      pkgs.xwd
      pkgs.imagemagick
    ];
    # GLX for the UI (raylib): Mesa. With CUDA the container gets /run/opengl-driver of the host (NVIDIA and Mesa).
    hardware.graphics.enable = cfg.modelDevice == "CPU";
  };
}
