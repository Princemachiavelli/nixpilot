# Ad-hoc/reference overlay exposing the nixpilot package scope under `pkgs.nixpilot`
# without modifying any top-level nixpkgs packages. Nixpilot's own modules, stacks,
# and NixOS images consume `pkgs/scope.nix` directly (`nixpkgs.overlays = [ ]`).
inputs:
let
  mkNixpilotPkgs = import ../pkgs/scope.nix inputs;
in
final: _prev: {
  nixpilot = mkNixpilotPkgs final;
}
