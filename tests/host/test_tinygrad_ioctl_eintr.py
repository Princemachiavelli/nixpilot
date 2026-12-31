"""tinygrad's FileIOInterface.ioctl sends an interrupted ioctl again.

msgq wakes its readers with SIGUSR2. On 2026-12-31 this stopped modeld at the start of a drive, with an
InterruptedError from DRM_IOCTL_MSM_VM_BIND (patchsets/mainline-pix/tinygrad/0008).
"""

import os
from unittest import mock

import pytest
from tinygrad.runtime.support.system import FileIOInterface


@pytest.fixture
def dev():
    return FileIOInterface(fd=os.open("/dev/null", os.O_RDONLY))


def test_interrupted_ioctl_is_sent_again(dev):
    results = [InterruptedError(), InterruptedError(), 0]
    with mock.patch("fcntl.ioctl", side_effect=results) as ioctl:
        assert dev.ioctl(0x1234, "arg") == 0
    assert ioctl.call_args_list == [mock.call(dev.fd, 0x1234, "arg")] * 3


def test_other_errors_are_not_retried(dev):
    with (
        mock.patch("fcntl.ioctl", side_effect=OSError(22, "EINVAL")) as ioctl,
        pytest.raises(OSError),
    ):
        dev.ioctl(0x1234, "arg")
    assert ioctl.call_count == 1


def test_drm_wrapper_uses_the_retry(dev):
    # The wrapper of dmabuf_qcom.py and MSMIface: it calls dev.ioctl for a FileIOInterface
    from tinygrad.runtime.autogen import msm_drm

    with mock.patch("fcntl.ioctl", side_effect=[InterruptedError(), 0]) as ioctl:
        msm_drm.DRM_IOCTL_GEM_CLOSE(dev, handle=1)
    assert ioctl.call_count == 2
