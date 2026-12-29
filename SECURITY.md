# Security & Safety Policy

## Safety-Critical ADAS Bugs

If you find a bug affecting Panda C safety (`opendbc/safety/`), STM32H7 firmware signing/flashing, vehicle control limits, or unintended actuation:

1. **Do not drive with the affected build.**
2. Open a GitHub issue (or contact the maintainers privately for exploitable remote vulnerabilities) with the flake revision, patchset/profile name, vehicle platform, and reproduction steps or route segment.

## Current Device Security & Trust Model

Users deploying Native NixOS images should be aware of the current on-device privilege model:

- **Shared UID 1000 (`comma`):** Both `comma.service` (openpilot) and interactive SSH sessions currently run as UID 1000 (`comma`) so `/dev/shm/msgq_*` and `/data` remain compatible with stock AGNOS scripts.
- **Passwordless `sudo`:** `users.users.comma` is in `wheel` with `security.sudo.wheelNeedsPassword = false` (matching stock AGNOS) and SSH password login is disabled (`PasswordAuthentication = false`); access is controlled by `nixpilot.sshKeys` and `/data/params/d/GithubSshKeys`.
- **Firewall:** `networking.firewall.enable` defaults to `false` on comma devices (stock AGNOS `iptables` rules are not ported yet). Optional services such as `nixpilot.navBridge` bind without built-in authentication — only enable them on trusted local/Tailscale networks.
- **Bad boots:** With `nixpilot.uefiBoot`, a new generation has 3 tries. It is marked good only after `comma.service` stays active. With ABL, only the slot is marked good, and there is no fallback between NixOS generations.

Hardening items (eliminating `sudo` in helper services, separating the SSH admin user from the openpilot service user, and enabling a default firewall) are tracked in [`TODO.md`](TODO.md).
