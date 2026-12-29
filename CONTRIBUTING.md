# Contributing to nixpilot

Contributions are welcome — especially new vehicle modules, orthogonal feature patchsets, hardware bring-up fixes, and upstreaming workarounds listed in [`UPSTREAM.md`](UPSTREAM.md).

## Development Environment

```bash
nix develop
```

Provides Python 3.12 with openpilot/opendbc dependencies, `treefmt`, `scons`, `arm-none-eabi-gcc`, `cppcheck`, `gcovr`, `ruff`, `git-lfs`, and `uv`.

## Formatting & Checks

Run before opening a pull request:

```bash
# Format Nix, Shell, Python, and Markdown files
nix fmt

# Run fast local verification checks
nix build --no-link \
  .#checks.x86_64-linux.treefmt \
  .#checks.x86_64-linux.vehicle-multi-brand-eval \
  .#checks.x86_64-linux.opendbc-safety-tests-upstream \
  .#checks.x86_64-linux.opendbc-misra-upstream \
  .#checks.x86_64-linux.panda-fw-upstream
```

## Adding a Vehicle Module

1. Copy [`patchsets/vehicles/toyota-rav4-2023/default.nix`](patchsets/vehicles/toyota-rav4-2023/default.nix) (zero-patch upstream car) or [`patchsets/vehicles/ascent-2023/default.nix`](patchsets/vehicles/ascent-2023/default.nix) (custom car port) to `patchsets/vehicles/<your-car>/default.nix`.
2. Register it in [`patchsets/vehicles/default.nix`](patchsets/vehicles/default.nix) and verify invariants via `nix build .#checks.x86_64-linux.vehicle-multi-brand-eval`.
3. Keep personal settings (SSH keys, private caches, offline map regions, Wi-Fi SSIDs) out of `patchsets/vehicles/` and `os/modules/` — put personal host configs in your own downstream flake (see [`templates/default/`](templates/default/)) or under `examples/`.

## Adding a Feature Patchset

1. Driving features are commits in [Princemachiavelli/openpilot `nixpilot-main`](https://github.com/Princemachiavelli/openpilot/tree/nixpilot-main) (safety and car code: `nixpilot-main` of the opendbc and panda forks). Commit there, then run `scripts/sync-fork-pins`. If an OS module needs the feature, add it to `provides` in `patchsets/default.nix` and to `os/modules/capabilities.nix`.
2. Expose runtime knobs via a typed NixOS module in `os/modules/` (following [`os/modules/blendful.nix`](os/modules/blendful.nix)) rather than hardcoding constants in patches.
3. Add a focused sandboxed check in [`flake/checks.nix`](flake/checks.nix). Any change touching `opendbc/safety/` must pass UBSan 100% coverage and MISRA C:2012.
