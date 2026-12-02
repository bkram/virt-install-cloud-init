"""Shared fixtures."""

from __future__ import annotations

from collections.abc import Generator

import libvirt
import pytest

from .fakes import TEST_URI, FakeTransferHypervisor


@pytest.fixture
def hv() -> Generator[FakeTransferHypervisor, None, None]:
    """Return a hypervisor on a fresh in-memory test driver."""
    hypervisor = FakeTransferHypervisor(libvirt.open(TEST_URI))
    yield hypervisor
    hypervisor.close()


@pytest.fixture
def tool_env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """Return an environment for running a tool's main() against the test driver."""
    return {
        "LIBVIRT_DEFAULT_URI": TEST_URI,
        "XDG_CONFIG_HOME": str(tmp_path_factory.mktemp("xdg")),
    }
