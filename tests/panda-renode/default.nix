# The panda firmware of the patchset (panda-fw) on an emulated STM32H725 (Renode), tested through the patchset's
# panda library (test.py): the bootstub checks the signature and starts the app, which detects a cuatro (comma 4)
# and runs its self-tests; the host link is the panda's USB device over Renode's USB/IP server (127.0.0.1 in the
# sandbox, usbip.py is the client); the three FDCANs are on one emulated CAN bus.
#
# Renode with fixes (overlays/patches/renode-fixes.patch). Models that the firmware needs and Renode does not have:
# panda.repl, panda-replace.repl, panda.resc. Faults that the emulation causes (test.py ALLOWED_FAULTS):
# - REGISTER_DIVERGENT: Renode's models (RCC, GPIO, timers, DMA, RAMECC, SAI) do not keep all the bits that the
#   firmware writes, and the register check reads them back
# - CLOCK: no LSI input capture on TIM16
{
  runCommand,
  renode,
  python312,
  util-linux,
  pandaFw,
  pandaSrc,
  opendbcSrc,
  name,
}:
let
  python = python312.withPackages (ps: [
    ps.pycapnp
    ps.libusb1
    ps.numpy
  ]);
in
runCommand "panda-renode-test-${name}"
  {
    nativeBuildInputs = [
      renode
      python
      util-linux
    ];
  }
  ''
    export HOME=$TMPDIR
    substitute ${./panda.resc} panda.resc --subst-var-by fw ${pandaFw} --subst-var-by dir ${./.}
    # the Renode console reads stdin, it stops at its end; its own process group, to stop it with its children
    setsid bash -c "sleep infinity | renode --disable-gui --console -e 'include @$PWD/panda.resc'" > renode.log 2>&1 &
    renode=$!
    mkdir lib && ln -s ${pandaSrc} lib/panda
    status=0
    PYTHONPATH=$PWD/lib:${opendbcSrc}:${./.} timeout 900 python3 -u ${./test.py} ${pandaFw} 2>&1 | tee test.log || status=$?
    kill -- -$renode 2>/dev/null || true; sleep 2; kill -9 -- -$renode 2>/dev/null || true
    if [ $status != 0 ] || grep -q "^FAIL" test.log; then
      echo "== Renode log (end)"; sed 's/\x1b\[[0-9;]*m//g' renode.log | grep -v WARNING | tail -50
      exit 1
    fi
    mkdir $out
    cp renode.log test.log $out/
  ''
