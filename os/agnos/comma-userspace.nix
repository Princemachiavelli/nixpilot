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
    replace_in_units() {
      local from="$1" to="$2" matched=0
      for unit in "$out"/lib/systemd/system/*; do
        if grep -qF -- "$from" "$unit"; then
          substituteInPlace "$unit" --replace-fail "$from" "$to"
          matched=1
        fi
      done
      if [ "$matched" -eq 0 ]; then
        echo "ERROR: expected pattern not found in any systemd unit: $from" >&2
        exit 1
      fi
    }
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
          # Shared zero-dependency systemd sd_notify(3) helper imported by magic/modem/brightnessd/power_monitor.
          install -Dm644 ${./nixpilot_sdnotify.py} $out/comma/nixpilot_sdnotify.py
          # Finds an LTE link that is up but moves no data. Imported by modem.
          install -Dm644 ${./nixpilot_data_check.py} $out/comma/nixpilot_data_check.py
          # Apply mainline upstream patches before path substitutions so patches match pristine upstream context.
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/magic-slot-label.patch}
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/magic-sd-notify.patch}
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/magic-gamma-curves.patch}
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/modem-ecm-watchdog-nitz.patch}
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/modem-low-cpu.patch}
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/modem-ecm-healthcheck.patch}
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/modem-reset-urc-robustness.patch}
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/modem-data-check.patch}
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/lte-fast-warm-boot.patch}
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/brightnessd-sd-notify.patch}
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/power-monitor-sd-notify.patch}
          bash -n "$out/comma/lte/lte.sh"
          substituteInPlace $out/comma/power_monitor.py \
            --replace-fail 'sudo poweroff' '/run/current-system/sw/bin/systemctl poweroff'
          # Start DRM splash (magic.service) right after local-fs.target in parallel with boot.service
          # (/dev/dri/card0 is ready at ~0.84s; magic does not need ADSP/CDSP remoteproc wake).
          # Also remove Conflicts=/Before=shutdown.target so magic.service keeps the splash on screen
          # throughout shutdown/unmounts until systemd-shutdown hands off to hardware reboot().
          substituteInPlace $out/lib/systemd/system/magic.service \
            --replace-fail $'After=boot.service\nBefore=shutdown.target\nConflicts=shutdown.target' \
                           'After=local-fs.target'
          # Start LTE/modem early (systemd drop-ins cannot clear After= with an empty value).
          substituteInPlace $out/lib/systemd/system/lte.service \
            --replace-fail 'After=boot.service network.target' 'After=systemd-udev-trigger.service'
          substituteInPlace $out/lib/systemd/system/modem.service \
            --replace-fail 'After=lte.service network.target' 'After=lte.service'
        ''
      else
        ''
          cp -a ${reference}/rootfs/usr/comma $out/comma
          cp -a ${reference}/rootfs/usr/lib/systemd/system/* $out/lib/systemd/system/
          chmod -R u+w $out
          # Unused prebuilt Ubuntu binaries (123 MiB, unpatched for Nix glibc); Native NixOS launches
          # openpilot directly from /nix/store and manages OS updates via NixOS/flash.sh.
          rm -rf $out/comma/agnos-apps $out/comma/setup $out/comma/reset $out/comma/updater
          # Show "slot _a (ok)" (or _b / tries:N) and shutdown state on the boot splash drawn by magic.py.
          patch --fuzz=0 -d "$out/comma" -p1 < ${./patches/magic-slot-label.patch}
        ''
    }
    # Replaced on all kernels by native services.avahi.extraServiceFiles and systemd-pstore.service
    rm -f $out/lib/systemd/system/avahi-ssh-publish.service $out/lib/systemd/system/agnos-debug.service
    # Brownout halt directly via libc reboot(RB_HALT_SYSTEM) instead of fork/execing halt -f
    # (from commaai/agnos-builder#786): faster shutdown on capacitor reserve.
    substituteInPlace $out/comma/power_drop_monitor.py \
      --replace-fail 'import subprocess' 'import ctypes' \
      --replace-fail 'subprocess.call(["/usr/sbin/halt", "-f"])' $'os.sync()\n  ctypes.CDLL(None).reboot(0xCDEF0123)  # RB_HALT_SYSTEM'
    # Rewrite Ubuntu, /usr/local/venv, and /usr/comma paths in units to Nix store / system profile paths
    replace_in_units '/usr/local/venv/bin/python' '${python}/bin/python'
    replace_in_units '/usr/comma' "$out/comma"
    replace_in_units '/usr/bin/' '/run/current-system/sw/bin/'
    replace_in_units '=/bin/bash ' '=/run/current-system/sw/bin/bash '
    replace_in_units '=-/sbin/agetty ' '=-/run/current-system/sw/bin/agetty '
    ${
      if mainline then
        ''
          replace_in_units '=-/bin/stty ' '=-/run/current-system/sw/bin/stty '
        ''
      else
        ''
          replace_in_units '=-/bin/bash ' '=-/run/current-system/sw/bin/bash '
          replace_in_units '=/bin/sh ' '=/run/current-system/sw/bin/sh '
          replace_in_units '=/bin/stty ' '=/run/current-system/sw/bin/stty '
        ''
    }
    # run_in_app_group.sh moves the app units to the v1 root cpuset: systemd settings do this here (isolation.nix)
    replace_in_units "=$out/comma/run_in_app_group.sh " "="
    ! grep -lE 'run_in_app_group|/usr/comma|/usr/local/venv|/usr/bin/|=-?/bin/|=-?/sbin/' "$out"/lib/systemd/system/*

    # Rewrite hardcoded /usr/comma and /usr/local/venv references inside comma scripts to Nix store paths
    substituteInPlace $out/comma/magic.py \
      --replace-fail '/usr/comma/bg.png' "$out/comma/bg.png"
    substituteInPlace $out/comma/comma.sh \
      --replace-fail '/usr/comma/' "$out/comma/"
    if [ -f $out/comma/shims/pip ]; then
      substituteInPlace $out/comma/shims/pip \
        --replace-fail '/usr/local/venv/bin/pip' '${python}/bin/pip'
    fi

    ${lib.optionalString (!mainline) ''
      substituteInPlace $out/comma/boot.sh \
        --replace-fail '/usr/comma/' "$out/comma/" \
        --replace-fail '/usr/local/venv/bin/python' '${python}/bin/python' \
        --replace-fail 'run_init mount_var' '# nixpilot: /var lives on rw rootfs' \
        --replace-fail 'run_init mount_home' '# nixpilot: /home lives on rw rootfs' \
        --replace-fail \
          '  mount -t tmpfs -o rw,nosuid,nodev,size=150M,nr_inodes=1M,mode=1777 tmpfs /tmp' \
          '  mountpoint -q /tmp || mount -t tmpfs -o rw,nosuid,nodev,size=150M,nr_inodes=1M,mode=1777 tmpfs /tmp'

      # Qualcomm modem/Wi-Fi daemons live in /run/current-system/sw/bin (from agnos-vendor) on NixOS
      substituteInPlace $out/comma/wifi.sh \
        --replace-fail '/usr/bin/irsc_util' '/run/current-system/sw/bin/irsc_util' \
        --replace-fail '/usr/sbin/rmt_storage' '/run/current-system/sw/bin/rmt_storage' \
        --replace-fail '/usr/sbin/tftp_server' '/run/current-system/sw/bin/tftp_server' \
        --replace-fail '/usr/bin/pdmappersvc' '/run/current-system/sw/bin/pdmappersvc' \
        --replace-fail '/usr/sbin/cnss_daemon' '/run/current-system/sw/bin/cnss_daemon'

      # Use POSIX uname -n instead of hostname (avoids extra inetutils dependency)
      substituteInPlace $out/comma/avahi-publish-service.sh \
        --replace-fail '$(hostname)' '$(uname -n)'
    ''}

    # NixOS uses socket-activated sshd.socket (services.openssh.startWhenNeeded = true)
    substituteInPlace $out/comma/set_ssh.sh \
      --replace-fail 'systemctl start ssh' 'systemctl start sshd.socket' \
      --replace-fail 'systemctl stop ssh.socket ssh' 'systemctl stop sshd.socket'

    # ppp's chat binary lives in /run/current-system/sw/bin on NixOS
    substituteInPlace $out/comma/modem.py \
      --replace-fail '/usr/sbin/chat' '/run/current-system/sw/bin/chat'

    ${lib.optionalString (splashImage != null) ''
      # Optional custom boot splash image (overrides stock AGNOS /usr/comma/bg.png).
      install -Dm644 ${splashImage} $out/comma/bg.png
    ''}

    # Pre-compile deterministic hash-checked Python 3.12 bytecode matching target runtime (survives Nix epoch-1 mtime reset).
    ${buildPackages.python312}/bin/python3 -m compileall -q -f --invalidation-mode checked-hash "$out/comma"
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
