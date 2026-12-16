# Tree-wide formatting and linting via treefmt-nix (provides `nix fmt` and `checks.treefmt`).
{ inputs, ... }:
{
  imports = [ inputs.treefmt-nix.flakeModule ];

  perSystem.treefmt = import ../treefmt.nix;
}
