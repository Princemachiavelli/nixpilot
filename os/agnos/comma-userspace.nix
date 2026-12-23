# comma's own AGNOS userspace from the AGNOS system image: hardware scripts (boot, modem, display,
# power) and systemd units, rewritten to Nix store paths so neither /usr/comma nor /usr/local/venv
# symlinks are needed on NixOS. Built for the device.
{
  lib,
  stdenv,
  pkgsHostTarget,
  buildPackages,
  python,
  reference ? null,
  mainline ? false,
  agnos-builder-mainline ? null,
  splashImage ? null,
}:
assert (!mainline) -> reference != null;
assert mainline -> agnos-builder-mainline != null;
let
  targetBash = pkgsHostTarget.bash;
in
stdenv.mkDerivation {
  name = "agnos-comma-userspace${lib.optionalString mainline "-mainline"}";
  outputs = [
    "out"
    "bin"
  ];
  strictDeps = true;
  dontUnpack = true;
  # patchShebangs --host: bash scripts get the target (aarch64) bash, python scripts get the openpilot Python
  buildInputs = [
    targetBash
    python
  ];
  dontPatchShebangs = true;
  disallowedReferences = lib.optionals (stdenv.buildPlatform != stdenv.hostPlatform) [
    buildPackages.bash
    buildPackages.bashNonInteractive
  ];

  installPhase = ''
        runHook preInstall
        mkdir -p $out/lib/systemd/system $bin/bin
        ${
          if mainline then
            ''
              # Mainline Linux 7.3: source comma scripts, systemd units, UFS BSG abctl, and asound.conf
              # directly from the small agnos-builder-mainline git tree (no 1+ GiB stock AGNOS rootfs
              # reference.nix download or unpack required).
              cp -a ${agnos-builder-mainline}/userspace/root/usr/comma $out/comma
              cp -a ${agnos-builder-mainline}/userspace/root/usr/lib/systemd/system/*.service \
                    ${agnos-builder-mainline}/userspace/root/usr/lib/systemd/system/*.path \
                    $out/lib/systemd/system/
              chmod -R u+w $out
              rm -rf $out/comma/agnos-apps* $out/comma/setup $out/comma/reset $out/comma/updater \
                     $out/comma/wlan $out/comma/boot.sh $out/comma/wifi.sh $out/comma/uevent_helper.sh \
                     $out/comma/ultimate_provisioning.sh $out/comma/apt_setup.sh $out/comma/apt_teardown.sh \
                     $out/comma/avahi-publish-service.sh $out/comma/debug.py $out/comma/test_agnos.py
              rm -f $out/lib/systemd/system/{boot,wifi,uevent-helper,ultimate_provisioning}.service
              install -Dm644 ${agnos-builder-mainline}/userspace/root/etc/asound.conf $out/etc/asound.conf
              sed -i -e 's|/usr/sbin/halt|/run/current-system/sw/bin/halt|g' \
                     $out/comma/power_drop_monitor.py
              sed -i -e 's|sudo poweroff|/run/current-system/sw/bin/systemctl poweroff|g' \
                     $out/comma/power_monitor.py
            ''
          else
            ''
              cp -a ${reference}/rootfs/usr/comma $out/comma
              cp -a ${reference}/rootfs/usr/lib/systemd/system/* $out/lib/systemd/system/
              chmod -R u+w $out
              # Unused prebuilt Ubuntu binaries (123 MiB, unpatched for Nix glibc); Native NixOS launches
              # openpilot directly from /nix/store and manages OS updates via NixOS/flash.sh.
              rm -rf $out/comma/agnos-apps $out/comma/setup $out/comma/reset $out/comma/updater
            ''
        }
        # Replaced on all kernels by native services.avahi.extraServiceFiles and systemd-pstore.service
        rm -f $out/lib/systemd/system/avahi-ssh-publish.service $out/lib/systemd/system/agnos-debug.service
        # Rewrite Ubuntu, /usr/local/venv, and /usr/comma paths in units to Nix store / system profile paths
        sed -i -e 's|/usr/local/venv/bin/python3|${python}/bin/python3|g' \
               -e 's|/usr/local/venv/bin/python|${python}/bin/python|g' \
               -e "s|/usr/comma|$out/comma|g" \
               -e 's|/usr/bin/|/run/current-system/sw/bin/|g' \
               -e 's|=-/bin/bash |=-/run/current-system/sw/bin/bash |g' \
               -e 's|=/bin/bash |=/run/current-system/sw/bin/bash |g' \
               -e 's|=/bin/sh |=/run/current-system/sw/bin/sh |g' \
               -e 's|=-/sbin/agetty |=-/run/current-system/sw/bin/agetty |g' \
               -e 's|=-/bin/stty |=-/run/current-system/sw/bin/stty |g' \
               $out/lib/systemd/system/*
        # run_in_app_group.sh moves the app units to the v1 root cpuset: systemd settings do this here (isolation.nix)
        sed -i "s|=$out/comma/run_in_app_group.sh |=|" $out/lib/systemd/system/*
        ! grep -l run_in_app_group $out/lib/systemd/system/*

        # Rewrite hardcoded /usr/comma and /usr/local/venv references inside comma scripts to Nix store paths
        sed -i -e "s|/usr/comma/bg.png|$out/comma/bg.png|g" $out/comma/magic.py
        sed -i -e "s|/usr/comma/|$out/comma/|g" \
               -e "s|/usr/local/venv/bin/python|${python}/bin/python|g" \
               $out/comma/comma.sh
        if [ -f $out/comma/shims/pip ]; then
          sed -i -e "s|/usr/local/venv/bin/pip|${python}/bin/pip|g" $out/comma/shims/pip
        fi

        ${lib.optionalString (!mainline) ''
          sed -i -e "s|/usr/comma/|$out/comma/|g" \
                 -e "s|/usr/local/venv/bin/python|${python}/bin/python|g" \
                 $out/comma/boot.sh
          # NixOS root is read-write ext4 (not read-only with /usr/default/home); mounting tmpfs over /var would hide
          # /var/empty (breaking sshd) and /var/lib/nixos, and /usr/default/home does not exist.
          sed -i -e 's#^run_init mount_var$#\# nixpilot: /var lives on rw rootfs#' \
                 -e 's#^run_init mount_home$#\# nixpilot: /home lives on rw rootfs#' \
                 -e 's#^  mount -t tmpfs -o rw,nosuid,nodev,size=150M,nr_inodes=1M,mode=1777 tmpfs /tmp$#  mountpoint -q /tmp || mount -t tmpfs -o rw,nosuid,nodev,size=150M,nr_inodes=1M,mode=1777 tmpfs /tmp#' \
                 $out/comma/boot.sh

          # Qualcomm modem/Wi-Fi daemons live in /run/current-system/sw/bin (from agnos-vendor) on NixOS
          sed -i -e 's|/usr/bin/irsc_util|/run/current-system/sw/bin/irsc_util|g' \
                 -e 's|/usr/sbin/rmt_storage|/run/current-system/sw/bin/rmt_storage|g' \
                 -e 's|/usr/sbin/tftp_server|/run/current-system/sw/bin/tftp_server|g' \
                 -e 's|/usr/bin/pdmappersvc|/run/current-system/sw/bin/pdmappersvc|g' \
                 -e 's|/usr/sbin/cnss_daemon|/run/current-system/sw/bin/cnss_daemon|g' \
                 $out/comma/wifi.sh

          # Use POSIX uname -n instead of hostname (avoids extra inetutils dependency)
          sed -i 's|$(hostname)|$(uname -n)|g' $out/comma/avahi-publish-service.sh
        ''}

        # NixOS uses sshd.service rather than Ubuntu's ssh.service
        sed -i -e 's|systemctl start ssh$|systemctl start sshd|' \
               -e 's|systemctl stop ssh.socket ssh$|systemctl stop sshd|' \
               $out/comma/set_ssh.sh

        # ppp's chat binary lives in /run/current-system/sw/bin on NixOS
        sed -i 's|/usr/sbin/chat|/run/current-system/sw/bin/chat|g' $out/comma/modem.py

        ${lib.optionalString mainline ''
          # Support Quectel EG25-G USB CDC-ECM mode (MODEM_DATA_MODE=ecm) on mainline
          ${buildPackages.python3}/bin/python3 ${./patch_modem_ecm.py} "$out/comma/modem.py"
        ''}

        ${lib.optionalString (splashImage != null) ''
          # Optional custom boot splash image (overrides stock AGNOS /usr/comma/bg.png).
          install -Dm644 ${splashImage} $out/comma/bg.png
        ''}

        # Show "NixOS  slot _a" (or _b) on the boot splash screen drawn by magic.py so the active OS and
        # A/B slot are immediately visible on boot (stock AGNOS shows only the plain comma logo).
        ${buildPackages.python3}/bin/python3 - "$out/comma/magic.py" <<'PY'
    import pathlib, py_compile, sys

    p = pathlib.Path(sys.argv[1])
    src = p.read_text()
    old = """def show_background(tex, pos):
      rl.begin_drawing()
      rl.draw_texture(tex, int(pos.x), int(pos.y), rl.WHITE)
      rl.end_drawing()
      power_screen()"""
    new = """def _nixpilot_boot_label():
      slot = "?"
      try:
        for tok in open("/proc/cmdline").read().split():
          if tok.startswith("androidboot.slot_suffix="):
            slot = tok.split("=", 1)[1]
            break
      except Exception:
        pass
      status = ""
      try:
        import fcntl
        with open("/dev/sde", "rb", buffering=0) as f:
          sec = struct.unpack("I", fcntl.ioctl(f, 0x1268, bytes(4)))[0]
          hdr = os.pread(f.fileno(), sec, sec)
          if hdr[:8] == b"EFI PART":
            start, count, esize = struct.unpack_from("<QII", hdr, 72)
            entries = os.pread(f.fileno(), count * esize, start * sec)
            want = f"boot{slot}"
            for off in range(0, len(entries), esize):
              e = entries[off:off + esize]
              if e[:16] == bytes(16):
                continue
              name = e[56:128].decode("utf-16le", errors="ignore").split("\\0", 1)[0]
              if name == want:
                flags = struct.unpack_from("<Q", e, 48)[0]
                if flags & (1 << 54):
                  status = " (ok)"
                else:
                  tries = (flags >> 51) & 0x7
                  status = f" (tries:{tries})"
                break
      except Exception:
        pass
      return f"NixOS  slot {slot}{status}"

    def show_background(tex, pos):
      rl.begin_drawing()
      rl.clear_background(rl.BLACK)
      rl.draw_texture(tex, int(pos.x), int(pos.y), rl.WHITE)
      try:
        label = _nixpilot_boot_label()
        fs = max(20, rl.get_screen_width() // 24)
        tw = rl.measure_text(label, fs)
        rl.draw_text(label, (rl.get_screen_width() - tw) // 2, rl.get_screen_height() - fs - 16, fs, rl.SKYBLUE)
      except Exception:
        pass
      rl.end_drawing()
      power_screen()"""
    assert old in src, "magic.py show_background block not found"
    src = src.replace(old, new, 1)
    ${lib.optionalString mainline ''
    old_listen = "  server.listen(1)"
    new_listen = (
      "  server.listen(1)\n"
      "  def _sd_notify(msg):\n"
      "    ns = os.getenv('NOTIFY_SOCKET')\n"
      "    if not ns:\n"
      "      return\n"
      "    try:\n"
      "      addr = ('\\0' + ns[1:]) if ns.startswith('@') else ns\n"
      "      with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:\n"
      "        s.sendto(msg, addr)\n"
      "    except OSError:\n"
      "      pass\n"
      "  _sd_notify(b'READY=1')\n"
      "  _last_wd = time.monotonic()"
    )
    assert old_listen in src, "magic.py server.listen(1) not found"
    src = src.replace(old_listen, new_listen, 1)

    old_accept_loop = "  while True:\n    dead = [t for t in list(clients) if not t.is_alive()]"
    new_accept_loop = (
      "  while True:\n"
      "    if time.monotonic() - _last_wd >= 10.0:\n"
      "      _sd_notify(b'WATCHDOG=1')\n"
      "      _last_wd = time.monotonic()\n"
      "    dead = [t for t in list(clients) if not t.is_alive()]"
    )
    assert old_accept_loop in src, "magic.py accept loop not found"
    src = src.replace(old_accept_loop, new_accept_loop, 1)
    ''}
    p.write_text(src)
    py_compile.compile(str(p), doraise=True)
    PY
        ${lib.optionalString mainline ''
          # Patch brightnessd.py and power_monitor.py with sd_notify READY=1 + WATCHDOG=1 (zero deps)
          ${buildPackages.python3}/bin/python3 - "$out/comma/brightnessd.py" "$out/comma/power_monitor.py" <<'PY'
    import pathlib, py_compile, sys

    HELPER = """
    def _sd_notify(msg: bytes):
      import socket as _sock
      ns = os.getenv("NOTIFY_SOCKET")
      if not ns:
        return
      try:
        addr = ("\\0" + ns[1:]) if ns.startswith("@") else ns
        with _sock.socket(_sock.AF_UNIX, _sock.SOCK_DGRAM) as s:
          s.sendto(msg, addr)
      except OSError:
        pass
    """

    for path_str in sys.argv[1:]:
      p = pathlib.Path(path_str)
      src = p.read_text()
      marker = 'if __name__ == "__main__":'
      assert marker in src, f"main guard not found in {p}"
      head, tail = src.split(marker, 1)
      assert "  while True:" in tail, f"main while True not found in {p}"
      tail = tail.replace("  while True:", "  _sd_notify(b'READY=1')\n  while True:\n    _sd_notify(b'WATCHDOG=1')", 1)
      p.write_text(head + HELPER + "\n" + marker + tail)
      py_compile.compile(str(p), doraise=True)
    PY
        ''}
        runHook postInstall
  '';

  # Force target (aarch64) bash and Python interpreters in $out/comma: reference.nix (built on x86_64)
  # already ran patchShebangs against x86_64 bash, so --update is required to replace /nix/store shebangs.
  postFixup = ''
    HOST_PATH="${
      lib.makeBinPath [
        targetBash
        python
      ]
    }" patchShebangs --host --update $out/comma
    ${lib.optionalString stdenv.hostPlatform.isAarch64 ''
      for f in $(find $out/comma -type f -executable); do
        interp=$(head -n 1 "$f" | sed -n 's/^#![[:space:]]*\([^[:space:]]*\).*/\1/p')
        if [ -n "$interp" ] && [ -e "$interp" ]; then
          if ! ${stdenv.cc.bintools.bintools_bin}/bin/${stdenv.cc.targetPrefix}readelf -h "$interp" 2>/dev/null | grep -q 'Machine:.*AArch64'; then
            echo "ERROR: non-AArch64 shebang in $f: $interp" >&2
            exit 1
          fi
        fi
      done
    ''}
  '';
  # agnos-apps (setup, reset, updater) are stripped above; Native NixOS launches openpilot from /nix/store.
}
