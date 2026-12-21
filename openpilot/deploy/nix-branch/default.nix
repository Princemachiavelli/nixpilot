# The Nix build as an installable openpilot branch for stock AGNOS (docs/architecture.md, Method 1).
#
#   branch    the files of the branch: the prebuilt tree (`prebuilt`: no scons on the device), launch_openpilot.sh
#             from launch_openpilot.sh here, and .nixpilot/ with setup.sh, a static nix, the runtime store path
#             and the binary cache URL. `nix run .#deploy-nix-<patchset>` commits it.
#   runtime   the closure that the device copies to /data/nix: the Python, the tree (its programs and libraries
#             reference it) and `env` (the library paths for tinygrad)
#
# The tree in the branch is materialized as real files (dereferencing any /nix/store symlinks from
# mkDeviceOverlay while preserving intra-tree relative symlinks) so git commits, compile_qcom_models.py,
# launch_env.sh patching, and os-branch.nix all work on writable files without ever pointing into /nix/store.
{
  lib,
  runCommand,
  symlinkJoin,
  writeText,
  python3,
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
runCommand "openpilot-nix-branch-${name}"
  {
    nativeBuildInputs = [ python3 ];
    passthru = { inherit runtime cache publicKey; };
  }
  ''
    # Materialize all /nix/store symlinks (e.g. from mkDeviceOverlay) into real files/dirs while
    # preserving intra-tree relative symlinks (such as system/hardware/comma/agnos.json).
    python3 - ${tree} "$out" <<'PY'
    import os, shutil, sys
    from pathlib import Path

    src_root = Path(sys.argv[1])
    dst_root = Path(sys.argv[2])

    def copy_node(src: Path, dst: Path) -> None:
        if src.is_symlink():
            target = os.readlink(src)
            if os.path.isabs(target):
                resolved = src.resolve(strict=True)
                copy_node(resolved, dst)
            else:
                os.symlink(target, dst)
            return
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
            for entry in sorted(src.iterdir(), key=lambda p: p.name):
                copy_node(entry, dst / entry.name)
            return
        shutil.copy2(src, dst, follow_symlinks=False)

    copy_node(src_root, dst_root)
    PY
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
