#!/usr/bin/env bash
# sim-test-run-<patchset> [OUT_DIR] [driver options]: the NixOS container test outside the Nix sandbox, as a
# normal user, with the GPU of the host. The test driver needs root for systemd-nspawn: as in the Nix sandbox
# (uid-range), it gets a user namespace (subuid range of the user), its own mount, network, PID and cgroup
# namespaces and a delegated cgroup.
#
# DRIVER: the nixos-test-driver package of the test (set by the wrapper in tests/sim-container/default.nix).
set -euo pipefail

out=$(realpath -m "${1:-sim-test-out}")
shift || true
mkdir -p "$out"
# machine state of the driver. Not on tmpfs (the driver uses chattr), a short path (Unix sockets: 108 bytes),
# removed in the namespace (files of the subuid range).
work="${XDG_CACHE_HOME:-$HOME/.cache}/nixpilot/sim-state"
mkdir -p "$work"

opengl=$(readlink -f /run/opengl-driver)
# the user manager makes the delegated cgroup; its bus is in /run/user/<uid> (some terminals set another
# XDG_RUNTIME_DIR)
if [ -S "/run/user/$(id -u)/bus" ]; then
  XDG_RUNTIME_DIR="/run/user/$(id -u)"
  export XDG_RUNTIME_DIR
fi
# shellcheck disable=SC2016
exec systemd-run --user --scope --quiet -p Delegate=yes -- \
  unshare --user --map-root-user --map-auto --mount --net --pid --fork --mount-proc --cgroup --kill-child -- \
  bash -c '
    set -e
    out=$1 opengl=$2 work=$3
    shift 4
    # the cgroup namespace: the delegated scope as root, the driver in a leaf (no processes in inner cgroups)
    mount -t cgroup2 none /sys/fs/cgroup
    mkdir -p /sys/fs/cgroup/driver
    echo 0 > /sys/fs/cgroup/driver/cgroup.procs
    for c in $(cat /sys/fs/cgroup/cgroup.controllers); do echo "+$c" 2> /dev/null > /sys/fs/cgroup/cgroup.subtree_control || true; done
    # the driver mounts a tmpfs on /run when it cannot write it: make it here and keep the host GPU driver
    mount -t tmpfs none /run
    ln -s "$opengl" /run/opengl-driver
    mkdir -p /run/netns
    find "$work" -mindepth 1 -delete
    cd "$work"
    unset XDG_RUNTIME_DIR
    export TMPDIR="$work" LOGFILE=/dev/null
    # the reset of the machine state uses chattr -i, which the user namespace does not allow: removed above
    exec "$DRIVER/bin/nixos-test-driver" --keep-machine-state -o "$out" "$@"
  ' run-test "$out" "$opengl" "$work" -- "$@"
