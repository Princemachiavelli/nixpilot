# Qualcomm SDM845 XBL Findings (`comma4` / `mici`)

Reverse-engineering and live hardware bring-up notes gathered from `comma4`'s stock `xbl_a.img` (UFS LUN 1), `xbl_b.img` (UFS LUN 2), `abl_a.bin` (UFS LUN 4), and live UEFI / `systemd-boot` bring-up.

---

## 1. Boot Flow & Slot Selection

```text
PBL (ROM)
 └─► UFS Boot LUN (1 = xbl_a, 2 = xbl_b)
      └─► XBL_SC (DDR init, PMIC/RPMh, loads AOP / TZ / HYP / XBL_Core)
           └─► XBL_Core (Qualcomm EDK2 UEFI FD @ 0x9FC00000)
                └─► Loads ABL partition matching active Type GUID into 0x9FA00000 ("ABOOT FV")
                     └─► Executes FFS image with USER_INTERFACE == "LinuxLoader"
                          └─► (stock) QcomModulePkg LinuxLoader -> Android boot.img
                          └─► (nixpilot) abl-uefi-chainloader -> systemd-bootaa64.efi -> Linux EFI stub
```

### Critical Slot Selection Gotcha (Partition Type GUID vs GPT Attributes)

- **XBL locates `abl` strictly by 16-byte Partition Type GUID on `/dev/sde` (UFS LUN 4), NOT by GPT active attribute bits:**
  - Active `abl` Type GUID: `bd6928a1-4ce0-a038-4f3a-1495e3eddffb`
  - Inactive `abl` Type GUID: `4114b077-005d-4e12-ac8c-b493bda684fb`
- Changing only UFS Boot LUN (`1` ↔ `2`) and GPT `attrs` bits (`active`/`priority`) causes `xbl_b` to still load `abl_a` if `abl_a` still owns `bd6928a1-...`.
- To actually boot `abl_b`, the 16-byte Partition Type GUID must be swapped between `abl_a` and `abl_b` (with both primary and backup GPT CRCs updated).
- Note: `qbootctl -s b` fails on `comma4` because `comma4` has no `dtbo_a` partition (`Couldn't find required partition dtbo_a`).

---

## 2. ABL Container & Signature Requirements

- `comma4` is unfused (`SecurityFlag = 0xC4`, `SecBootEnableFlag = 0x1` is **not** set), **but XBL still validates MBN v5 structure and RSA-2048 self-signature / hash table**.
- Unsigned ELF images are rejected by XBL; signing with `msm8916-mainline/qtestsign` (`qtestsign.py -v5 abl`) passes XBL authentication cleanly.
- Exact ELF32/FV layout required by SDM845 XBL:
  - ELF32 (`EM_ARM`), entry `0x9FA00000`, 3 PHDRs (`NULL p_flags=0x07000000`, `NULL` MBN v5 hash/sig/cert segment, `LOAD` at `0x9FA00000`, max 2 MiB window `"ABOOT FV"`).
  - Outer FV (`block_size = 0x200`) containing a GUID-defined LZMA section (`ee4e5898-3914-4259-9d6e-dc7bd79403cf`).
  - **EDK2 LZMA header gotcha:** EDK2's `LzmaUefiDecompressGetInfo()` requires the explicit 8-byte little-endian uncompressed size at LZMA header bytes `5..13` (Python's `lzma.FORMAT_ALONE` writes `0xFFFFFFFFFFFFFFFF` by default, which XBL rejects).
  - Inner FV (`ExtHeader 046fae99-cf2e-49ed-a6a8-a1488b7e80d3`, `pad_ffs = 0x2c`, `FFS type = 0x09` Application) containing `USER_INTERFACE = "LinuxLoader"` (matching `DefaultBDSBootApp = "LinuxLoader"` in `uefiplatLA.cfg`) + AArch64 PE32 binary linked with `/align:4096 /filealign:4096 /subsystem:efi_application`.
- If `LinuxLoader` returns an error (non-`EFI_SUCCESS`), XBL falls back to printing `"Press any key to shutdown"`.

---

## 3. Extracted `uefiplatLA.cfg` Configuration (`xbl_a.img`)

`uefiplatLA.cfg` is stored uncompressed inside `xbl_a.img` (at offset `0xA8368`).

### Key `[ConfigParameters]`

- `PlatConfigFileName = "uefiplatLA.cfg"` (`OsTypeString = "LA"`, Linux/Android target)
- `DefaultBDSBootApp = "LinuxLoader"`
- `DefaultChargerApp = "QcomChargerApp"`
- `SpecialLogPartition = "LOGFS:\"` (explains why an `EFI_SIMPLE_FILE_SYSTEM_PROTOCOL` handle already exists before any ESP is mounted)
- `SecurityFlag = 0xC4`:
  - `0x04` (`CommonMbnLoadFlag`) = **ON**
  - `0x40` (`LoadSecAppFlag`) = **ON**
  - `0x80` (`LoadKeymasterFlag`) = **ON**
  - `0x01` (`SecBootEnableFlag`) = **OFF** (unfused)
  - `0x10` (`VariableServicesFlag`) = **OFF** (persistent UEFI NVRAM variables disabled — matches `boot.loader.efi.canTouchEfiVariables = false`)
- `EnableShell = 0x1`
- `EnableSecurityHoleForSplashPartition = 0x1`
- `TzAppsRegnAddr = 0x86D00000`, `TzAppsRegnSize = 0x02200000`
- `DloadCookieAddr = 0x01FD3000`, `DloadCookieValue = 0x10`
- `SharedIMEMBaseAddr = 0x146BF000`

### `[MemoryMap]` (THE CRITICAL FINDING!)

```text
# MemBase,    MemSize,    MemLabel,           BuildHob, ResourceType, Attribute,   MemoryType, CacheAttributes
0x80000000,   0x05600000, "Kernel",           AddMem,   SYS_MEM,      SYS_MEM_CAP, Reserv,     WRITE_BACK_XN
0x85F00000,   0x000C0000, "HLOS1",            AddMem,   SYS_MEM,      SYS_MEM_CAP, BsData,     WRITE_BACK_XN
0x85FE0000,   0x00020000, "AOP CMD DB",       AddMem,   SYS_MEM,      SYS_MEM_CAP, BsData,     WRITE_BACK_XN
0x86000000,   0x00200000, "SMEM",             AddMem,   MEM_RES,      UNCACHEABLE, Reserv,     UNCACHED_UNBUFFERED_XN
0x97C00000,   0x05730000, "DXE Heap",         AddMem,   SYS_MEM,      SYS_MEM_CAP, Conv,       WRITE_BACK_XN
0x9D330000,   0x000D0000, "DBI Dump",         NoHob,    MMAP_IO,      INITIALIZED, Conv,       NS_DEVICE
0x9D400000,   0x02400000, "Display Reserved", AddMem,   MEM_RES,      SYS_MEM_CAP, Reserv,     WRITE_BACK_XN
0x9F800000,   0x00200000, "FV Region",        AddMem,   SYS_MEM,      SYS_MEM_CAP, BsData,     WRITE_BACK_XN
0x9FA00000,   0x00200000, "ABOOT FV",         AddMem,   SYS_MEM,      SYS_MEM_CAP, Reserv,     WRITE_BACK_XN
0x9FC00000,   0x00300000, "UEFI FD",          AddMem,   SYS_MEM,      SYS_MEM_CAP, BsData,     WRITE_BACK
0x9FF00000,   0x0008C000, "SEC Heap",         AddMem,   SYS_MEM,      SYS_MEM_CAP, BsData,     WRITE_BACK_XN
0x9FF8C000,   0x00001000, "CPU Vectors",      AddMem,   SYS_MEM,      SYS_MEM_CAP, BsData,     WRITE_BACK
0x9FF8D000,   0x00003000, "MMU PageTables",   AddMem,   SYS_MEM,      SYS_MEM_CAP, BsData,     WRITE_BACK_XN
0x9FF90000,   0x00040000, "UEFI Stack",       AddMem,   SYS_MEM,      SYS_MEM_CAP, BsData,     WRITE_BACK_XN
0x9FFD0000,   0x00027000, "HLOS2",            AddMem,   SYS_MEM,      SYS_MEM_CAP, BsData,     WRITE_BACK_XN
0x9FFF7000,   0x00008000, "Log Buffer",       AddMem,   SYS_MEM,      SYS_MEM_CAP, RtData,     WRITE_BACK_XN
0x9FFFF000,   0x00001000, "Info Blk",         AddMem,   SYS_MEM,      SYS_MEM_CAP, RtData,     WRITE_BACK_XN
0xA0000000,   0x07800000, "MLVM",             AddMem,   SYS_MEM,      SYS_MEM_CAP, Reserv,     WRITE_BACK_XN
```

---

## 4. XBL Quirks Affecting Native UEFI / `systemd-boot` / Linux `CONFIG_EFI_STUB`

### 4.1 `FatDxe` Requires Spec-Compliant FAT16 on 128 MiB 4K-Sector UFS Partitions

- UFS LUN 0 (`/dev/sda`) has **4096-byte logical sectors**.
- `/dev/sda11` (`cache`, 128 MiB) has only `32,768` sectors (`< 65,525` clusters even at 1 sector/cluster).
- Formatting with `mkfs.vfat -F 32` emits `WARNING: Number of clusters for 32 bit FAT is less then suggested minimum` and **XBL's EDK2 `FatDxe` rejects the volume as `EFI_VOLUME_CORRUPTED`**!
- Formatting as **FAT16** (`mkfs.vfat -F 16 -S 4096 -s 1 -n ESP`) works cleanly: XBL's `FatDxe` mounts `/dev/sda11`, `abl-uefi-chainloader` loads `\EFI\systemd\systemd-bootaa64.efi`, and upstream `systemd-boot` reads/writes LFN files on it (verified live: `nixos-uefi+3.conf` → `nixos-uefi+2-1.conf`).
- Note: Stock AGNOS slot B automatically reformats `/dev/sda11` (`/cache`) back to ext4 if booted. `/dev/sda8` (`vm-system`, 128 MiB) is completely untouched by stock AGNOS if dual-booting stock AGNOS slot B is desired.

### 4.2 `WRITE_BACK_XN` (`PXN=1`) on `"DXE Heap"` & DDR Breaks Linux `CONFIG_EFI_STUB` Jump After `ExitBootServices()`

- Every memory descriptor in XBL's memory map has `XP` (`PXN=1`) set in XBL's EL1 page tables, and 2018 SDM845 XBL does not implement `EFI_MEMORY_ATTRIBUTE_PROTOCOL`.
- Furthermore, EDK2 `ArmPkg`'s `CpuSetMemoryAttributes(..., EFI_MEMORY_WB)` preserves existing `EFI_MEMORY_XP` bits instead of clearing them!
- Modern ARM64 Linux (`efi_enter_kernel()`) jumps into the relocated `Image` right after `ExitBootServices()` while XBL's EL1 MMU is still enabled → **instant `PXN` instruction abort right after `EFI stub: Exiting boot services...`**.
- **Verified Fix in ABL (`chainloader.c`):** Walk `TTBR0_EL1` directly in EL1 to clear `PXN` (bit 53), `UXN` (bit 54), and hierarchical `PXNTable`/`UXNTable` (bits 59/60) on all DDR mappings (`>= 0x80000000`), clear `SCTLR_EL1.WXN` if set, and flush with `dc cvac` + `tlbi vmalle1` — both before `systemd-boot` and via an `ExitBootServices()` wrapper (with recalculated `bs->Hdr.CRC32`) right after `ExitBootServices()` returns `EFI_SUCCESS`.

### 4.3 Live UEFI `GetMemoryMap()` Layout & Reclaiming +206 MiB (Verified on `comma4`!)

- Although `uefiplatLA.cfg` only lists 87 MiB of `Conv` (`DXE Heap`), Qualcomm's `DxeCore` dynamically adds the full remaining LPDDR4X from `EFI_RAMPARTITION_PROTOCOL` into GCD as `EfiConventionalMemory` (`Type 7`)!
- Live `GetMemoryMap()` on `comma4` reports **`3,469 MiB` (`0xD8D` MiB)** of `EfiConventionalMemory`:
  - `0x80000000 .. 0x85600000` (86 MiB): `Type 0` (Reserved — unused Android `"Kernel"` slot)
  - `0xA0000000 .. 0xA7800000` (120 MiB): `Type 0` (Reserved — unused `"MLVM"` slot)
  - `0xA7800000 .. 0x140000000` (2,440 MiB): `Type 7` (`EfiConventionalMemory`)
  - `0x140005000 .. 0x17DF9FFFF` (~991 MiB): `Type 7` (`EfiConventionalMemory` + `Loader Code`)
  - `0x9D400000 .. 0x9F800000` (36 MiB): `Type 0` (Reserved — Display continuous splash)
- Calling `bs->FreePages()` for `"Kernel"` (86 MiB), `"MLVM"` (120 MiB), and `"ABOOT FV"` (2 MiB) plus `gDS->AddMemorySpace()` for the unused HLOS gap (`0x88F00000..0x8AB00000`, 28 MiB), tail of `"Display Reserved"` (`0x9D600000..0x9F800000`, 34 MiB, shrinking `splash_region` to 2 MiB for the 514 KiB 240×536 panel), unused `camera-mem@8bf00000` (5 MiB), and disabled `slpi@96700000` (20 MiB) reclaims **+295 MiB total** — verified live (with 2.2 GiB RAM read/write stress test, zero SError/XPU faults):
  - **Stock Android ABL (`boot -2`):** `3,529,012 KiB` available (`MemTotal ~3,682.7 MiB`)
  - **Native UEFI (`abl-uefi-chainloader`):** **`3,584,340 KiB` available (`MemTotal = 3,738,056 KiB` = `3,650.4 MiB`, `+54.0 MiB` MORE usable RAM than stock Android ABL!)**
- **SLPI note:** On `comma4` (`mici`), IMU/magnetometer sit on main AP I2C/SPI buses (not SSC), no `slpi.mdt` firmware ships in `/firmware/image`, and `slpi_pas` is `status = "disabled"` — reclaiming its 20 MiB has zero functional cost.
- **KASLR works natively** (no `nokaslr` needed!) using XBL's `EFI_RNG_PROTOCOL` once `PXN` is cleared.
- **Boot speed verified:** `systemd-analyze` reports **`784–961 ms (kernel) + 8.32–8.46 s (userspace) = 9.25–9.28 s`** (down from ~11.37 s under stock Android ABL).
- **Splash screen note:** XBL initializes the DSI panel to black at `0x9D400000`; the comma splash logo is drawn by stock Android ABL (from the `splash` partition), not XBL — so our minimal `abl-uefi-chainloader` keeps the screen cleanly black until openpilot UI starts (while preserving `DPU continuous splash handoff complete` in the 2 MiB `0x9D400000..0x9D600000` window).

### 4.4 UEFI Runtime Services

- `VariableServicesFlag` is `0` in `uefiplatLA.cfg`, and calling `SetVirtualAddressMap()` on Qualcomm SDM845 XBL is notoriously fragile under mainline Linux.
- Pass `efi=noruntime` on the Linux kernel command line (keeps full EFI stub boot + EFI memory map + GOP framebuffer while skipping `SetVirtualAddressMap()`).

---

## 5. Replacing XBL_Core: Exact Binary Layout & Implementation Plan

### 5.1 Audited `xbl_a.img` ELF64 Structure (3,670,016 bytes)

Inspecting all 16 PHDRs of `comma4`'s `xbl_a.img` shows the exact memory & module split:

- **`PHDR[0]`** (`0x0`, `960 B`): ELF64 header + 16 program headers.
- **`PHDR[1]`** (`0x9FE00000`, `552 B`): MBN v5 hash table (40-byte header + 16×32-byte SHA-256 segment hashes, `sig_size = 0`, `cert_chain_size = 0`).
- **`PHDR[2..5]`** (`0x1483F000..0x148B7B00` OCIMEM, ~368 KiB): **`XBL_Loader` / `SBL1`** (`sbl1_target.c`, `sbl1_ddr_init`, early UFS/PMIC/RPMh init, loads AOP/TZ/HYP/XBL_Core).
- **`PHDR[6]`** (`0x85E00000`, 159 KiB BSS): `XBL_Loader` DDR BSS/heap.
- **`PHDR[7..8, 10]`** (`0x146AE000..0x146B4D34` IMEM, ~19 KiB): Boot IMEM shared runtime state.
- **`PHDR[9]`** (`0x148BF000` OCIMEM, 134 KiB): **`DDR_DSF`** — LPDDR4X PHY training (`DDRSS_rd_dqdqs_1D_pbcf`, `DDRSS_rd_Vref_1D_hprx`).
- **`PHDR[11]` (`paddr = 0x9FC00000`, `filesz = 0x200000` = 2 MiB):** **`XBL_Core`** — the EDK2 UEFI FD (replaced by our mainline U-Boot!). Stock contains 3 FFS files:
- **`PHDR[12]`** (`0x14699000` IMEM, 79 KiB): **`XBL_SEC`** — early EL3/TrustZone security monitor stub before TZ takes over.
- **`PHDR[13..15]`** (`0x85E35000..0x85EF2804` DDR, ~580 KiB): **`XBL_RamDump`** (`XBLRamDump.c`, `05c6:900e` Sahara/SD/raw crashdump handler) + early DDI/clock/display config blobs.

Inside stock **`PHDR[11]` (`XBL_Core`)**:

1. `0x000FE8` (`type=0x03`, `160 KiB`): Qualcomm `SEC` module
2. `0x029000` (`type=0x02`, `9.4 KiB`): `uefiplat.cfg` (`uefiplatLA.cfg`, uncompressed)
3. `0x02B4D8` (`type=0x0B`, `1.56 MiB` gzip → `5.37 MiB` uncompressed): `MainFV` containing **85 modules**:
     - **~25 standard upstream EDK2 modules:** `DxeCore`, `ArmCpuDxe`, `ArmGicDxe`, `ArmTimerDxe`, `RuntimeDxe`, `WatchdogTimer`, `EmuVariableRuntimeDxe`, `ResetRuntimeDxe`, `MetronomeDxe`, `DevicePathDxe`, `DiskIoDxe`, `PartitionDxe`, `Fat`, `SimpleTextInOutSerial`, `GraphicsConsoleDxe`, `ConSplitterDxe`, `HiiDatabase`, `FontDxe`, etc.
     - **~30 Qualcomm SDM845 platform/silicon DXEs:** `UFSDxe`, `DisplayDxe`, `PmicDxe`, `ClockDxe`, `SPMI`, `DALTLMM`, `GpiDxe`, `I2C`, `DALSys`, `RpmhDxe`, `CmdDbDxe`, `SmemDxe`, `NpaDxe`, `CPRDxe`, `PdcDxe`, `HALIOMMU`, `ChipInfo`, `DDRInfoDxe`, `TzDxe`, `RngDxe`, `QcomBds`, etc.
     - **~25+ dead phone/Android modules (~1.5+ MiB of boot bloat on `comma4`):**
       - `QcomChargerApp`, `QcomChargerDxeLA`, `ChargerExDxe`, `QcomChargerCfg.cfg`, `BATTERY.PROVISION`, and **9 battery/thermal `.bmp` files (~800 KiB)** — `comma4` has no phone battery!
       - `SdccDxe` (106 KiB — no SD card slot)
       - `UsbfnDwc3Dxe`, `UsbMsdDxe`, `UsbDeviceDxe`, `UsbConfigDxe` (~275 KiB — UEFI USB fastboot/mass-storage gadget)
       - `VerifiedBootDxe`, `SecRSADxe`, `ASN1X509Dxe`, `SecurityDxe`, `HashDxe` (~260 KiB — Android AVB/Keymaster)
       - `ButtonsDxe`, `CapsuleRuntimeDxe`, `BDS_Menu.cfg`, `logo1.bmp` (180 KiB)

---

### 5.2 Phased Plan to Build Our Own `XBL_Core` (Tested Safely on `xbl_b` / UFS Boot LUN 2)

Keeping `xbl_a` (LUN 1) untouched as instant fallback, all work targets **`xbl_b` (LUN 2)** using `PHDR[11]` (`0x9FC00000`, 2 MiB):

#### Phase 1 — `xbl_b` ELF Repack & Hash Verification Gate (**PASSED on live `comma4`!**)

- **Verified fact:** `xbl_a.img` and `xbl_b.img` have **`sig_size = 0, cert_chain_size = 0`** in `PHDR[1]` (`0x1000..0x1228`) — **no RSA signature at all**, only a 16×32-byte SHA-256 segment hash table starting at `0x1028` (`PHDR[11]` hash is at `0x1188`).
- **Live gate test PASSED:** Patched `PHDR[11]` (`uefiplat.cfg` comment `DDR` → `NIX`) on `xbl_b`, updated the 32-byte SHA-256 at `0x1188`, flashed `xbl_b` (leaving `xbl_a` untouched), and booted cleanly all the way into NixOS Linux 7.3.9 (`MemTotal = 3,738,056 KiB`, `0` failed units).
- *(Side note: stock Qualcomm `SEC` asserts if `"DXE Heap"` is changed from `WRITE_BACK_XN` → `WRITE_BACK` in `uefiplat.cfg`, dropping to `05c6:900e` crashdump — confirming `PBL` loaded `xbl_b` and our own `PHDR[11]` won't have that assert.)*
- **Phase 1b XBL Trim Test PASSED on live `comma4`:** Pruned **24 dead phone modules (`1,614 KiB` uncompressed / `290 KiB` smaller gzip; `APRIORI` `71 → 63`)** from `xbl_b`'s `MainFV` (`QcomChargerApp`, `QcomChargerDxeLA`, `ChargerExDxe`, `UsbPwrCtrlDxe`, `QcomChargerCfg.cfg`, `BATTERY.PROVISION`, all 10 `.bmp` icons, `SdccDxe`, `UsbfnDwc3Dxe`, `UsbMsdDxe`, `UsbDeviceDxe`, `UsbConfigDxe`, `ButtonsDxe`, `VerifiedBootDxe`, `BDS_Menu.cfg`) and booted cleanly with `comma.service`, `nixpilot-ui.service` (`brightness=165`), `DPU continuous splash handoff`, `mpss` (LTE+GPS), `adsp`, `camss`, `adreno`, `MemTotal = 3,738,188 KiB`, and `0` failed units!
  - **Key lesson:** `CapsuleRuntimeDxe` (`gEfiCapsuleArchProtocolGuid`) is a mandatory EDK2 Architectural Protocol required by `DxeCore` before invoking `QcomBds` (and in `HALIOMMU`/`GpiDxe` `DEPEX`) — it must always be kept when pruning `MainFV`.

#### Phase 2 — From-Source Mainline EDK2 `XBL_Core` (`tianocore/edk2` + `edk2-platforms`)

Replace `PHDR[11]` (`0x9FC00000`, 2 MiB) entirely with a minimal, 100%-from-source **mainline EDK2 AArch64 FD** built in Nix (`pkgs/xbl-edk2/`):

1. **`SEC` + Early Entry (`0x9FC00000`):**
   - Minimal AArch64 `PrePi` (`ArmPlatformPkg/PrePi`) entered directly by `XBL_SC` at `0x9FC00000` in EL1 with MMU/caches configured cleanly (`WRITE_BACK`, **no `PXN=1`**!).
   - Memory map HOBs: directly publish the verified `comma4` 3.65 GiB DDR layout (excluding `hyp`, `tz`, `smem`, `mpss`, `adsp`, `venus`, `ramoops`, `rmtfs` — **no `abl` memory-fixup shim needed!**).
   - Optionally query Qualcomm SMEM (`0x86000000`) for dynamic DDR size if supporting 4 GiB / 6 GiB variants.
2. **Core Mainline EDK2 DXE Stack (all upstream `tianocore/edk2`):**
   - `DxeCore`, `ArmCpuDxe` (with modern `EFI_MEMORY_ATTRIBUTE_PROTOCOL`!), `ArmGicDxe` (`GICD=0x17A00000`, `GICR=0x17A60000`), `ArmTimerDxe`, `RuntimeDxe`, `MetronomeDxe`, `WatchdogTimer`, `ResetSystemRuntimeDxe` (PSCI `SYSTEM_RESET` / `SYSTEM_OFF`, plus `DloadCookieAddr = 0x01FD3000` for `reboot edl`), `DevicePathDxe`, `DiskIoDxe`, `PartitionDxe`, `FatDxe`, `BdsDxe`.
   - `SerialDxe`: ~80-line Qualcomm GENI UART driver (`0x00A84000`, `115200n8`) for early debug console.
3. **Storage Driver (The Only Hardware Driver Needed to Boot Linux!):**
   - Upstream EDK2 **`MdeModulePkg/Bus/Ufs/UfsPassThruDxe`** + `ScsiBusDxe` + `ScsiDiskDxe`!
   - Write a small platform driver (`Sdm845UfsHcDxe`, ~200–300 LoC) implementing `EDK2_UFS_HOST_CONTROLLER_PROTOCOL` for SDM845 `0x01D84000`:
     - **Key advantage:** `XBL_SC` has *already* powered up the UFS rails, clocks, and PHY link before jumping to `0x9FC00000`, so `Sdm845UfsHcDxe` only needs UFSHCI MMIO base (`0x01D84000`) + UTRL/UTMRL setup (no complex UFS PHY calibration needed — matching how mainline U-Boot's `ufs-qcom` works when chainloaded after `XBL_SC`!).
4. **Display / Splash (Optional — Decide by Speed vs Menu):**
   - **Fastest / simplest:** Omit `DisplayDxe` entirely (let Linux `msm_dpu` initialize the DWO panel directly — saves ~250–400 ms and drops 230 KiB of closed DSI init code; `systemd-boot` runs headless with `timeout 0`).
   - **If on-screen `systemd-boot` menu is desired:** Either keep a tiny `SimpleFbDxe` (if `XBL_SC` leaves DSI on — note `XBL_SC` does NOT turn on DSI, stock `DisplayDxe` does) OR port minimal DWO 240×536 DSI init (~300 LoC from our mainline `panel-dwo-240x536` driver).
5. **Direct `systemd-boot` Launch (Eliminates `abl` Partition Entirely!):**
   - Minimal `PlatformBootManagerLib` in `BdsDxe` mounts UFS LUN 0 `/dev/sda11` ESP and executes `\EFI\systemd\systemd-bootaa64.efi` directly — **no `abl_a`/`abl_b` partition needed at all**.
   - Bonus: include a built-in hardware fallback (if `systemd-boot` fails or a button/cookie triggers, write `DloadCookieAddr = 0x01FD3000 = 0x10` + PSCI warm reset straight into EDL — zero USB-C unplugs!).

#### Phase 3 — Verify & Benchmark vs Stock XBL

- Verify `ExitBootServices()` → Linux 7.3.9 `CONFIG_EFI_STUB=y` with `efi=noruntime`, KASLR, full `3,738+ MiB` `MemTotal`, `mpss` (LTE+GPS), `adsp`, `venus`, `camss`, `adreno`, `panel-dwo-240x536`, and `systemd-boot` boot counting.
- **Check TZ/SCM side effects carefully:** Confirm whether dropping stock `TzDxe` / `ScmDxe` / `PmicDxe` / `ClockDxe` affects `mpss`/`adsp`/`venus` PIL loading, `qcom_scm` calls, or `panel-dwo` init in Linux (since `XBL_SC` already loads TZ/HYP/AOP and Linux `qcom_scm` + `rpmh` + `gcc` drivers re-initialize clocks/regulators themselves, most should work — any single missing init like `UFS` or `DSI` power rail can be isolated cleanly!).
- Benchmark cold power-on → `openpilot` UI time (expected **~1.5–2.5 s faster** than stock XBL by eliminating `QcomChargerApp`, `VerifiedBoot`, `UsbConfig`, `Sdcc`, and 80+ DXE dispatches!).

### 5.3 Chosen Path for Phase 2: Mainline U-Boot (`2026.10`, `qcom_defconfig` + `CONFIG_EFI_LOADER=y`) in `PHDR[11]`

- Implemented in `pkgs/xbl-uboot/` (`nix build .#packages.x86_64-linux.xbl-uboot`):
  - **Upstream U-Boot `2026.10`** already has native `QCOM_BOOT_SOURCE_XBL` (`board.c`), SDM845 `ufs-qcom` + `phy-qcom-qmp-ufs`, `clk-qcom-sdm845`, `qcom-rpmh`, `msm_geni_serial`, `rng-msm`, `carve_out_reserved_memory()` (maps all `no-map` TZ/HYP/PIL nodes as `PTE_TYPE_FAULT`), and full UEFI `EFI_LOADER` (`bootefi bootmgr`).
  - **Built & verified offline:**
    - `u-boot.bin` = **`1,036,944 bytes` (`1,012.6 KiB`)** at `CONFIG_TEXT_BASE=0x9FC00000` (entry `14000018` = `b +0x60`), initial stack at `0x9FE4C268`, well inside the 2 MiB `PHDR[11]` window.
    - Embedded `sdm845-comma-mici.dtb` with exact `memory@80000000` (`0x80000000..0x17DFA0000`), unused `camera-mem`/`slpi`/`framebuffer` deleted, all essential `no-map` TZ/HYP/PIL nodes intact, `ufshc@1d84000` + `phy@1d87000` enabled.
    - **Modern `bootstd` (EFI-only):** `boot_targets=scsi`, `bootmeths=efi_mgr efi`, `preboot=scsi scan`, `bootcmd=bootflow scan -lb`, `CONFIG_BOOTDELAY=0` (legacy `EXTLINUX`/`SCRIPT`/`DISTRO`/`FIT`/`PLAN9`/`RTEMS`/`VXWORKS` loaders stripped).
    - **Hardware watchdog armed:** `CONFIG_WDT_QCOM=y` + `CONFIG_WATCHDOG_AUTOSTART=y` + `CONFIG_WATCHDOG_TIMEOUT_MSECS=30000` (30 s `APSS_WDT_TMR1` auto-reset on early hang).
    - **Dev USB option:** `enableDevUsb ? false` (override to `true` for USB-C fastboot + DFU dev builds; capsule updates stay disabled since Linux writes `xbl_a`/`xbl_b` directly).
    - `pack-xbl-uboot` replaces `PHDR[11]` in stock `xbl_b.img` and updates & verifies all 16 MBN v5 PHDR SHA-256 hashes.
- **Next hardware test checklist (when ready):**
  1. Flash `xbl_b_uboot.img` to `xbl_b` (keeping `xbl_a` untouched on LUN 1).
  2. Verify `XBL_SC → U-Boot @ 0x9FC00000 → scsi scan → bootefi bootmgr → \EFI\BOOT\BOOTAA64.EFI (systemd-boot) → Linux 7.3.9`.
  3. Verify cold display init (`panel-dwo-240x536` without stock `DisplayDxe`), `mpss`/`adsp`/`venus`/`camss`/`adreno`, `MemTotal`, and pre-Linux boot speed!
