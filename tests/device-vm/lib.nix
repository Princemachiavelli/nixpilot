# Shared helpers for aarch64 QEMU/KVM device VM tests (boot.nix, stock-install.nix, ab-update.nix, baseline/default.nix).
{ lib }:
{
  # Build a GPT disk image with the partitions mounted by AGNOS's boot.sh:
  # userdata, cache (64 MiB), persist (64 MiB), dsp_a (64 MiB), modem_a (64 MiB).
  mkDataDiskScript =
    {
      userdataSizeExpr,
      userdataDir ? null,
      output ? "data.img",
      sparse ? true,
    }:
    ''
      _userdata_mb=$(( ${userdataSizeExpr} ))
      mkfs.ext4 -q -E root_owner=1000:1000 ${
        lib.optionalString (userdataDir != null) "-d ${userdataDir}"
      } userdata.img ''${_userdata_mb}M
      for p in cache persist dsp_a modem_a; do mkfs.ext4 -q $p.img 64M; done

      truncate -s $(( _userdata_mb + 4 * 64 + 4 ))M ${output}
      sfdisk -q ${output} <<EOT
      label: gpt
      start=1MiB, size=''${_userdata_mb}MiB, name=userdata
      size=64MiB, name=cache
      size=64MiB, name=persist
      size=64MiB, name=dsp_a
      size=64MiB, name=modem_a
      EOT
      _start=1
      for p in userdata:$_userdata_mb cache:64 persist:64 dsp_a:64 modem_a:64; do
        dd if=''${p%%:*}.img of=${output} bs=1M seek=$_start conv=notrunc${lib.optionalString sparse ",sparse"} status=none
        _start=$(( _start + ''${p##*:} ))
      done
    '';

  # Run a qemu-system-aarch64 command in the background and monitor its serial log,
  # stopping immediately on kernel panic / PID 1 freeze or when timeoutSec elapses.
  runQemuFailFast =
    {
      qemuCmd,
      logFile ? "console.log",
      timeoutSec ? 1500,
      pollIntervalSec ? 5,
      streamOutput ? true,
    }:
    let
      maxIters = builtins.div (timeoutSec + pollIntervalSec - 1) pollIntervalSec;
      # Avoid lib.strings.trim (uses builtins.match, which strips Nix string context from
      # ${kernel} and ${systemImg} and causes missing /nix/store inputs in sandboxed builds).
    in
    ''
      : > ${logFile}
      (
      ${qemuCmd}
      ) < /dev/null > ${logFile} 2>&1 &
      _qemu_pid=$!
      ${lib.optionalString streamOutput ''
        tail -f --pid=$_qemu_pid ${logFile} &
        _tail_pid=$!
      ''}
      for _i in $(seq ${toString maxIters}); do
        kill -0 $_qemu_pid 2>/dev/null || break
        if grep -aqE "Freezing execution|Kernel panic" ${logFile}; then
          echo "fail fast: PID 1 or the kernel stopped (${logFile})" >&2
          break
        fi
        [ "$_i" = "${toString maxIters}" ] && echo "fail fast: no poweroff after ${toString timeoutSec} s (${logFile})" >&2
        sleep ${toString pollIntervalSec}
      done
      if kill -0 $_qemu_pid 2>/dev/null; then
        kill $_qemu_pid 2>/dev/null || true
        sleep 1
        kill -9 $_qemu_pid 2>/dev/null || true
      fi
      wait $_qemu_pid || true
      ${lib.optionalString streamOutput ''
        wait $_tail_pid || true
      ''}
    '';
}
