# Out-of-tree Realtek RTW89 driver (morrownr/rtw89, Linux 7.3 backport for kernels 6.6+)
# providing native mac80211 USB Wi-Fi 6/6E/7 support on Linux 6.18 (including RTL8832CU /
# RTL8852CU such as BrosTrend AXE5400 0bda:c832, plus 8851BU/8852AU/8852BU/8922AU).
{
  lib,
  stdenv,
  fetchFromGitHub,
  runCommand,
  kernel,
}:
let
  rev = "f2ce66eda6277e5505d5914a8a08454440518702";
  shortRev = builtins.substring 0 8 rev;
  src = fetchFromGitHub {
    owner = "morrownr";
    repo = "rtw89";
    inherit rev;
    hash = "sha256-u2sJ/1tvDM6MloulU7l3w9eLCc2GZqOBebI7/eQbeC8=";
  };

  # Strip `O=...` from kernel.makeFlags so kbuild uses KDIR's build output cleanly.
  kernelMakeFlags = lib.filter (flag: !(lib.hasPrefix "O=" flag)) kernel.makeFlags;

  firmware =
    runCommand "rtw89-oot-firmware-7.3-${shortRev}"
      {
        meta = {
          description = "Realtek RTW89 firmware bundled with morrownr/rtw89 (${shortRev})";
          license = lib.licenses.unfreeRedistributableFirmware;
          priority = 5;
        };
      }
      ''
        mkdir -p $out/lib/firmware/rtw89
        cp -a ${src}/firmware/*.bin $out/lib/firmware/rtw89/
      '';
in
stdenv.mkDerivation {
  __structuredAttrs = true;
  pname = "rtw89-oot";
  version = "7.3-unstable-${shortRev}-${kernel.version}";
  inherit src;

  nativeBuildInputs = kernel.moduleBuildDependencies;

  postPatch = ''
    substituteInPlace Makefile \
      --replace-fail '$(shell git --git-dir=$(src)/.git rev-parse HEAD)' '${shortRev}'

    # Fix USB AP mode (RTL8852CU / RTL8832CU) stalling on WPA2 4-way handshake:
    # rtw89 USB enables C2H TX reports (tx_rpt_enabled) for IEEE80211_TX_CTL_REQ_TX_STATUS
    # frames, holding ASSOC_RESP and EAPOL skbs in tx_rpt->skbs[] waiting for firmware
    # C2H_FUNC_TX_REPORT messages that never arrive in AP mode (and ACQ_RPT_EN isn't
    # enabled for data/EAPOL frames). Limit C2H TX report tracking to internal tx_wait
    # nullfunc frames so mac80211/hostapd receives immediate USB URB TX status instead.
    substituteInPlace core.c \
      --replace-fail 'if (info->flags & IEEE80211_TX_CTL_REQ_TX_STATUS || tx_req->with_wait)' \
                     'if (tx_req->with_wait)'
    substituteInPlace mac.h \
      --replace-fail $'\tstruct ieee80211_tx_info *info = IEEE80211_SKB_CB(skb);\n\n\treturn rtw89_core_is_tx_wait(rtwdev, skb_data) ||\n\t       (info->flags & IEEE80211_TX_CTL_REQ_TX_STATUS);' \
                     $'\treturn rtw89_core_is_tx_wait(rtwdev, skb_data);'
  '';

  makeFlags = kernelMakeFlags ++ [
    "-C"
    "${kernel.dev}/lib/modules/${kernel.modDirVersion}/build"
    "M=$(PWD)"
    "INSTALL_MOD_PATH=$(out)"
    "INSTALL_MOD_DIR=extra/rtw89"
  ];

  buildFlags = [ "modules" ];
  installTargets = [ "modules_install" ];
  enableParallelBuilding = true;

  passthru = {
    inherit firmware;
  };

  meta = {
    description = "Out-of-tree Realtek RTW89 USB/PCIe Wi-Fi 6/6E/7 driver (morrownr/rtw89 7.3 backport)";
    homepage = "https://github.com/morrownr/rtw89";
    license = with lib.licenses; [
      gpl2Only
      bsd3
    ];
    platforms = lib.platforms.linux;
  };
}
