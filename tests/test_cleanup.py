"""The integration test's cleanup helpers, against the in-memory test driver."""

from __future__ import annotations

import pytest

from cloudvm.hypervisor import GIB, Hypervisor

from .integration.cleanup import leftover_names, remove_test_vm


def test_leftovers_found_by_domain_and_by_volume(hv: Hypervisor) -> None:
    hv.create_volume("vm-pool", "vm-cloudvm-it-aaa.qcow2", GIB)
    hv.create_volume("vm-pool", "vm-cloudvm-it-bbb-data.qcow2", GIB)
    hv._conn.defineXML(
        "<domain type='test'><name>cloudvm-it-ccc</name><memory>1024</memory>"
        "<os><type>hvm</type></os></domain>"
    )
    assert leftover_names(hv, "vm-pool") == {"cloudvm-it-aaa", "cloudvm-it-bbb", "cloudvm-it-ccc"}


def test_remove_test_vm_removes_volumes_without_domain(hv: Hypervisor) -> None:
    hv.create_volume("vm-pool", "vm-cloudvm-it-aaa.qcow2", GIB)
    hv.create_volume("vm-pool", "vm-cloudvm-it-aaa-data.qcow2", GIB)
    assert remove_test_vm(hv, "vm-pool", "cloudvm-it-aaa") == []
    assert leftover_names(hv, "vm-pool") == set()


def test_remove_test_vm_refuses_other_vms(hv: Hypervisor) -> None:
    with pytest.raises(ValueError, match="not a cloudvm-it"):
        remove_test_vm(hv, "vm-pool", "web")
    assert hv.domain("web") is not None
