# comma's own AGNOS userspace from the AGNOS system image: /usr/comma (boot, setup, modem, display and power
# scripts, agnos-apps) and its systemd units. Built for the device.
#
# The scripts keep their absolute paths (/usr/comma, /usr/local/venv, /data): the NixOS module makes these
# paths. Only the interpreters and the Ubuntu program paths change.
{
  lib,
  stdenv,
  pkgsHostTarget,
  buildPackages,
  python,
  reference,
  mainline ? false,
  agnos-builder-mainline ? null,
  splashImage ? null,
}:
assert mainline -> agnos-builder-mainline != null;
let
  targetBash = pkgsHostTarget.bash;
in
stdenv.mkDerivation {
  name = "agnos-comma-userspace${lib.optionalString mainline "-mainline"}";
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
        mkdir -p $out/lib/systemd
        cp -a ${reference}/rootfs/usr/comma $out/comma
        cp -a ${reference}/rootfs/usr/lib/systemd/system $out/lib/systemd/system
        chmod -R u+w $out
        # Unused prebuilt Ubuntu binaries (123 MiB, unpatched for Nix glibc); Native NixOS launches
        # openpilot directly from /nix/store and manages OS updates via NixOS/flash.sh.
        rm -rf $out/comma/agnos-apps $out/comma/setup $out/comma/reset $out/comma/updater
        ${lib.optionalString mainline ''
          # Overlay mainline Linux 7.3 userspace scripts, systemd units, UFS BSG abctl, and asound.conf
          # from commaai/agnos-builder#779 (excluding LFS pointers like agnos-apps.tar.xz).
          for f in boot.sh brightnessd.py comma.sh lte/lte.sh magic.py power_drop_monitor.py \
                   power_monitor.py sound/init_audio.sh uevent_helper.sh ultimate_provisioning.sh wifi.sh; do
            install -Dm755 ${agnos-builder-mainline}/userspace/root/usr/comma/$f $out/comma/$f
          done
          for u in boot.service lte.service magic.service power_drop_monitor.service \
                   serial-getty@ttyMSM0.service uevent-helper.service ultimate_provisioning.service wifi.service; do
            install -Dm644 ${agnos-builder-mainline}/userspace/root/usr/lib/systemd/system/$u $out/lib/systemd/system/$u
          done
          install -Dm755 ${agnos-builder-mainline}/userspace/root/usr/sbin/abctl $out/bin/abctl
          sed -i -e '1s|^#!/usr/bin/python3$|#!/usr/local/venv/bin/python3|' \
                 -e 's|^RETRIES = 7 << 51$|RETRIES = 3 << 51|' \
                 $out/bin/abctl
          install -Dm644 ${agnos-builder-mainline}/userspace/root/etc/asound.conf $out/etc/asound.conf
          sed -i -e 's|/usr/bin/qrtr-ns|/run/current-system/sw/bin/qrtr-ns|g' \
                 -e 's|/usr/bin/tqftpserv|/run/current-system/sw/bin/tqftpserv|g' \
                 -e 's|/usr/bin/pd-mapper|/run/current-system/sw/bin/pd-mapper|g' \
                 -e 's|/usr/bin/rmtfs|/run/current-system/sw/bin/rmtfs|g' \
                 $out/comma/wifi.sh
          sed -i -e 's|/usr/sbin/halt|/run/current-system/sw/bin/halt|g' \
                 $out/comma/power_drop_monitor.py
        ''}
        # Ubuntu paths in the units: programs from the NixOS system profile
        sed -i -e 's|/usr/bin/|/run/current-system/sw/bin/|g' \
               -e 's|=-/bin/bash |=-/run/current-system/sw/bin/bash |g' \
               -e 's|=/bin/bash |=/run/current-system/sw/bin/bash |g' \
               -e 's|=/bin/sh |=/run/current-system/sw/bin/sh |g' \
               -e 's|=-/sbin/agetty |=-/run/current-system/sw/bin/agetty |g' \
               -e 's|=-/bin/stty |=-/run/current-system/sw/bin/stty |g' \
               $out/lib/systemd/system/*
        # run_in_app_group.sh moves the app units to the v1 root cpuset: systemd settings do this here (isolation.nix)
        sed -i 's|=/usr/comma/run_in_app_group.sh |=|' $out/lib/systemd/system/*
        ! grep -l run_in_app_group $out/lib/systemd/system/*

        # NixOS root is read-write ext4 (not read-only with /usr/default/home); mounting tmpfs over /var would hide
        # /var/empty (breaking sshd) and /var/lib/nixos, and /usr/default/home does not exist.
        sed -i -e 's#^run_init mount_var$#\# nixpilot: /var lives on rw rootfs#' \
               -e 's#^run_init mount_home$#\# nixpilot: /home lives on rw rootfs#' \
               -e 's#^  mount -t tmpfs -o rw,nosuid,nodev,size=150M,nr_inodes=1M,mode=1777 tmpfs /tmp$#  mountpoint -q /tmp || mount -t tmpfs -o rw,nosuid,nodev,size=150M,nr_inodes=1M,mode=1777 tmpfs /tmp#' \
               $out/comma/boot.sh
        ${lib.optionalString mainline ''
          # Mainline boot.sh polls ALSA SEC_MI2S for 5s before udev probes the sound card, blocking
          # boot.service (and every unit after it) by ~4.5s. Run start_sound detached so boot.service
          # finishes in <1s while our controlC0 udev rule + background start_sound still init audio.
          sed -i 's#^run_init start_sound$#(start_sound) >/dev/null 2>\&1 \&#' $out/comma/boot.sh
        ''}

        # Qualcomm modem/Wi-Fi daemons live in /run/current-system/sw/bin (from agnos-vendor) on NixOS
        sed -i -e 's|/usr/bin/irsc_util|/run/current-system/sw/bin/irsc_util|g' \
               -e 's|/usr/sbin/rmt_storage|/run/current-system/sw/bin/rmt_storage|g' \
               -e 's|/usr/sbin/tftp_server|/run/current-system/sw/bin/tftp_server|g' \
               -e 's|/usr/bin/pdmappersvc|/run/current-system/sw/bin/pdmappersvc|g' \
               -e 's|/usr/sbin/cnss_daemon|/run/current-system/sw/bin/cnss_daemon|g' \
               $out/comma/wifi.sh

        # NixOS uses sshd.service rather than Ubuntu's ssh.service
        sed -i -e 's|systemctl start ssh$|systemctl start sshd|' \
               -e 's|systemctl stop ssh.socket ssh$|systemctl stop sshd|' \
               $out/comma/set_ssh.sh

        # ppp's chat binary lives in /run/current-system/sw/bin on NixOS
        sed -i 's|/usr/sbin/chat|/run/current-system/sw/bin/chat|g' $out/comma/modem.py

        # Use POSIX uname -n instead of hostname (avoids extra inetutils dependency)
        sed -i 's|$(hostname)|$(uname -n)|g' $out/comma/avahi-publish-service.sh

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
    p.write_text(src.replace(old, new, 1))
    py_compile.compile(str(p), doraise=True)
    PY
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
