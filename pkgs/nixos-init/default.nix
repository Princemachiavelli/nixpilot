# nixos-init of nixpkgs with an entry point for PID 1 without an initrd (os/modules/hardware/init.nix).
# Use it only for $toplevel/init: the live switch of nixpkgs still needs the stock package.
{ nixos-init, rustPlatform }:
nixos-init.overrideAttrs {
  pname = "nixos-init-direct";
  patches = [
    ./etc-overlay.patch
    ./fixes.patch
    ./direct-init.patch
    ./early-mounts.patch
  ];
  cargoDeps = rustPlatform.importCargoLock { lockFile = ./Cargo.lock; };
  binaries = [ "init" ];
}
