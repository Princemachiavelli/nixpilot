/*
 * Minimal AArch64 UEFI chainloader packaged as Qualcomm SDM845 ABL ("LinuxLoader").
 *
 * Qualcomm SDM845 Android XBL (uefiplatLA.cfg) requires three small fixups before
 * unmodified upstream systemd-bootaa64.efi + Linux CONFIG_EFI_STUB=y can boot cleanly:
 *   1. Reclaim unused XBL Android reservations ("Kernel" 86 MiB @ 0x80000000 and
 *      "MLVM" 120 MiB @ 0xA0000000) back into EfiConventionalMemory (+206 MiB RAM).
 *   2. Walk TTBR0_EL1 directly to clear PXN/UXN (and PXNTable/UXNTable) on DDR
 *      mappings (>= 0x80000000) both before systemd-boot and right after
 *      ExitBootServices() returns EFI_SUCCESS (2018 SDM845 XBL maps DXE/DDR as
 *      WRITE_BACK_XN and lacks EFI_MEMORY_ATTRIBUTE_PROTOCOL, so Linux's EFI stub
 *      otherwise faults immediately on efi_enter_kernel()).
 *   3. Recursively ConnectController() on all handles so PartitionDxe + FatDxe bind
 *      the FAT16 ESP on UFS LUN 0 (/dev/sda11), then LoadImage + StartImage
 *      \EFI\systemd\systemd-bootaa64.efi with the ESP's real DevicePath so upstream
 *      systemd-boot gets full boot-counting + devicetree support.
 *
 * The Qualcomm memory/PXN fixups are gated on EFI_RAMPARTITION_PROTOCOL so this
 * exact binary also boots cleanly under QEMU/OVMF without touching OVMF page tables.
 */
#include <stddef.h>
#include <stdint.h>

typedef uint64_t UINTN;
typedef uint64_t EFI_STATUS;
typedef void *EFI_HANDLE;
typedef uint16_t CHAR16;

#define EFI_SUCCESS 0ULL
#define EFI_ERROR_BIT (1ULL << 63)
#define EFI_NOT_FOUND (EFI_ERROR_BIT | 14ULL)
#define EFI_OUT_OF_RESOURCES (EFI_ERROR_BIT | 9ULL)

#define EFI_FILE_MODE_READ 0x0000000000000001ULL
#define ALL_HANDLES 0
#define BY_PROTOCOL 2
#define EfiLoaderData 2

#define EFI_GCD_MEMORY_TYPE_SYSTEM_MEMORY 2
#define EFI_MEMORY_UC 0x0000000000000001ULL
#define EFI_MEMORY_WC 0x0000000000000002ULL
#define EFI_MEMORY_WT 0x0000000000000004ULL
#define EFI_MEMORY_WB 0x0000000000000008ULL
#define EFI_MEMORY_CAPS (EFI_MEMORY_UC | EFI_MEMORY_WC | EFI_MEMORY_WT | EFI_MEMORY_WB)

typedef struct {
  uint32_t Data1;
  uint16_t Data2;
  uint16_t Data3;
  uint8_t Data4[8];
} EFI_GUID;

typedef struct {
  uint64_t Signature;
  uint32_t Revision;
  uint32_t HeaderSize;
  uint32_t CRC32;
  uint32_t Reserved;
} EFI_TABLE_HEADER;

typedef struct _EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL;
struct _EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL {
  void *Reset;
  EFI_STATUS (*OutputString)(EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *This, CHAR16 *String);
};

typedef struct {
  uint8_t Type;
  uint8_t SubType;
  uint8_t Length[2];
} EFI_DEVICE_PATH_PROTOCOL;

typedef struct _EFI_FILE_PROTOCOL EFI_FILE_PROTOCOL;
struct _EFI_FILE_PROTOCOL {
  uint64_t Revision;
  EFI_STATUS (*Open)(EFI_FILE_PROTOCOL *This, EFI_FILE_PROTOCOL **NewHandle,
                     CHAR16 *FileName, uint64_t OpenMode, uint64_t Attributes);
  EFI_STATUS (*Close)(EFI_FILE_PROTOCOL *This);
};

typedef struct _EFI_SIMPLE_FILE_SYSTEM_PROTOCOL EFI_SIMPLE_FILE_SYSTEM_PROTOCOL;
struct _EFI_SIMPLE_FILE_SYSTEM_PROTOCOL {
  uint64_t Revision;
  EFI_STATUS (*OpenVolume)(EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *This, EFI_FILE_PROTOCOL **Root);
};

typedef struct {
  EFI_TABLE_HEADER Hdr;
  void *RaiseTPL;
  void *RestoreTPL;
  void *AllocatePages;
  EFI_STATUS (*FreePages)(uint64_t Memory, UINTN Pages);
  void *GetMemoryMap;
  EFI_STATUS (*AllocatePool)(uint32_t PoolType, UINTN Size, void **Buffer);
  EFI_STATUS (*FreePool)(void *Buffer);
  void *CreateEvent;
  void *SetTimer;
  void *WaitForEvent;
  void *SignalEvent;
  void *CloseEvent;
  void *CheckEvent;
  void *InstallProtocolInterface;
  void *ReinstallProtocolInterface;
  void *UninstallProtocolInterface;
  EFI_STATUS (*HandleProtocol)(EFI_HANDLE Handle, EFI_GUID *Protocol, void **Interface);
  void *Reserved;
  void *RegisterProtocolNotify;
  void *LocateHandle;
  void *LocateDevicePath;
  void *InstallConfigurationTable;
  EFI_STATUS (*LoadImage)(uint8_t BootPolicy, EFI_HANDLE ParentImageHandle,
                          EFI_DEVICE_PATH_PROTOCOL *DevicePath, void *SourceBuffer,
                          UINTN SourceSize, EFI_HANDLE *ImageHandle);
  EFI_STATUS (*StartImage)(EFI_HANDLE ImageHandle, UINTN *ExitDataSize, CHAR16 **ExitData);
  void *Exit;
  void *UnloadImage;
  EFI_STATUS (*ExitBootServices)(EFI_HANDLE ImageHandle, UINTN MapKey);
  void *GetNextMonotonicCount;
  EFI_STATUS (*Stall)(UINTN Microseconds);
  void *SetWatchdogTimer;
  EFI_STATUS (*ConnectController)(EFI_HANDLE ControllerHandle, EFI_HANDLE *DriverImageHandle,
                                  EFI_DEVICE_PATH_PROTOCOL *RemainingDevicePath, uint8_t Recursive);
  void *DisconnectController;
  void *OpenProtocol;
  void *CloseProtocol;
  void *OpenProtocolInformation;
  void *ProtocolsPerHandle;
  EFI_STATUS (*LocateHandleBuffer)(uint32_t SearchType, EFI_GUID *Protocol, void *SearchKey,
                                   UINTN *NoHandles, EFI_HANDLE **Buffer);
  EFI_STATUS (*LocateProtocol)(EFI_GUID *Protocol, void *Registration, void **Interface);
} EFI_BOOT_SERVICES;

typedef struct {
  EFI_GUID VendorGuid;
  void *VendorTable;
} EFI_CONFIGURATION_TABLE;

typedef struct {
  EFI_TABLE_HEADER Hdr;
  EFI_STATUS (*AddMemorySpace)(uint32_t GcdMemoryType,
                               uint64_t BaseAddress,
                               uint64_t Length,
                               uint64_t Capabilities);
  void *AllocateMemorySpace;
  void *FreeMemorySpace;
  EFI_STATUS (*RemoveMemorySpace)(uint64_t BaseAddress, uint64_t Length);
  void *GetMemorySpaceDescriptor;
  EFI_STATUS (*SetMemorySpaceAttributes)(uint64_t BaseAddress,
                                         uint64_t Length,
                                         uint64_t Attributes);
} EFI_DXE_SERVICES;

typedef struct {
  EFI_TABLE_HEADER Hdr;
  CHAR16 *FirmwareVendor;
  uint32_t FirmwareRevision;
  EFI_HANDLE ConsoleInHandle;
  void *ConIn;
  EFI_HANDLE ConsoleOutHandle;
  EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *ConOut;
  EFI_HANDLE StandardErrorHandle;
  void *StdErr;
  void *RuntimeServices;
  EFI_BOOT_SERVICES *BootServices;
  UINTN NumberOfTableEntries;
  EFI_CONFIGURATION_TABLE *ConfigurationTable;
} EFI_SYSTEM_TABLE;

static EFI_GUID gEfiSimpleFileSystemProtocolGuid = {
  0x964e5b22, 0x6459, 0x11d2, {0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b}
};

static EFI_GUID gEfiDevicePathProtocolGuid = {
  0x09576e91, 0x6d3f, 0x11d2, {0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b}
};

static EFI_GUID gEfiDxeServicesTableGuid = {
  0x05ad34ba, 0x6f02, 0x4214, {0x95, 0x2e, 0x4d, 0xa0, 0x39, 0x8e, 0x2b, 0xb9}
};

static EFI_GUID gEfiRamPartitionProtocolGuid = {
  0x5172ffb5, 0x4253, 0x7d51, {0xc6, 0x41, 0xa7, 0x01, 0xf9, 0x73, 0x10, 0x3c}
};

static EFI_STATUS (*gOrigExitBootServices)(EFI_HANDLE ImageHandle, UINTN MapKey) = NULL;
static int gIsQcom = 0;

static void print(EFI_SYSTEM_TABLE *st, CHAR16 *s) {
  if (st && st->ConOut && st->ConOut->OutputString) {
    st->ConOut->OutputString(st->ConOut, s);
  }
}

static void print_hex(EFI_SYSTEM_TABLE *st, uint64_t val) {
  static const CHAR16 hex[] = u"0123456789ABCDEF";
  CHAR16 buf[19];
  buf[0] = u'0';
  buf[1] = u'x';
  for (int i = 0; i < 16; i++) {
    buf[2 + i] = hex[(val >> ((15 - i) * 4)) & 0xf];
  }
  buf[18] = 0;
  print(st, buf);
}

static uint32_t ieee_crc32(const void *data, UINTN len) {
  const uint8_t *p = (const uint8_t *)data;
  uint32_t crc = 0xFFFFFFFFU;
  for (UINTN i = 0; i < len; i++) {
    crc ^= p[i];
    for (int b = 0; b < 8; b++) {
      crc = (crc >> 1) ^ (0xEDB88320U & (0U - (crc & 1U)));
    }
  }
  return ~crc;
}

static void clear_pxn_table(uint64_t *tbl, int level, UINTN entries) {
  for (UINTN i = 0; i < entries; i++) {
    uint64_t d = tbl[i];
    if ((d & 1ULL) == 0) continue;
    uint64_t pa = d & 0x0000FFFFFFFFF000ULL;
    if (level < 3 && (d & 3ULL) == 3ULL) {
      if (d & ((1ULL << 59) | (1ULL << 60))) {
        tbl[i] = d & ~((1ULL << 59) | (1ULL << 60));
        __asm__ volatile("dc cvac, %0" : : "r"(&tbl[i]) : "memory");
      }
      clear_pxn_table((uint64_t *)(uintptr_t)pa, level + 1, 512);
    } else if (pa >= 0x80000000ULL) {
      if (d & ((1ULL << 53) | (1ULL << 54))) {
        tbl[i] = d & ~((1ULL << 53) | (1ULL << 54));
        __asm__ volatile("dc cvac, %0" : : "r"(&tbl[i]) : "memory");
      }
    }
  }
}

static void clear_all_ddr_pxn(void) {
  uint64_t sctlr = 0, tcr = 0, ttbr0 = 0;
  __asm__ volatile("mrs %0, sctlr_el1" : "=r"(sctlr));
  __asm__ volatile("mrs %0, tcr_el1" : "=r"(tcr));
  __asm__ volatile("mrs %0, ttbr0_el1" : "=r"(ttbr0));

  uint64_t tg0 = (tcr >> 14) & 3ULL;
  uint64_t t0sz = tcr & 0x3FULL;
  if ((sctlr & 1ULL) == 0 || tg0 != 0 || t0sz < 16 || t0sz > 39) {
    return;
  }

  uint64_t va_bits = 64 - t0sz;
  int start_level = (va_bits > 39) ? 0 : 1;
  UINTN entries = (start_level == 0) ? (1ULL << (va_bits - 39)) : (1ULL << (va_bits - 30));
  uint64_t *root = (uint64_t *)(uintptr_t)(ttbr0 & 0x0000FFFFFFFFF000ULL);
  clear_pxn_table(root, start_level, entries);

  if (sctlr & (1ULL << 19)) {
    sctlr &= ~(1ULL << 19);
    __asm__ volatile("msr sctlr_el1, %0" : : "r"(sctlr) : "memory");
  }
  __asm__ volatile("dsb ishst\n tlbi vmalle1\n dsb sy\n isb" : : : "memory");
}

static EFI_STATUS wrapped_exit_boot_services(EFI_HANDLE image_handle, UINTN map_key) {
  EFI_STATUS s = gOrigExitBootServices(image_handle, map_key);
  if (s == EFI_SUCCESS) {
    clear_all_ddr_pxn();
  }
  return s;
}

static int guid_eq(const EFI_GUID *a, const EFI_GUID *b) {
  if (a->Data1 != b->Data1 || a->Data2 != b->Data2 || a->Data3 != b->Data3) return 0;
  for (int i = 0; i < 8; i++) {
    if (a->Data4[i] != b->Data4[i]) return 0;
  }
  return 1;
}

static EFI_DXE_SERVICES *find_dxe_services(EFI_SYSTEM_TABLE *st) {
  if (!st || !st->ConfigurationTable) return NULL;
  for (UINTN i = 0; i < st->NumberOfTableEntries; i++) {
    if (guid_eq(&st->ConfigurationTable[i].VendorGuid, &gEfiDxeServicesTableGuid)) {
      return (EFI_DXE_SERVICES *)st->ConfigurationTable[i].VendorTable;
    }
  }
  return NULL;
}

static void add_gcd_ram(EFI_DXE_SERVICES *ds, uint64_t base, uint64_t len, int remove_first) {
  if (!ds || !ds->AddMemorySpace || !ds->SetMemorySpaceAttributes) return;
  if (remove_first && ds->RemoveMemorySpace) {
    if (ds->RemoveMemorySpace(base, len) != EFI_SUCCESS) return;
  }
  if (ds->AddMemorySpace(EFI_GCD_MEMORY_TYPE_SYSTEM_MEMORY, base, len, EFI_MEMORY_CAPS) != EFI_SUCCESS) {
    return;
  }
  if (ds->SetMemorySpaceAttributes(base, len, EFI_MEMORY_WB) != EFI_SUCCESS) {
    if (ds->RemoveMemorySpace) ds->RemoveMemorySpace(base, len);
  }
}

static void prepare_qcom_xbl(EFI_SYSTEM_TABLE *st) {
  EFI_BOOT_SERVICES *bs = st->BootServices;
  void *ram_part = NULL;
  if (bs->LocateProtocol(&gEfiRamPartitionProtocolGuid, NULL, &ram_part) != EFI_SUCCESS || !ram_part) {
    return;
  }
  gIsQcom = 1;

  /* 1. Reclaim unused Android SYS_MEM reservations ("Kernel" 86 MiB + "MLVM" 120 MiB +
   *    "ABOOT FV" 2 MiB when our PE32 runs in DXE Heap rather than 0x9FA00000). */
  if (bs->FreePages) {
    bs->FreePages(0x80000000ULL, 0x05600000ULL / 4096ULL);
    bs->FreePages(0xA0000000ULL, 0x07800000ULL / 4096ULL);
    uintptr_t self = (uintptr_t)&prepare_qcom_xbl;
    if (self < 0x9FA00000ULL || self >= 0x9FC00000ULL) {
      bs->FreePages(0x9FA00000ULL, 0x00200000ULL / 4096ULL);
    }
  }

  /* 2. Reclaim unused HLOS RAM omitted or over-reserved by uefiplatLA.cfg (+87 MiB):
   *    - 0x9D600000..0x9F800000 (34 MiB): tail of 36 MiB Display Reserved (mici 240x536 FB < 1 MiB)
   *    - 0x88F00000..0x8AB00000 (28 MiB): clean HLOS gap between TZ and QSEECOM
   *    - 0x8BF00000..0x8C400000 ( 5 MiB): unused downstream camera-mem (mainline uses CAMSS)
   *    - 0x96700000..0x97B00000 (20 MiB): disabled SLPI remoteproc memory */
  EFI_DXE_SERVICES *ds = find_dxe_services(st);
  if (ds) {
    add_gcd_ram(ds, 0x9D600000ULL, 0x02200000ULL, 1);
    add_gcd_ram(ds, 0x88F00000ULL, 0x01C00000ULL, 0);
    add_gcd_ram(ds, 0x8BF00000ULL, 0x00500000ULL, 0);
    add_gcd_ram(ds, 0x96700000ULL, 0x01400000ULL, 0);
  }

  clear_all_ddr_pxn();

  if (bs->ExitBootServices && !gOrigExitBootServices) {
    gOrigExitBootServices = bs->ExitBootServices;
    bs->ExitBootServices = wrapped_exit_boot_services;
    bs->Hdr.CRC32 = 0;
    bs->Hdr.CRC32 = ieee_crc32(bs, bs->Hdr.HeaderSize);
  }
}

static void connect_all_controllers(EFI_BOOT_SERVICES *bs) {
  UINTN count = 0;
  EFI_HANDLE *handles = NULL;
  if (bs->LocateHandleBuffer(ALL_HANDLES, NULL, NULL, &count, &handles) == EFI_SUCCESS && handles) {
    for (UINTN i = 0; i < count; i++) {
      bs->ConnectController(handles[i], NULL, NULL, 1 /* Recursive */);
    }
    bs->FreePool(handles);
  }
}

static UINTN dp_node_len(const EFI_DEVICE_PATH_PROTOCOL *dp) {
  return (UINTN)dp->Length[0] | ((UINTN)dp->Length[1] << 8);
}

static UINTN dp_prefix_size(const EFI_DEVICE_PATH_PROTOCOL *dp) {
  const uint8_t *p = (const uint8_t *)dp;
  UINTN total = 0;
  for (;;) {
    const EFI_DEVICE_PATH_PROTOCOL *node = (const EFI_DEVICE_PATH_PROTOCOL *)p;
    if (node->Type == 0x7f && node->SubType == 0xff) {
      return total;
    }
    UINTN len = dp_node_len(node);
    if (len < 4) {
      return total;
    }
    total += len;
    p += len;
  }
}

static UINTN str16_len(const CHAR16 *s) {
  UINTN n = 0;
  while (s[n]) n++;
  return n;
}

static void mem_copy(void *dst, const void *src, UINTN n) {
  uint8_t *d = (uint8_t *)dst;
  const uint8_t *s = (const uint8_t *)src;
  for (UINTN i = 0; i < n; i++) d[i] = s[i];
}

static EFI_DEVICE_PATH_PROTOCOL *append_filepath_dp(EFI_BOOT_SERVICES *bs,
                                                    const EFI_DEVICE_PATH_PROTOCOL *base_dp,
                                                    const CHAR16 *path) {
  UINTN prefix = dp_prefix_size(base_dp);
  UINTN path_bytes = (str16_len(path) + 1) * sizeof(CHAR16);
  UINTN file_node_len = 4 + path_bytes;
  UINTN total = prefix + file_node_len + 4;

  uint8_t *buf = NULL;
  if (bs->AllocatePool(EfiLoaderData, total, (void **)&buf) != EFI_SUCCESS || !buf) {
    return NULL;
  }

  mem_copy(buf, base_dp, prefix);
  uint8_t *fn = buf + prefix;
  fn[0] = 0x04; /* MEDIA_DEVICE_PATH */
  fn[1] = 0x04; /* MEDIA_FILEPATH_DP */
  fn[2] = (uint8_t)(file_node_len & 0xff);
  fn[3] = (uint8_t)((file_node_len >> 8) & 0xff);
  mem_copy(fn + 4, path, path_bytes);

  uint8_t *end = fn + file_node_len;
  end[0] = 0x7f; /* END_DEVICE_PATH_TYPE */
  end[1] = 0xff; /* END_ENTIRE_DEVICE_PATH_SUBTYPE */
  end[2] = 0x04;
  end[3] = 0x00;

  return (EFI_DEVICE_PATH_PROTOCOL *)buf;
}

static EFI_STATUS try_boot_candidate(EFI_HANDLE image_handle, EFI_SYSTEM_TABLE *st,
                                     EFI_HANDLE fs_handle, CHAR16 *path) {
  EFI_BOOT_SERVICES *bs = st->BootServices;
  EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *fs = NULL;
  EFI_FILE_PROTOCOL *root = NULL;
  EFI_FILE_PROTOCOL *file = NULL;

  EFI_STATUS status = bs->HandleProtocol(fs_handle, &gEfiSimpleFileSystemProtocolGuid, (void **)&fs);
  if (status != EFI_SUCCESS || !fs) return status;

  status = fs->OpenVolume(fs, &root);
  if (status != EFI_SUCCESS || !root) return status;

  status = root->Open(root, &file, path, EFI_FILE_MODE_READ, 0);
  if (status != EFI_SUCCESS || !file) {
    root->Close(root);
    return status;
  }
  file->Close(file);
  root->Close(root);

  EFI_DEVICE_PATH_PROTOCOL *base_dp = NULL;
  status = bs->HandleProtocol(fs_handle, &gEfiDevicePathProtocolGuid, (void **)&base_dp);
  if (status != EFI_SUCCESS || !base_dp) return status;

  EFI_DEVICE_PATH_PROTOCOL *full_dp = append_filepath_dp(bs, base_dp, path);
  if (!full_dp) return EFI_OUT_OF_RESOURCES;

  if (!gIsQcom) {
    print(st, u"nixpilot ABL: chainloading ");
    print(st, path);
    print(st, u"\r\n");
  }

  EFI_HANDLE child = NULL;
  status = bs->LoadImage(0, image_handle, full_dp, NULL, 0, &child);
  bs->FreePool(full_dp);
  if (status != EFI_SUCCESS || !child) {
    print(st, u"nixpilot ABL: LoadImage failed: ");
    print_hex(st, status);
    print(st, u"\r\n");
    return status;
  }

  status = bs->StartImage(child, NULL, NULL);
  if (status != EFI_SUCCESS) {
    print(st, u"nixpilot ABL: StartImage failed: ");
    print_hex(st, status);
    print(st, u"\r\n");
  }
  return status;
}

EFI_STATUS efi_main(EFI_HANDLE image_handle, EFI_SYSTEM_TABLE *st) {
  EFI_BOOT_SERVICES *bs = st->BootServices;

  prepare_qcom_xbl(st);
  connect_all_controllers(bs);

  static CHAR16 *candidates[] = {
    u"\\EFI\\systemd\\systemd-bootaa64.efi",
    u"\\EFI\\BOOT\\BOOTAA64.EFI",
  };

  UINTN count = 0;
  EFI_HANDLE *handles = NULL;
  EFI_STATUS status = bs->LocateHandleBuffer(
      BY_PROTOCOL, &gEfiSimpleFileSystemProtocolGuid, NULL, &count, &handles);
  if (status != EFI_SUCCESS || count == 0 || !handles) {
    print(st, u"nixpilot ABL: no EFI SimpleFileSystem handles found\r\n");
    bs->Stall(5000000);
    return EFI_NOT_FOUND;
  }

  for (UINTN c = 0; c < sizeof(candidates) / sizeof(candidates[0]); c++) {
    for (UINTN i = 0; i < count; i++) {
      status = try_boot_candidate(image_handle, st, handles[i], candidates[c]);
      if (status == EFI_SUCCESS) {
        bs->FreePool(handles);
        return EFI_SUCCESS;
      }
    }
  }

  bs->FreePool(handles);
  print(st, u"nixpilot ABL: systemd-bootaa64.efi not found on ESP\r\n");
  bs->Stall(5000000);
  return EFI_NOT_FOUND;
}
