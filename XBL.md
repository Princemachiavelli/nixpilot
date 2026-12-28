# Qualcomm SDM845 XBL Findings (`comma4` / `mici`)

Reverse-engineering and live hardware bring-up notes gathered from `comma4`'s stock `xbl_a.img` (UFS LUN 1), `xbl_b.img` (UFS LUN 2), `abl_a.bin` (UFS LUN 4), and live UEFI / `systemd-boot` bring-up.

---

## 1. Boot Flow & Slot Selection

```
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

## 5. Feasibility of Replacing XBL vs Fixing It in ABL

### What is inside `xbl_a` / `xbl_b` (3.5 MiB ELF)?
1. **XBL_SC / SBL1 (early loader):** Initializes LPDDR4X (DDR training), PMIC/RPMh rails, UFS, and loads AOP, TZ, HYP, and XBL_Core. **Not realistically replaceable from scratch** — Qualcomm's SDM845 LPDDR4X PHY training and TZ/HYP authentication are proprietary binary blobs with no public documentation.
2. **XBL_Core (EDK2 UEFI DXE environment at `0x9FC00000`):** Runs on top of XBL_SC.
   - **Can XBL_Core be replaced?** Yes — projects like Renegade Project (`edk2-sdm845` / Project Mu) and `edk2-qcom` build a replacement **XBL_Core / UEFI FD** (often loaded from `boot`/`abl` or repacked into `xbl` keeping stock XBL_SC intact, since `comma4` is unfused!).
   - **Pros of replacing XBL_Core (or repacking `uefiplatLA.cfg` in `xbl`):**
     - Could drop `QcomChargerApp` / unused Android DXE drivers for faster boot (potentially shaving ~1–2 s off XBL boot time).
     - Native 4 GiB `EfiConventionalMemory` + `WRITE_BACK` (no `XN`) + modern EDK2 `EFI_MEMORY_ATTRIBUTE_PROTOCOL` + clean `systemd-boot` support directly from XBL without any ABL shim!
   - **Cons / risks of replacing XBL:**
     - `xbl_a` / `xbl_b` lives on UFS Boot LUN 1/2 — a broken XBL requires EDL/QDL recovery (easy on bench with `air1`, risky in-vehicle).
     - `edk2-sdm845` still relies on binary Qualcomm DXE drivers (`UFSDxe`, `DisplayDxe`, `PMICDxe`, `ButtonsDxe`, `ScmDxe`) extracted from stock XBL anyway.
   - **Pragmatic middle ground (already in progress):**
     - Keep stock XBL intact on LUN 1/2 for rock-solid DDR/PMIC/TZ/HYP/UFS/Display init.
     - Have our tiny 6 KiB `abl-uefi-chainloader` fix `PXN` (`EFI_CPU_ARCH_PROTOCOL`) and register the full 4 GiB DDR (`EFI_DXE_SERVICES` + `EFI_RAMPARTITION_PROTOCOL`), then chainload unmodified upstream `systemd-bootaa64.efi`.
     - Optionally, once working, benchmark XBL boot time (`uefiplatLA.cfg` / `QcomChargerApp` / `DisplayDxe`) to see if patching `uefiplatLA.cfg` or replacing XBL_Core in `xbl_b` is worth pursuing for boot speed.
