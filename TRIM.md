# Closure Trimming Plan (Native NixOS Comma Four)

Baseline measured on `os-toplevel-with-models-ascent-2023` at commit `f1433f5` (4 bundled profiles across 2 kernels: AGNOS 4.9 `base`/`sng`/`long` + Linux 7.3.7 `mainline-pix`):

- **Combined closure:** `5.46 GiB` (904 store paths)
- **Individual closures:** `base`/`sng`/`long` = `3.93 GiB`, `mainline-pix` = `3.82 GiB`, shared across all 4 = `2.30 GiB`
- **Already deduplicated:** `agnos-boot.img` (`42.0 MiB`, shared by `base`/`sng`/`long`), `agnos-mainline-mici-boot.img` (`30.4 MiB`), `openpilot-qcom-models` (`91.5 MiB`, shared by all 4), `nixpilot-osm-data-southern-california` (`164.5 MiB`, shared by all 4), `sng` → `long` delta (`+12.8 MiB`).

## Target Savings (~2.5–2.7 GiB total → `~2.8–3.0 GiB` combined)

### 1. Strip `linux-4.9.103-agnos` module `source`/`build` symlink (~860 MiB)

- **Root cause:** `linux-4.9.103-agnos-modules` contains `/lib/modules/4.9.103/source -> /nix/store/...-linux-4.9.103-agnos-dev/lib/modules/4.9.103/source`.
- **Leaked closure:** `linux-4.9.103-agnos-dev` (`436.7 MiB`), host `aarch64-unknown-linux-gnu-gcc` (`286.5 MiB`), host `perl` (`55.2 MiB`), host `binutils` (`40.5 MiB`), host `python3-minimal` (`27.3 MiB`).
- **Fix:** Remove `$modules/lib/modules/*/source` and `$modules/lib/modules/*/build` in `overlays/kernels/agnos.nix` (and check `agnos-mainline` / `vamos` modules for any `-dev` symlink leaks). Add a `disallowedReferences` / size guard so host compilers can never leak into the device kernel closure.

### 2. Freedreno-only Mesa without LLVM for mainline (~760 MiB)

- **Root cause:** Default nixpkgs `mesa` (`265.9 MiB`) enables `llvmpipe` and desktop Gallium/Vulkan drivers, pulling `llvm-21.1.8-lib` (`533.8 MiB`) and `python3-3.14.10`.
- **Hardware need:** SDM845 Adreno 630 uses `freedreno` (`ir3` compiler, zero LLVM dependency) for GLES 3.1 / EGL / GBM (`camerad` `gpu_isp`, `raylib` UI).
- **Fix:** Provide a slim `mesaFreedreno` override in `overlays/packages.nix` (`galliumDrivers = [ "freedreno" ]`, `vulkanDrivers = [ "freedreno" ]` or `[ ]` if Vulkan is unused, `enableLLVM = false`, no `vulkanLayers` Python scripts) and use it for `hardware.graphics.package` on mainline kernels (`os/modules/hardware.nix`) and `openpilot/build.nix`.

### 3. Strip panda `.elf` / `.o` debug objects from `openpilot-device` (~368 MiB)

- **Root cause:** DWARF `-g` debug sections in `panda/board/obj/*/*.elf` and `panda/board/**/obj/*.o` embed `/nix/store/...-arm-none-eabi-gcc` paths, dragging `arm-none-eabi-gcc-16.2.0` (`223.5 MiB`) and `arm-none-eabi-nolibc-gcc-16.2.0` (`144.8 MiB`) into every device closure.
- **Runtime need:** `pandad` only flashes the signed `.bin` images (`panda_h7.bin.signed`, `bootstub.panda_h7.bin`, `body_h7.bin.signed`, `bootstub.body_h7.bin`).
- **Fix:** Remove `panda/board/obj/*/*.elf` and intermediate `panda/board/**/board/obj/*.o` in `openpilot/build.nix` (and `disallowedReferences` on `gcc-arm-embedded`), plus audit other `.o` build leftovers in `openpilot-device` (keeping `camera-backend-*` checks working via symbol/readelf checks or keeping only what checks need).

### 4. Remove prebuilt Ubuntu `agnos-apps` from Native NixOS userspace (~246 MiB)

- **Confirmed unused:** `os/agnos/comma-userspace.nix` copies `agnos-apps/` (`123 MiB` of unpatched Ubuntu `setup`, `reset`, `updater` binaries) into **both** `agnos-comma-userspace` and `agnos-comma-userspace-mainline` (`246 MiB` total). Native NixOS launches openpilot directly from `/nix/store` (`nixpilot-launch`), never patches or executes `agnos-apps`, and disables AGNOS OTA updates.
- **Fix:** Omit `agnos-apps` (and broken symlinks `setup`/`reset`/`updater`) from `os/agnos/comma-userspace.nix` (keeping `os/agnos/compare.py` updated if it inspects them). Each userspace derivation shrinks from `123 MiB` to `~600 KiB`.

### 5. Disable Nix flake registry and channels on device (211 MiB)

- **Root cause:** `/etc/nix/registry.json` pins the entire `nixpkgs` source tree (`211.0 MiB`) into the device closure.
- **Fix:** Set `nix.registry = lib.mkForce { };` and `nix.channel.enable = false;` in `os/modules/comma-system.nix` (or `hardware.nix`).

### 6. Eliminate duplicate Python (target single Python 3.14 if compatible, else drop 3.14 consumers) (~141–200 MiB)

- **Current state:** Device closure carries both `python3-3.12.16` (`130.5 MiB`, openpilot runtime) and `python3-3.14.10` (`140.8 MiB`), plus `perl-5.42.3` (`61.5 MiB`).
- **Direct referrers of `python3-3.14.10`:** only `git` and `mesa`!
- **Plan:**
  1. First replace `pkgs.git` with `pkgs.gitMinimal` in `os/modules/comma-system.nix` (drops both `python3-3.14.10` and `perl` from git) and drop Python scripts from slim `mesa`.
  2. Test moving openpilot + `opendbc` (`pycapnp`) from `python312` to nixpkgs default `python3` (3.14) — only keep an explicit `python312` pin if `pycapnp` or an upstream openpilot dependency genuinely fails on 3.14.

### 7. Secondary trims (audit after Steps 1–6)

- Deduplicate shared static/LFS assets between 4.9 `openpilot-device` and 7.3.7 `openpilot-device` (e.g., ONNX models, UI assets, fonts, icons — ~150+ MiB).
- Audit `vim` (`43.8 MiB`) → `vim-minimal` or `nano`, `gnupg` (`13.7 MiB`), and duplicate `hwdb.bin` (`13.2 MiB` × 2, expected across systemd 258 vs 262).

## Execution Status

- [x] **1. Strip `linux-4.9.103-agnos` `source`/`build` symlinks** (`overlays/kernels/agnos.nix`) — dropped `linux-4.9-dev` + host gcc/binutils/perl/python (`~860 MiB`).
- [x] **2. Freedreno-only `mesa-freedreno` without LLVM** (`overlays/packages.nix`, `os/modules/hardware.nix`) — dropped `llvm-21.1.8-lib` + desktop drivers + Python layer scripts (`~760 MiB`; `mesa-freedreno` closure is `92.9 MiB`).
- [x] **3. Strip panda `.o`/`.elf` debug refs to `arm-none-eabi-gcc`** (`openpilot/build.nix`, `openpilot/stack.nix`, `overlays/packages.nix`) — dropped `arm-none-eabi-gcc` + `nolibc` (`~400 MiB`); `panda-renode-test-ascent-2023-sng` still passes.
- [x] **4. Remove unused prebuilt Ubuntu `agnos-apps`** (`os/agnos/comma-userspace.nix`) — dropped `~246 MiB` across 4.9 and mainline userspaces.
- [x] **5. Disable `nix.registry` and `nix.channel.enable`** (`os/modules/comma-system.nix`) — dropped `211 MiB` nixpkgs source tarball.
- [x] **6. Eliminate duplicate Python 3.14** (`git` → `gitMinimal` + `mesa-freedreno`) — zero `python3-3.14` in closure; `python312` remains explicitly required by upstream `pycapnp 2.1.0` + `qcom-models`.
- [x] **Enable `strictDeps = true`** across all custom derivations in `pkgs/`, `os/`, `openpilot/`, and `overlays/kernels/` without rebuilding upstream `stdenv`.

**Measured result (`os-toplevel-with-models-ascent-2023`, all 4 profiles across 4.9 + 7.3.7):** **`5.46 GiB` → `2.8 GiB` (-49%)**, zero LLVM / Python 3.14 / `arm-none-eabi-gcc` / `linux-4.9-dev` / `agnos-apps` / `nixpkgs` source remaining.

## Next

1. Finish live comma four verification (live specialisation switch, 7.3.7 reboot test, simulated failed-boot slot-`_a` rollback).
2. Redeploy trimmed `2.8 GiB` closure to comma four and prune dead `/nix/store` paths on `/dev/root`.
3. Optional Item 7: deduplicate shared static/LFS assets between 4.9 and 7.3.7 `openpilot-device` trees.
