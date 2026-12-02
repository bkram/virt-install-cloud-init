"""Tests for list-vm-ips, remove-vm and diagnose-vm-network."""

from __future__ import annotations

from pathlib import Path

import pytest

from cloudvm import CloudVMError, diagnose, ips, remove
from cloudvm.config import Settings
from cloudvm.hypervisor import Hypervisor

SETTINGS = Settings(cloud_config=Path("/unused"))


def test_ips_lists_running_vm_with_primary_address(hv: Hypervisor) -> None:
    rows = ips.collect(hv, SETTINGS)
    assert rows == [ips.Row("web", "running", "web.lan", ["192.168.122.3"])]
    table = ips.render(rows).splitlines()
    assert table[0].split() == ["VM", "State", "Hostname", "IP", "Addresses"]
    assert table[2].split() == ["web", "running", "web.lan", "192.168.122.3"]


def test_ips_skips_shut_off_vms(hv: Hypervisor) -> None:
    domain = hv.domain("web")
    assert domain is not None
    domain.destroy()
    assert ips.collect(hv, SETTINGS) == []


def test_ips_shows_pending_without_address() -> None:
    assert ips.render([ips.Row("new", "running", "new.lan", [])]).endswith("pending")


def test_remove_reports_volumes(hv: Hypervisor, capsys: pytest.CaptureFixture[str]) -> None:
    remove.remove(hv, "web")
    out = capsys.readouterr().out
    assert "deleted volume /vm-pool/vm-web.qcow2" in out
    assert "left /elsewhere/not-in-a-pool.img in place" in out


def test_remove_unknown_domain_fails(hv: Hypervisor) -> None:
    with pytest.raises(CloudVMError, match="does not exist"):
        remove.remove(hv, "missing")


def test_remove_requires_domain_option() -> None:
    """remove-vm NAME without -d used to exit 0 without doing anything."""
    with pytest.raises(SystemExit) as exc:
        remove.parse_args(["web"])
    assert exc.value.code == 2


def test_diagnose_report(hv: Hypervisor) -> None:
    text = diagnose.report(hv, SETTINGS, "web")
    assert "State: running" in text
    assert "52:54:00:00:00:01  network=default" in text
    assert "Addresses from lease: 192.168.122.3, 10.0.0.3" in text
    # The test driver has no DHCP lease API; the report says so instead of failing.
    assert "DHCP leases on default:\n    unavailable" in text


def test_diagnose_unknown_vm(hv: Hypervisor) -> None:
    assert "Status: not defined" in diagnose.report(hv, SETTINGS, "missing")
