from __future__ import annotations

import pytest

from cloudvm import CloudVMError
from cloudvm.hypervisor import DEFAULT_URI, GIB, Hypervisor, Interface, default_uri


def test_default_uri_is_the_system_instance() -> None:
    assert default_uri({}) == DEFAULT_URI == "qemu:///system"
    assert default_uri({"LIBVIRT_DEFAULT_URI": "qemu+ssh://h/system"}) == "qemu+ssh://h/system"


def test_connect_failure_is_reported() -> None:
    with pytest.raises(CloudVMError, match="Cannot connect"):
        Hypervisor.connect("test:///nonexistent/node.xml")


def test_missing_pool_is_reported(hv: Hypervisor) -> None:
    with pytest.raises(CloudVMError, match="Storage pool 'nope' not found"):
        hv.check_pool("nope")


def test_volume_lookup(hv: Hypervisor) -> None:
    assert hv.volume("vm-pool", "missing.qcow2") is None
    volume = hv.volume("vm-pool", "vm-web.qcow2")
    assert volume is not None
    assert hv.capacity(volume) == 4 * GIB


def test_create_clone_and_delete_volume(hv: Hypervisor) -> None:
    hv.create_volume("vm-pool", "base.img", 2 * GIB)
    clone = hv.clone_volume("vm-pool", "base.img", "vm-new.qcow2")
    assert clone.name() == "vm-new.qcow2"
    assert clone.path() == "/vm-pool/vm-new.qcow2"
    assert hv.capacity(clone) == 2 * GIB
    hv.delete_volume(clone)
    assert hv.volume("vm-pool", "vm-new.qcow2") is None


def test_clone_of_missing_volume_fails(hv: Hypervisor) -> None:
    with pytest.raises(CloudVMError, match="not found"):
        hv.clone_volume("vm-pool", "missing", "new")


def test_domain_lookup_and_state(hv: Hypervisor) -> None:
    assert hv.domain("missing") is None
    domain = hv.domain("web")
    assert domain is not None
    assert hv.state(domain) == "running"
    domain.destroy()
    assert hv.state(domain) == "shut off"


def test_interfaces_come_from_domain_xml(hv: Hypervisor) -> None:
    domain = hv.domain("web")
    assert domain is not None
    assert hv.interfaces(domain) == [
        Interface(mac="52:54:00:00:00:01", network="default"),
        Interface(mac="52:54:00:00:00:02", network="isolated"),
    ]


def test_addresses_are_filtered_by_network(hv: Hypervisor) -> None:
    domain = hv.domain("web")
    assert domain is not None
    assert hv.addresses(domain, "default") == ["192.168.122.3"]
    assert hv.addresses(domain, "isolated") == ["10.0.0.3"]
    assert sorted(hv.addresses(domain)) == ["10.0.0.3", "192.168.122.3"]


def test_remove_domain_deletes_pool_volumes_only(hv: Hypervisor) -> None:
    domain = hv.domain("web")
    assert domain is not None
    removal = hv.remove_domain(domain, remove_storage=True)
    assert hv.domain("web") is None
    assert removal.deleted == ["/vm-pool/vm-web.qcow2"]
    assert removal.skipped == ["/elsewhere/not-in-a-pool.img"]
    assert hv.volume("vm-pool", "vm-web.qcow2") is None


def test_remove_domain_can_keep_storage(hv: Hypervisor) -> None:
    domain = hv.domain("web")
    assert domain is not None
    removal = hv.remove_domain(domain, remove_storage=False)
    assert removal.deleted == []
    assert hv.domain("web") is None
    assert hv.volume("vm-pool", "vm-web.qcow2") is not None


def test_inactive_pool_is_reported(hv: Hypervisor) -> None:
    hv._conn.storagePoolLookupByName("vm-pool").destroy()
    with pytest.raises(CloudVMError, match="not active"):
        hv.check_pool("vm-pool")


def test_volume_names(hv: Hypervisor) -> None:
    hv.create_volume("vm-pool", "a.img", GIB)
    assert hv.volume_names("vm-pool") == ["a.img", "vm-web.qcow2"]


def test_network_leases_error_is_reported(hv: Hypervisor) -> None:
    """The test driver has no DHCP lease API, which exercises the error path."""
    with pytest.raises(CloudVMError, match="Cannot read DHCP leases"):
        hv.network_leases("default", ["52:54:00:00:00:01"])


def test_remove_domain_finds_disks_by_pool_and_volume(hv: Hypervisor) -> None:
    hv.create_volume("vm-pool", "by-name.qcow2", GIB)
    hv._conn.defineXML(
        "<domain type='test'><name>byvol</name><memory>1024</memory><os><type>hvm</type></os>"
        "<devices><disk type='volume' device='disk'>"
        "<source pool='vm-pool' volume='by-name.qcow2'/><target dev='vda'/>"
        "</disk></devices></domain>"
    )
    domain = hv.domain("byvol")
    assert domain is not None
    removal = hv.remove_domain(domain, remove_storage=True)
    assert removal.deleted == ["/vm-pool/by-name.qcow2"]
    assert hv.volume("vm-pool", "by-name.qcow2") is None
