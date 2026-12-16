# Two AGNOS releases side by side (reference.nix of each), for example comma's and a fork's: the agnos.json
# entries, VERSION, the boot image (kernel version, command line), the files of the system image, the enabled
# units and the Python packages of the venv. Markdown in $out.
{
  runCommand,
  python3,
  binutils,
  a,
  b,
}:
runCommand "agnos-reference-diff.md"
  {
    nativeBuildInputs = [
      python3
      binutils
    ];
  }
  ''
    for r in a:${a} b:${b}; do
      n=''${r%%:*}; d=''${r#*:}
      # the version string of the kernel in boot.img (gzip or plain Image)
      (zcat -f $d/boot-kernel 2>/dev/null || cat $d/boot-kernel) | strings | grep -m1 "^Linux version" > $n-kernel.txt || true
    done
    python3 ${./reference_diff.py} ${a} ${b} ${a.manifestFile} ${b.manifestFile} a-kernel.txt b-kernel.txt > $out
  ''
