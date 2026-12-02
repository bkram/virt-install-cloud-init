"""Test doubles shared by several test modules."""

from __future__ import annotations

from pathlib import Path

import libvirt

from cloudvm.hypervisor import Hypervisor

DATA = Path(__file__).parent / "data"
# libvirt's in-memory test driver, loaded from a fixture file. Every connection
# starts from that file's state and touches nothing on the host.
TEST_URI = f"test://{DATA / 'testnode.xml'}"


class FakeTransferHypervisor(Hypervisor):
    """The test driver cannot upload or resize volumes; record those calls instead.

    tests/test_fakes.py checks that these overrides keep the real signatures.
    """

    def __init__(self, conn: libvirt.virConnect) -> None:
        super().__init__(conn)
        self.uploads: list[tuple[str, bytes]] = []
        self.resizes: list[tuple[str, int]] = []
        self.fail_upload = False

    def upload(self, volume: libvirt.virStorageVol, path: Path) -> None:
        if self.fail_upload:
            raise KeyboardInterrupt  # the worst case: an interrupted upload
        self.uploads.append((volume.name(), path.read_bytes()))

    def resize_volume(self, volume: libvirt.virStorageVol, capacity: int) -> None:
        self.resizes.append((volume.name(), capacity))
