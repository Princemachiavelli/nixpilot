# The Nix build as an installable openpilot branch for stock AGNOS (GOAL.md, (1) option b).
#
#   branch    the files of the branch: the prebuilt tree (`prebuilt`: no scons on the device), launch_openpilot.sh
#             from launch_openpilot.sh here, and .nixpilot/ with setup.sh, a static nix, the runtime store path
#             and the binary cache URL. deploy-<patchset> --nix commits it.
#   runtime   the closure that the device copies to /data/nix: the Python, the tree (its programs and libraries
#             reference it) and `env` (the library paths for tinygrad)
#
# The tree in the branch is a copy, at /data/openpilot as on AGNOS: openpilot takes BASEDIR from the real path of
# its files, and the updater needs the git checkout there.
{
  lib,
  runCommand,
  symlinkJoin,
  writeText,
  tree,
  python,
  nix,
  tailscale ? null,
  cache,
  env ? { },
  publicKey ? null,
  nixpilotRev ? "unknown",
  name,
}:
let
  runtime = symlinkJoin {
    name = "nixpilot-runtime-${name}";
    paths = [ python ] ++ lib.optional (tailscale != null) tailscale;
    postBuild = ''
      ln -s ${tree} $out/tree
      cp ${
        writeText "env" (
          lib.concatStrings (lib.mapAttrsToList (k: v: "${k}=${lib.escapeShellArg v}\n") env)
        )
      } $out/env
    '';
  };
in
runCommand "openpilot-nix-branch-${name}" { passthru = { inherit runtime cache; }; } ''
  cp -r ${tree} $out
  chmod -R u+w $out
  touch $out/prebuilt
  install -m 755 ${./launch_openpilot.sh} $out/launch_openpilot.sh
  # StarPilot's launch_env.sh puts the Python venv of its OS image first in PATH: then manager.py (#!/usr/bin/env
  # python3) runs with the OS Python, not the Nix one of launch_openpilot.sh. No branch may do that.
  sed -i 's|^\(\s*\)export PATH="/usr/local/venv/bin:$PATH"|\1: # nixpilot: the Nix Python is first in PATH (launch_openpilot.sh)|' $out/launch_env.sh
  if grep -n 'PATH=.*/usr/local/venv' $out/launch_env.sh $out/launch_chffrplus.sh; then
    echo "launch scripts put the OS venv in PATH" >&2; exit 1
  fi
  mkdir $out/.nixpilot
  install -m 755 ${./setup.sh} $out/.nixpilot/setup.sh
  install -m 755 ${../bootstrap-tailscale.sh} $out/.nixpilot/bootstrap-tailscale.sh
  install -m 755 ${./compile_qcom_models.py} $out/.nixpilot/compile_qcom_models.py
  install -m 755 ${nix}/bin/nix $out/.nixpilot/nix
  echo ${runtime} > $out/.nixpilot/root
  echo ${lib.escapeShellArg cache} > $out/.nixpilot/cache
  printf '%s\n' "nix-branch:${name} runtime=${runtime} tree=${tree} nixpilot=${nixpilotRev}" > $out/git_src_commit
  ${lib.optionalString (
    publicKey != null
  ) "echo ${lib.escapeShellArg publicKey} > $out/.nixpilot/public-key"}
''
