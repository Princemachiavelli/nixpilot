# Older / Linux-4.9-compatible systemd packages for the NixOS image on the AGNOS 4.9 kernel.
# systemd 258 removed cgroup v1 and requires Linux 5.4+; 260+ requires 5.10+.
{ nixpkgs-systemd257, nixpkgs-systemd258 }:
final: prev:
let
  inherit (prev) lib;

  olderSystemd =
    src: extraPatches:
    final.callPackage "${src}/pkgs/os-specific/linux/systemd" {
      stdenv = final.stdenv // {
        mkDerivation =
          f:
          final.stdenv.mkDerivation (
            fa:
            let
              a = if lib.isFunction f then f fa else f;
            in
            a
            // {
              # separateDebugInfo off: current stdenv needs __structuredAttrs with it and the reference limits
              # (overrideAttrs is too late, the check runs on the first evaluation); the image has no debug outputs.
              separateDebugInfo = false;
              # the current kernel headers define EFSBADCRC and EFSCORRUPTED as aliases: the errno table of 257 sets
              # the entry twice (same value)
              env = (a.env or { }) // {
                NIX_CFLAGS_COMPILE = toString [
                  (a.env.NIX_CFLAGS_COMPILE or "")
                  "-Wno-error=override-init"
                ];
              };
              # the man pages of 257 do not build with the current lxml; the image has no documentation. The man output
              # stays (NixOS refers to it), empty.
              mesonFlags = map (f: if f == "-Dman=enabled" then "-Dman=disabled" else f) a.mesonFlags;
              # The user units that current NixOS lists (nixos/modules/system/boot/systemd/user.nix) and 257 does not
              # have (258 and newer; that list has no option to skip units): inert units with a false condition.
              postInstall = (a.postInstall or "") + ''
                mkdir -p $man/share/man
                user=$out/example/systemd/user
                mkdir -p $user/portable $user/sockets.target.wants
                # upstreamSystemWants of nixos/modules/system/boot/systemd.nix (no option to skip it)
                sys=$out/example/systemd/system
                mkdir -p $sys/factory-reset.target.wants
                # systemd 262+ coredump units referenced by NixOS coredump.nix (not present in 257/258)
                for u in systemd-coredump-register.service systemd-coredumpd.service; do
                  [ -e "$sys/$u" ] || printf '[Unit]\nDescription=%s (not in older systemd)\nConditionPathExists=/older-systemd-has-no-%s\n' "$u" "$u" > "$sys/$u"
                done
                for u in systemd-ask-password@.service systemd-ask-password.socket systemd-journalctl@.service \
                    systemd-journalctl.socket dbus-org.freedesktop.import1.service systemd-importd.service \
                    systemd-importd.socket machine.slice machines.target dbus-org.freedesktop.machine1.service \
                    systemd-machined.service systemd-machined.socket systemd-nspawn@.service \
                    dbus-org.freedesktop.portable1.service systemd-portabled.service systemd-storage-fs@.service \
                    systemd-storage-fs.socket systemd-vmspawn@.service; do
                  [ -e "$user/$u" ] || printf '[Unit]\nDescription=%s (not in systemd 257)\nConditionPathExists=/systemd-257-has-no-%s\n' "$u" "$u" > "$user/$u"
                done
              '';
              # current NixOS modules read more feature flags (withLogind, ...) from the package than 257 exports: the
              # flags of the current systemd package (the same defaults), then those of 257
              passthru =
                lib.filterAttrs (n: v: lib.hasPrefix "with" n && lib.isBool v) prev.systemd.passthru
                // (a.passthru or { });
            }
            // lib.optionalAttrs (extraPatches != [ ]) { patches = (a.patches or [ ]) ++ extraPatches; }
            # 258: no bash in the closure (a size rule of nixpkgs). The gnupg of current nixpkgs refers to bash; the
            # image has bash
            // lib.optionalAttrs (a ? disallowedRequisites) { disallowedRequisites = [ ]; }
          );
      };
    };
in
{
  systemd257 = olderSystemd nixpkgs-systemd257 [ ];

  # 258 with the pidfd, statx, posix_spawn, uevent UUID, sd-event child, and SO_BINDTODEVICE fallbacks for 4.9.
  systemd258 = olderSystemd nixpkgs-systemd258 [
    ./patches/systemd258-pidfd-fallback.patch
    ./patches/systemd258-statx-fallback.patch
    ./patches/systemd258-spawn-fallback.patch
    ./patches/systemd258-uevent-uuid-fallback.patch
    ./patches/systemd258-sd-event-child-fallback.patch
    ./patches/systemd258-bindtoifindex-fallback.patch
  ];
}
