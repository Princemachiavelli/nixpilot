# Segments of openpilot's demo route (tools/replay/replay.h DEMO_ROUTE) from the public openpilotci bucket
# (tools/lib/openpilotci.py; fixed URLs, the comma API URLs are signed and expire), in the layout of
# `replay --data_dir`: <dir>/<route timestamp>--<segment>/<file>.
{
  lib,
  fetchurl,
  linkFarm,
}:
let
  dongle = "5beb9b58bd12b691";
  timestamp = "0000010a--a51155e496";
  hashes = {
    "2" = {
      "rlog.zst" = "sha256-9+o+1lOSvRI05wEXo4NxPp5MLtm40Lwz+ey2xB6uvKI=";
      "fcamera.hevc" = "sha256-LjGTIg7+dj9J/ccUFJFjNiiFzopUYTRPfPbbkHThIs0=";
      "ecamera.hevc" = "sha256-rhvFIdlwjf4ALkAINiKnJbiffKgpbGsnelzPZjdCc6o=";
      "dcamera.hevc" = "sha256-7zEnCZENYsYeHFFDxw+H/Z/lqk5NzuDDRm+RfhojSa0=";
    };
    "3" = {
      "rlog.zst" = "sha256-WYSHbDcAYagY2sVXIEkGrXZlrvdW59J1kk3ADI5FIis=";
      "fcamera.hevc" = "sha256-keb5BSLnLfFHqzI/nsnSqIq1ZgwTXctSu3hVdYulzR8=";
      "ecamera.hevc" = "sha256-H+HObUqATtCIYF0mRChDS4dyo4B962ZD/2jxFgEU4z4=";
      "dcamera.hevc" = "sha256-c9VBhuRHOsoHiNPp2Z0Xg/+Q5OO9rfs99U8p0SPqskk=";
    };
  };
in
(linkFarm "openpilot-demo-route" (
  lib.concatLists (
    lib.mapAttrsToList (
      seg: files:
      lib.mapAttrsToList (file: hash: {
        name = "${timestamp}--${seg}/${file}";
        path = fetchurl {
          name = "demo-${seg}-${file}";
          url = "https://commadataci.blob.core.windows.net/openpilotci/${dongle}/${timestamp}/${seg}/${file}";
          inherit hash;
        };
      }) files
    ) hashes
  )
)).overrideAttrs
  { passthru.route = "${dongle}|${timestamp}"; }
