# The install of a nix branch on a stock root, without a device: launch_openpilot.sh of the branch in a chroot of
# Ubuntu 24.04 base (the base of AGNOS), with the AGNOS conditions that matter here: a read-only root without /nix,
# a writable /data, sudo without password, the runtime closure only in a binary cache (file:// here, HTTPS on the
# device). The branch is built from the PC tree: the same scripts, on x86_64 (the build host has no aarch64
# emulation). Runs in the Nix sandbox in a user namespace.
#
# Checks: the launcher makes /nix and leaves / read-only, copies the closure into /data/nix, and manager.py runs
# from /data/openpilot with the Nix Python and starts its processes.
{
  runCommand,
  fetchurl,
  mkBinaryCache,
  util-linux,
  gnutar,
  gzip,
  coreutils,
  procps,
  branch,
}:
let
  # AGNOS 20.8 is Ubuntu 24.04
  ubuntu = fetchurl {
    url = "https://cdimage.ubuntu.com/ubuntu-base/releases/24.04/release/ubuntu-base-24.04.5-base-amd64.tar.gz";
    hash = "sha256-53tvEMJZDO+HKzPun2NaDj/R9X+wdMDlK1x/VhR6DIY=";
  };
  cache = mkBinaryCache { rootPaths = [ branch.runtime ]; };
in
assert branch.cache == "file:///data/nix-cache";
runCommand "nixpilot-branch-test"
  {
    nativeBuildInputs = [
      util-linux
      gnutar
      gzip
      coreutils
      procps
    ];
  }
  ''
    work=$PWD
    mkdir root data
    cp -r ${branch} data/openpilot
    chmod -R u+w data/openpilot
    cp -r ${cache} data/nix-cache

    cat > inner.sh <<'EOF'
    set -eu
    r=$1
    # the root: a file system of this user namespace, so that `mount -o remount,rw /` works as on AGNOS. ramfs:
    # a tmpfs remount fails in a user namespace (mount passes its uid option of the parent namespace).
    mount -t ramfs -o mode=755 root "$r"
    # the build sandbox does not allow setuid modes (chmod errors); the files are extracted
    tar -xzf ${ubuntu} -C "$r" --exclude='dev/*' --no-same-owner 2>/dev/null || true
    test -x "$r/usr/bin/bash"
    test ! -e "$r/nix"
    # the mount point of the data partition, as on AGNOS
    mkdir "$r/data"
    # sudo without password (AGNOS: the comma user); the test is root in its user namespace
    printf '#!/bin/sh\nexec "$@"\n' > "$r/usr/local/bin/sudo"
    chmod 755 "$r/usr/local/bin/sudo"
    mount --bind data "$r/data"
    mount -t proc proc "$r/proc"
    mount -t tmpfs tmpfs "$r/tmp"
    # the device nodes of the sandbox (null, zero, ptmx and pts for manager.py's forkpty, shm for msgq)
    mount --rbind /dev "$r/dev"
    # the home of the comma user is writable on AGNOS (params on the PC: ~/.comma)
    mkdir -p data/home
    # read-only as the AGNOS root
    mount -o remount,ro "$r"
    if touch "$r/rw-test" 2>/dev/null; then echo "root is writable" >&2; exit 1; fi
    chroot "$r" /usr/bin/env -i HOME=/data/home PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
      /usr/bin/bash -c 'cd /data/openpilot && exec ./launch_openpilot.sh' > launch.log 2>&1 &
    for _ in $(seq 120); do
      sleep 2
      pgrep -f "manager.py" > /dev/null && break
    done
    sleep 30
    ps -eo pid,args > ps.txt
    readlink "/proc/$(pgrep -f manager.py | head -1)/exe" > manager-exe.txt || echo "no manager.py" > manager-exe.txt
    # the checks, in the chroot view
    chroot "$r" /usr/bin/bash -c '
      set -eux
      # /nix is /data/nix (the bind mount): the same directory
      test "$(stat -c %d:%i /nix)" = "$(stat -c %d:%i /data/nix)"
      test -d /data/nix/store
      root=$(< /data/openpilot/.nixpilot/root)
      test -e "$root/bin/python3"
      test -L /nix/var/nix/gcroots/nixpilot
      if touch /rw-test 2>/dev/null; then echo "root is writable" >&2; exit 1; fi
    '
    echo ok > checks.ok
    EOF
    unshare --user --map-root-user --mount --pid --fork --mount-proc bash inner.sh "$work/root" || true

    echo "--- launch.log"; cat launch.log
    echo "--- processes"; cat ps.txt
    test -f checks.ok
    echo "manager.py runs with: $(< manager-exe.txt)"
    # the Nix Python of the runtime closure, in /nix of the chroot (readlink outside the chroot: $work/root/nix)
    grep -q "^$work/root/nix/store/.*python3" manager-exe.txt
    mkdir $out
    cp launch.log ps.txt manager-exe.txt $out/
  ''
