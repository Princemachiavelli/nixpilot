# StarPilot's vendored runtime programs, built by Nix in place of the binaries committed to its tree (galaxy/bin,
# soloist/pulseaudio, soloist/bluealsa). The output has the layout of openpilot/starpilot/ for these parts;
# openpilot-device copies it into the tree (stack.nix). Built for the device (callPackage of pkgsDevice).
#
#   galaxy/bin/          frpc (remote access), hev-socks5-tunnel (companion uplink), hostapd and hostapd_cli
#                        (hotspot), each with the name of the committed binary, and the SHA-256 files beside them.
#                        frpc-sha256: the digest for frpc_asset.py (the runtime starts only that file).
#   soloist/bluealsa/    BlueALSA 5.0.0 as soloist/bluealsa/build.sh builds it (its patch and configure flags):
#                        bin/, lib/ (the ALSA plugins) and SHA256SUMS (bluealsa_runtime.validate).
#   soloist/pulseaudio/  the PulseAudio server for Soloist: bin/pulseaudio and bin/pactl, lib/ (the client
#                        libraries that Soloist and the phone relay load with LD_LIBRARY_PATH), modules/
#                        (--dl-search-path) and SHA256SUMS.
#
# src: the StarPilot tree (the BlueALSA patch).
{
  runCommand,
  pkgsStatic,
  frp,
  hostapd,
  pulseaudio,
  libsndfile,
  bluez-alsa,
  ldacbt,
  libsamplerate,
  src,
}:
let
  starpilot = "${src}/openpilot/starpilot";

  # as frp's release build: pure Go (no cgo)
  frpc = frp.overrideAttrs (o: {
    env = (o.env or { }) // {
      CGO_ENABLED = "0";
    };
    subPackages = [ "cmd/frpc" ];
  });
  hev-socks5-tunnel = pkgsStatic.callPackage ./hev-socks5-tunnel.nix { };

  # build.sh: --disable-debug --disable-manpages --enable-ldac --enable-ofono --with-libsamplerate, state in
  # /data/starpilot/bluealsa5, no AAC. systemd stays on: nixpkgs' systemdSupport = false does not configure
  # (UPSTREAM.md); the units are not used, the launcher starts the daemon
  bluealsa = (bluez-alsa.override { aacSupport = false; }).overrideAttrs (o: {
    patches = (o.patches or [ ]) ++ [
      "${starpilot}/soloist/bluealsa/patches/0001-pcm-poll-revents-unread-event.patch"
    ];
    buildInputs = o.buildInputs ++ [
      ldacbt
      libsamplerate
    ];
    configureFlags = o.configureFlags ++ [
      "--localstatedir=/data/starpilot/bluealsa5"
      "--disable-debug"
      "--disable-manpages"
      "--enable-ldac"
      "--enable-ofono"
      "--with-libsamplerate"
    ];
  });

  # Soloist (a foreign binary: the loader and glibc of the OS, AGNOS 20: glibc 2.39) loads the client libraries.
  # The codec libraries of libsndfile need a newer glibc (libmp3lame: GLIBC_2.43) and the server does not use them
  # (only the WAV files of its sample cache). No Bluetooth modules: the server uses only the ALSA sink.
  pulseaudio' = pulseaudio.override {
    libsndfile = libsndfile.overrideAttrs (o: {
      buildInputs = [ ];
      configureFlags = (o.configureFlags or [ ]) ++ [
        "--disable-external-libs"
        "--disable-mpeg"
      ];
      # nixpkgs links these on every platform (UPSTREAM.md)
      env = o.env // {
        NIX_CFLAGS_LINK = "";
      };
    });
    bluetoothSupport = false;
  };
in
runCommand "starpilot-bundles"
  {
    passthru = {
      inherit
        frpc
        hev-socks5-tunnel
        bluealsa
        hostapd
        ;
      pulseaudio = pulseaudio';
    };
  }
  ''
    bin=$out/galaxy/bin
    mkdir -p $bin
    install -m 755 ${frpc}/bin/frpc $bin/frpc_linux_arm64
    install -m 755 ${hev-socks5-tunnel}/bin/hev-socks5-tunnel $bin/hev-socks5-tunnel_linux_arm64
    install -m 755 ${hostapd}/bin/hostapd $bin/hostapd_linux_arm64
    install -m 755 ${hostapd}/bin/hostapd_cli $bin/hostapd_cli_linux_arm64
    (cd $bin
      sha256sum hev-socks5-tunnel_linux_arm64 > hev-socks5-tunnel.sha256
      sha256sum hostapd_linux_arm64 hostapd_cli_linux_arm64 > hostapd.sha256
      sha256sum frpc_linux_arm64 | cut -d' ' -f1 > $out/frpc-sha256)
    echo ${frpc.version} > $out/frpc-version

    bluealsa_dir=$out/soloist/bluealsa
    mkdir -p $bluealsa_dir/bin $bluealsa_dir/lib
    for f in bluealsad bluealsactl bluealsa-aplay; do
      install -m 755 ${bluealsa}/bin/$f $bluealsa_dir/bin/
    done
    for k in pcm ctl; do
      install -m 755 ${bluealsa}/lib/alsa-lib/libasound_module_''${k}_bluealsa.so $bluealsa_dir/lib/
    done
    (cd $bluealsa_dir && sha256sum bin/* lib/* > SHA256SUMS)

    pa=$out/soloist/pulseaudio
    mkdir -p $pa/bin $pa/lib
    ln -s ${pulseaudio'}/bin/pulseaudio ${pulseaudio'}/bin/pactl $pa/bin/
    ln -s ${pulseaudio'}/lib/libpulse.so.0 ${pulseaudio'}/lib/libpulse-simple.so.0 $pa/lib/
    ln -s ${pulseaudio'}/lib/pulseaudio/modules $pa/modules
    for m in alsa-sink native-protocol-unix null-sink pipe-sink; do
      [ -e $pa/modules/module-$m.so ] || { echo "PulseAudio has no module-$m" >&2; exit 1; }
    done
    (cd $pa && sha256sum bin/* lib/* > SHA256SUMS)
  ''
