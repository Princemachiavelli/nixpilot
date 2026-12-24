#!/usr/bin/python3
# abctl of the stock image for the VM (ab-update.nix bind-mounts this over /usr/sbin/abctl): the VM disks are virtio-scsi,
# not UFS, and have no UFS boot LUN attribute (bBootLunEn: LUN 1 = xbl_a, LUN 2 = xbl_b, the boot ROM reads it).
# Only that UFS query ioctl is emulated, with a state file; the GPT changes are stock abctl's own code.
import fcntl
import runpy
import struct
import sys

STATE = "/data/nixpilot-ufs-boot-lun"
UFS_IOCTL_QUERY = 0x5388
_ioctl = fcntl.ioctl


def ioctl(fd, request, arg=0, mutate_flag=True):
    if request != UFS_IOCTL_QUERY:
        return _ioctl(fd, request, arg, mutate_flag)
    opcode, _idn, _size, value = struct.unpack_from("<IBxHI", arg)
    if opcode == 4:  # write attribute
        with open(STATE, "w") as f:
            f.write(str(value))
    else:  # read attribute
        try:
            with open(STATE) as f:
                value = int(f.read())
        except FileNotFoundError:
            value = 1
        struct.pack_into("<I", arg, 8, value)
    return 0


fcntl.ioctl = ioctl
sys.argv[0] = "/usr/sbin/abctl"
runpy.run_path("/data/nixpilot-abctl-stock", run_name="__main__")
