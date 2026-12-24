# Reusable mainline Linux systemd service sandboxing helper.
# Returns `{}` when `enable = false` (e.g. legacy AGNOS 4.9 kernels where systemd 5.x+ directives fail).
{ lib }:
{
  mkMainlineSandbox =
    {
      enable ? true,
      noNewPrivileges ? true,
      protectSystem ? "strict",
      rwPaths ? [ ],
      inaccessiblePaths ? [ ],
      protectHome ? true,
      privateTmp ? true,
      privateDevices ? false,
      privateNetwork ? false,
      protectClock ? true,
      protectHostname ? true,
      protectKernelLogs ? true,
      protectKernelTunables ? true,
      protectKernelModules ? true,
      protectControlGroups ? true,
      restrictNamespaces ? true,
      restrictRealtime ? true,
      restrictSUIDSGID ? true,
      lockPersonality ? true,
      memoryDenyWriteExecute ? false,
      systemCallArchitectures ? "native",
      systemCallFilter ? [ ],
      caps ? "",
      ambientCaps ? [ ],
      addressFamilies ? [ ],
    }:
    lib.optionalAttrs enable (
      {
        ProtectHome = protectHome;
        ProtectClock = protectClock;
        ProtectHostname = protectHostname;
        ProtectKernelLogs = protectKernelLogs;
        ProtectKernelTunables = protectKernelTunables;
        ProtectKernelModules = protectKernelModules;
        ProtectControlGroups = protectControlGroups;
        RestrictNamespaces = restrictNamespaces;
        RestrictRealtime = restrictRealtime;
        RestrictSUIDSGID = restrictSUIDSGID;
        LockPersonality = lockPersonality;
      }
      // lib.optionalAttrs noNewPrivileges {
        NoNewPrivileges = true;
      }
      // lib.optionalAttrs (protectSystem != null && protectSystem != false) {
        ProtectSystem = protectSystem;
      }
      // lib.optionalAttrs (rwPaths != [ ]) {
        ReadWritePaths = rwPaths;
      }
      // lib.optionalAttrs (inaccessiblePaths != [ ]) {
        InaccessiblePaths = inaccessiblePaths;
      }
      // lib.optionalAttrs (privateTmp != null) {
        PrivateTmp = privateTmp;
      }
      // lib.optionalAttrs privateDevices {
        PrivateDevices = true;
      }
      // lib.optionalAttrs privateNetwork {
        PrivateNetwork = true;
      }
      // lib.optionalAttrs memoryDenyWriteExecute {
        MemoryDenyWriteExecute = true;
      }
      // lib.optionalAttrs (systemCallArchitectures != null && systemCallArchitectures != "") {
        SystemCallArchitectures = systemCallArchitectures;
      }
      // lib.optionalAttrs (systemCallFilter != [ ]) {
        SystemCallFilter = systemCallFilter;
      }
      // lib.optionalAttrs (caps != null) {
        CapabilityBoundingSet = caps;
      }
      // lib.optionalAttrs (ambientCaps != [ ]) {
        AmbientCapabilities = ambientCaps;
      }
      // lib.optionalAttrs (addressFamilies != [ ]) {
        RestrictAddressFamilies = addressFamilies;
      }
    );
}
