# The NixOS image as an openpilot OS update (GOAL.md, (2) method a): the files that a branch needs so that
# openpilot's own updater (common/hardware/comma/agnos.py) flashes the image to the inactive A/B slot.
#
#   $out/agnos.json             the manifest for openpilot/system/hardware/comma/agnos.json of the branch: the stock
#                               firmware entries of the openpilot pin (the same hashes: agnos.py skips them), then
#                               boot and system of this image
#   $out/VERSION                AGNOS_VERSION for launch_env.sh of the branch (= /VERSION of the image)
#   $out/boot-<hash>.img.xz     boot.img (not sparse, full_check: agnos.py hashes the whole partition)
#   $out/system-<hash>.img.xz   the ext4 image as an Android sparse image (RAW and FILL chunks only, sparse.py);
#                               without full_check agnos.py writes hash_raw after the image on the partition
#
# baseUrl: where the .img.xz files are hosted (for example a GitHub release of the fork).
{
  lib,
  runCommand,
  python3,
  xz,
  reference,
  boot-img,
  system-img,
  version,
  baseUrl,
}:
let
  stock = lib.filter (
    p:
    !(lib.elem p.name [
      "boot"
      "system"
    ])
  ) reference.manifest;
  # system_a/system_b and boot_a/boot_b in AGNOS gpt_main_0.img (4096 byte sectors); agnos.py writes 64 bytes
  # after an image without full_check
  systemPartition = (3045143 - 8712 + 1) * 4096;
  bootPartition = 64 * 1024 * 1024; # 67108864 bytes (64 MiB)
in
runCommand "agnos-manifest"
  {
    nativeBuildInputs = [
      python3
      xz
    ];
    stock = builtins.toJSON stock;
    passAsFile = [ "stock" ];
    passthru = {
      inherit
        version
        baseUrl
        system-img
        boot-img
        ;
    };
  }
  ''
    mkdir -p $out
    raw_size=$(stat -c %s ${system-img})
    if [ $((raw_size + 64)) -gt ${toString systemPartition} ]; then
      echo "system image ($raw_size bytes) does not fit system_<slot> (${toString systemPartition} bytes)" >&2
      exit 1
    fi
    boot_size=$(stat -c %s ${boot-img})
    if [ "$boot_size" -gt ${toString bootPartition} ]; then
      echo "boot image ($boot_size bytes) does not fit boot_<slot> (${toString bootPartition} bytes)" >&2
      exit 1
    fi
    python3 ${./sparse.py} ${system-img} system.simg
    sys_hash=$(sha256sum system.simg | cut -d' ' -f1)
    sys_raw=$(sha256sum ${system-img} | cut -d' ' -f1)
    boot_hash=$(sha256sum ${boot-img} | cut -d' ' -f1)
    xz -T0 -c system.simg > $out/system-$sys_raw.img.xz
    xz -T0 -c ${boot-img} > $out/boot-$boot_hash.img.xz
    echo -n ${lib.escapeShellArg version} > $out/VERSION

    python3 - "$stockPath" > $out/agnos.json <<EOF
    import json, sys
    base = ${builtins.toJSON baseUrl}
    manifest = json.load(open(sys.argv[1]))
    manifest.append({"name": "boot", "url": f"{base}/boot-$boot_hash.img.xz", "hash": "$boot_hash",
                     "hash_raw": "$boot_hash", "size": $boot_size, "sparse": False,
                     "full_check": True, "has_ab": True})
    manifest.append({"name": "system", "url": f"{base}/system-$sys_raw.img.xz", "hash": "$sys_hash",
                     "hash_raw": "$sys_raw", "size": $raw_size, "sparse": True, "full_check": False,
                     "has_ab": True})
    print(json.dumps(manifest, indent=2))
    EOF
  ''
