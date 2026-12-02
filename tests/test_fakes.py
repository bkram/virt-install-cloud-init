"""Keep the test doubles honest, and test the real methods they replace."""

from __future__ import annotations

import inspect
from collections.abc import Generator
from pathlib import Path

import libvirt
import pytest

from cloudvm import CloudVMError
from cloudvm.hypervisor import GIB, Hypervisor

from .fakes import TEST_URI, FakeTransferHypervisor


@pytest.mark.parametrize("method", ["upload", "resize_volume"])
def test_fake_keeps_the_real_signature(method: str) -> None:
    """A fake that drifts from the real method would let the launch tests pass wrongly."""
    real = inspect.signature(getattr(Hypervisor, method))
    fake = inspect.signature(getattr(FakeTransferHypervisor, method))
    assert fake == real


@pytest.fixture
def real_hv() -> Generator[Hypervisor, None, None]:
    hypervisor = Hypervisor(libvirt.open(TEST_URI))
    yield hypervisor
    hypervisor.close()


def test_real_upload_failure_is_reported(real_hv: Hypervisor, tmp_path: Path) -> None:
    """The test driver has no upload support, which exercises the abort path."""
    volume = real_hv.create_volume("vm-pool", "target.img", GIB)
    image = tmp_path / "image"
    image.write_bytes(b"data")
    with pytest.raises(CloudVMError, match=r"Upload of .* to 'target.img' failed"):
        real_hv.upload(volume, image)


def test_real_resize_failure_is_reported(real_hv: Hypervisor) -> None:
    volume = real_hv.create_volume("vm-pool", "target.img", GIB)
    with pytest.raises(CloudVMError, match=r"Cannot resize 'target\.img'"):
        real_hv.resize_volume(volume, 2 * GIB)
