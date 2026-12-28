/*
 * Minimal AArch64 UEFI chainloader packaged as Qualcomm SDM845 ABL ("LinuxLoader").
 *
 * Qualcomm XBL loads ABL from an in-memory UEFI Firmware Volume (FV), so
 * LoadedImage->DeviceHandle is an FV handle rather than a FAT32 ESP handle.
 * This ~4 KiB stub scans all EFI_SIMPLE_FILE_SYSTEM_PROTOCOL handles on UFS,
 * locates \EFI\systemd\systemd-bootaa64.efi (fallback \EFI\BOOT\BOOTAA64.EFI),
 * and calls LoadImage + StartImage with the ESP's real DevicePath so unmodified
 * upstream systemd-boot receives the real ESP DeviceHandle and runs natively
 * with NixOS boot counting (+3 -> +2 -> +1) and devicetree loading.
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
#define BY_PROTOCOL 2
#define EfiLoaderData 2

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
  void *FreePages;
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
  void *ExitBootServices;
  void *GetNextMonotonicCount;
  EFI_STATUS (*Stall)(UINTN Microseconds);
  void *SetWatchdogTimer;
  void *ConnectController;
  void *DisconnectController;
  void *OpenProtocol;
  void *CloseProtocol;
  void *OpenProtocolInformation;
  void *ProtocolsPerHandle;
  EFI_STATUS (*LocateHandleBuffer)(uint32_t SearchType, EFI_GUID *Protocol, void *SearchKey,
                                   UINTN *NoHandles, EFI_HANDLE **Buffer);
} EFI_BOOT_SERVICES;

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
} EFI_SYSTEM_TABLE;

static EFI_GUID gEfiSimpleFileSystemProtocolGuid = {
  0x964e5b22, 0x6459, 0x11d2, {0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b}
};

static EFI_GUID gEfiDevicePathProtocolGuid = {
  0x09576e91, 0x6d3f, 0x11d2, {0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b}
};

static void print(EFI_SYSTEM_TABLE *st, CHAR16 *s) {
  if (st && st->ConOut && st->ConOut->OutputString) {
    st->ConOut->OutputString(st->ConOut, s);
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

  print(st, u"nixpilot ABL: chainloading ");
  print(st, path);
  print(st, u"\r\n");

  EFI_HANDLE child = NULL;
  status = bs->LoadImage(0, image_handle, full_dp, NULL, 0, &child);
  bs->FreePool(full_dp);
  if (status != EFI_SUCCESS || !child) {
    print(st, u"nixpilot ABL: LoadImage failed\r\n");
    return status;
  }

  return bs->StartImage(child, NULL, NULL);
}

EFI_STATUS efi_main(EFI_HANDLE image_handle, EFI_SYSTEM_TABLE *st) {
  EFI_BOOT_SERVICES *bs = st->BootServices;
  print(st, u"nixpilot ABL: scanning ESP for systemd-bootaa64.efi...\r\n");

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
    bs->Stall(2000000);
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
  print(st, u"nixpilot ABL: systemd-bootaa64.efi not found on any FAT32 volume\r\n");
  bs->Stall(3000000);
  return EFI_NOT_FOUND;
}
