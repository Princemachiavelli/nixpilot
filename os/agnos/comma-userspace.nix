# comma's own AGNOS userspace from the AGNOS system image: /usr/comma (boot, setup, modem, display and power
# scripts, agnos-apps) and its systemd units. Built for the device.
#
# The scripts keep their absolute paths (/usr/comma, /usr/local/venv, /data): the NixOS module makes these
# paths. Only the interpreters and the Ubuntu program paths change.
{
  stdenv,
  bash,
  python,
  reference,
}:
stdenv.mkDerivation {
  name = "agnos-comma-userspace";
  dontUnpack = true;
  # patchShebangs: bash scripts get bash, python scripts get the openpilot Python (the AGNOS venv role)
  buildInputs = [
    bash
    python
  ];

  installPhase = ''
    runHook preInstall
    mkdir -p $out/lib/systemd
    cp -a ${reference}/rootfs/usr/comma $out/comma
    cp -a ${reference}/rootfs/usr/lib/systemd/system $out/lib/systemd/system
    chmod -R u+w $out
    # Ubuntu paths in the units: programs from the NixOS system profile
    sed -i -e 's|/usr/bin/|/run/current-system/sw/bin/|g' \
           -e 's|=-/bin/bash |=-/run/current-system/sw/bin/bash |g' \
           -e 's|=/bin/bash |=/run/current-system/sw/bin/bash |g' \
           $out/lib/systemd/system/*
    # run_in_app_group.sh moves the app units to the v1 root cpuset: systemd settings do this here (isolation.nix)
    sed -i 's|=/usr/comma/run_in_app_group.sh |=|' $out/lib/systemd/system/*
    ! grep -l run_in_app_group $out/lib/systemd/system/*
    runHook postInstall
  '';
  # patchShebangs runs in fixupPhase. agnos-apps (setup, reset, updater) are prebuilt Ubuntu programs: not
  # changed, see the comparison report.
}
