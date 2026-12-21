# nixpilot Starter Flake

Minimal downstream flake consuming `nixpilot` as an input.

## Usage

1. Edit `flake.nix` to set your `device` (`mici` or `tizi`), `patchset` (`upstream`, `sunnypilot`, `starpilot`, `mainline-pix`, etc.), SSH public key, and optional `nixpilot.*` modules (`params`, `mapd`, `tailscale`, `blendful`, `profiles`).
2. Build the NixOS system toplevel:

```bash
nix build .#toplevel
```

3. For a full multi-profile vehicle example (including custom `opendbc` patches, offline `mapd` tiles, and Jetson Orin NX companion hardware), see `examples/` in the upstream `nixpilot` repository.
