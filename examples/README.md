# Examples

This directory contains real-world, personal end-to-end configurations kept in-tree as working reference examples. None of the personal constants here (usernames, SSH keys, Tailscale IPs, dashcam SSIDs, private binary caches, or vehicle-specific diagnostic scripts) are hardcoded as defaults in the core `nixpilot` NixOS modules or `scripts/`.

## Included Examples

| Example | Hardware / Vehicle | Flake Outputs |
|---|---|---|
| [`examples/ascent-2023/`](ascent-2023/) | comma four (`mici`) on a 2023 Subaru Ascent (Global Gen2, EyeSight angle LKAS), Linux 7.3 `agnos-mainline` specialisations (`e2e-rt` / `e2e-rust` / `e2e-stock` with Jetlink iOS offload), offline Southern California `mapd`, `subarulink`, Tailscale, and remote `tribuchet` QCOM builder | `packages.x86_64-linux.*-example-ascent-2023`, `apps.x86_64-linux.*-example-ascent-2023` |
| [`examples/orin-nx-starlink/`](orin-nx-starlink/) | NVIDIA Jetson Orin NX on Seeed reComputer Robotics J4012 carrier board, Subaru Starlink 994×1080 portrait Phosh touchscreen UI, AAP 1.7 USB-C sender + Wireless/USB Android Auto + CarlinKit CarPlay + Waydroid + VIOFO A229 Plus Wi-Fi dashcam | `nixosConfigurations.example-orin-nx-aa`, `nixosConfigurations.example-orin-nx-aa-installer`, `packages.x86_64-linux.example-flash-orin-nx-aa`, `packages.x86_64-linux.example-orin-nx-aa-installer-iso` |

## Building Your Own Configuration

Start from the starter flake template instead of editing `examples/` directly:

```bash
nix flake init -t github:Princemachiavelli/nixpilot
```

Then import `nixpilot.nixosModules.default` (for comma devices) or `nixpilot.nixosModules.orin-nx` (for Jetson Orin NX) and configure your own user, SSH keys, vehicle, and features via `nixpilot.*` options.
