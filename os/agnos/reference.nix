# The AGNOS release that an openpilot tree requests (its agnos.json; a fork can name its own release), unpacked for static comparison and as the
# source of the Qualcomm vendor blobs. Runs on the build platform, no root: debugfs reads the ext4 image.
#
# agnos.json: `hash` is the SHA-256 of the decompressed download (for system: the Android sparse image),
# so the fetches follow the openpilot pin without hashes in this repo.
{
  lib,
  stdenvNoCC,
  fetchurl,
  xz,
  android-tools,
  e2fsprogs,
  python3,
  manifestFile,
}:
let
  manifest = lib.importJSON manifestFile;
  # all partitions of the device (flash.comma.ai), next to agnos.json: also the GPT of each UFS LUN
  allPartitions = lib.importJSON "${dirOf manifestFile}/all-partitions.json";
  image = name: fetchImage manifest name;
  fetchImage =
    list: name:
    let
      p = lib.findFirst (p: p.name == name) (throw "agnos manifest: no ${name}") list;
    in
    fetchurl {
      name = "agnos-${name}.img";
      # fallback_urls: StarPilot's mirrors (its agnos.py tries them in turn)
      urls = [ p.url ] ++ p.fallback_urls or [ ];
      sha256 = p.hash;
      downloadToTemp = true;
      postFetch = ''
        ${xz}/bin/xz -dc < "$downloadedFile" > $out
      '';
    };
in
stdenvNoCC.mkDerivation {
  name = "agnos-reference";
  strictDeps = true;
  dontUnpack = true;
  nativeBuildInputs = [
    android-tools
    e2fsprogs
    python3
  ];

  passthru = {
    # image "<name>": a stock image of the manifest, decompressed
    inherit manifest image manifestFile;
    # gpt <n>: the GPT of LUN n (the protective MBR, the header, the entries; 4096-byte sectors)
    gpt = n: fetchImage allPartitions "gpt_main_${toString n}";
    boot = image "boot";
    system = image "system";
  };

  buildPhase = ''
    runHook preBuild
    simg2img ${image "system"} system.img
    mkdir rootfs
    # rdump cannot set the owners without root, the modes and contents stay
    debugfs -R "rdump / rootfs" system.img 2> debugfs.log || true
    dumpe2fs -h system.img > dumpe2fs.txt 2>/dev/null
    unpack_bootimg --boot_img ${image "boot"} --out boot > boot.txt
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out
    cp dumpe2fs.txt boot.txt $out/
    cp boot/kernel $out/boot-kernel
    cp rootfs/VERSION $out/

    # every path: type, mode, size, link target
    (cd rootfs && find . -mindepth 1 -printf '%y\t%m\t%s\t%p\t%l\n' | sort -k4) > $out/manifest.tsv

    # enabled units (the symlinks in the .wants directories)
    (cd rootfs/etc/systemd/system && find . -path '*.wants/*' -printf '%h\t%f\n' | sed 's|^\./||' | sort) > $out/enabled-units.tsv

    # Python packages of the venv that openpilot runs on
    (cd rootfs/usr/local/venv/lib/python3.*/site-packages && ls -d *.dist-info | sed 's/\.dist-info$//' | sort) > $out/venv-packages.txt

    # the parts of AGNOS that a NixOS system takes over: comma's scripts, units and config, and the
    # Qualcomm vendor userspace (closed, from comma's BSP) with the firmware files
    mkdir -p $out/rootfs
    (cd rootfs && cp -a --parents \
      usr/comma etc/systemd/system usr/lib/systemd/system/{boot,comma,magic,modem,lte,wifi,power_monitor,power_drop_monitor,brightnessd,ultimate_provisioning,uevent-helper,agnos-debug,adbd,avahi-ssh-publish}.service \
      usr/lib/systemd/system/{ssh,adb}-param-watcher.{path,service} usr/lib/systemd/system/serial-getty@ttyMSM0.service \
      etc/NetworkManager etc/polkit-1/rules.d etc/iptables etc/ssh/sshd_config etc/security/limits.conf etc/sysctl.conf \
      etc/systemd/logind.conf etc/systemd/timesyncd.conf etc/profile \
      usr/lib/firmware usr/sbin/{tftp_server,rmt_storage,cnss_daemon,abctl} usr/bin/pdmappersvc usr/bin/irsc_util \
      $out/rootfs/)
    mkdir -p $out/rootfs/usr/lib/aarch64-linux-gnu
    for f in libadreno_utils.so libagnos-wayland-stubs.so libCB.so libconfigdb.so.0 libcutils.so.0 libdiag.so.1 \
        libdsutils.so.1 libEGL_adreno.so libeglSubDriverWayland.so libgbm.so.1 libGLESv2_adreno.so libgsl.so \
        libllvm-qcom.so liblog.so.0 libqmi_cci.so.1 libqmi_client_qmux.so.1 libqmi_common_so.so.1 libqmi_csi.so.1 \
        libqmi_encdec.so.1 libqmiservices.so.1 libsync.so.0 libtime_genoff.so.1 libxml.so.0; do
      cp -L rootfs/usr/lib/aarch64-linux-gnu/$f $out/rootfs/usr/lib/aarch64-linux-gnu/
    done
    runHook postInstall
  '';
}
