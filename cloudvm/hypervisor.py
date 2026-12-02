"""Thin wrapper around the libvirt Python bindings.

Every libvirt call the tools make goes through :class:`Hypervisor`. The rest
of the code deals in plain Python values and :class:`CloudVMError`, and the
tests run this module against libvirt's in-memory test driver.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Literal

try:
    import libvirt
except ImportError as exc:  # pragma: no cover - depends on the host
    raise ImportError(
        "The libvirt Python bindings are missing. Install python3-libvirt and run "
        "the tools with /usr/bin/python3."
    ) from exc

from cloudvm import CloudVMError

DEFAULT_URI = "qemu:///system"
GIB = 1024**3

_STATE_NAMES = {
    libvirt.VIR_DOMAIN_NOSTATE: "no state",
    libvirt.VIR_DOMAIN_RUNNING: "running",
    libvirt.VIR_DOMAIN_BLOCKED: "blocked",
    libvirt.VIR_DOMAIN_PAUSED: "paused",
    libvirt.VIR_DOMAIN_SHUTDOWN: "in shutdown",
    libvirt.VIR_DOMAIN_SHUTOFF: "shut off",
    libvirt.VIR_DOMAIN_CRASHED: "crashed",
    libvirt.VIR_DOMAIN_PMSUSPENDED: "pmsuspended",
}
_ADDRESS_SOURCES = {
    "lease": libvirt.VIR_DOMAIN_INTERFACE_ADDRESSES_SRC_LEASE,
    "agent": libvirt.VIR_DOMAIN_INTERFACE_ADDRESSES_SRC_AGENT,
}
_UPLOAD_CHUNK = 4 * 1024 * 1024


def _ignore_libvirt_error(_ctx: object, _error: object) -> None:
    """Drop libvirt's own stderr report; errors surface as exceptions instead."""


libvirt.registerErrorHandler(_ignore_libvirt_error, None)


def default_uri(environ: Mapping[str, str]) -> str:
    """Return the connection URI: ``LIBVIRT_DEFAULT_URI`` or the system instance.

    libvirt itself would default a non-root user to ``qemu:///session``, which
    has neither the ``default`` network nor the shared storage pool, and the
    resulting "pool not found" error hides the real cause.
    """
    return environ.get("LIBVIRT_DEFAULT_URI") or DEFAULT_URI


@contextmanager
def _errors(what: str) -> Generator[None, None, None]:
    """Turn a libvirtError into a CloudVMError that says what was being done."""
    try:
        yield
    except libvirt.libvirtError as exc:
        raise CloudVMError(f"{what}: {exc.get_error_message()}") from exc


def _is_missing(exc: libvirt.libvirtError, code: int) -> bool:
    return exc.get_error_code() == code


@dataclass(frozen=True)
class Interface:
    """A domain network interface as defined in its XML."""

    mac: str
    network: str | None


@dataclass(frozen=True)
class Removal:
    """What :meth:`Hypervisor.remove_domain` did with the domain's disks."""

    deleted: list[str]
    skipped: list[str]


class Hypervisor:
    """A libvirt connection with the operations the tools need."""

    def __init__(self, conn: libvirt.virConnect) -> None:
        """Wrap an open connection; use :meth:`connect` to open one."""
        self._conn = conn

    @classmethod
    def connect(cls, uri: str) -> Hypervisor:
        """Open a read-write connection to ``uri``."""
        with _errors(f"Cannot connect to libvirt at {uri}"):
            return cls(libvirt.open(uri))

    def close(self) -> None:
        """Close the connection."""
        self._conn.close()

    def __enter__(self) -> Hypervisor:
        """Return self, so the connection closes at the end of a with block."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Close the connection."""
        self.close()

    @property
    def uri(self) -> str:
        """Return the URI of the open connection."""
        return self._conn.getURI()

    # ---------------------------------------------------------------- storage

    def _pool(self, name: str) -> libvirt.virStoragePool:
        try:
            pool = self._conn.storagePoolLookupByName(name)
        except libvirt.libvirtError as exc:
            if _is_missing(exc, libvirt.VIR_ERR_NO_STORAGE_POOL):
                raise CloudVMError(
                    f"Storage pool '{name}' not found on {self.uri}. "
                    "Create it (see README.md) or fix VMPOOL in launch-vm.ini."
                ) from exc
            raise CloudVMError(f"Cannot look up pool '{name}': {exc}") from exc
        if not pool.isActive():
            raise CloudVMError(f"Storage pool '{name}' is not active. Run: virsh pool-start {name}")
        return pool

    def check_pool(self, name: str) -> None:
        """Raise CloudVMError unless the pool exists and is active."""
        self._pool(name)

    def refresh_pool(self, name: str) -> None:
        """Re-read the pool from disk, so sizes of uploaded volumes are current."""
        with _errors(f"Cannot refresh pool '{name}'"):
            self._pool(name).refresh(0)

    def volume(self, pool: str, name: str) -> libvirt.virStorageVol | None:
        """Return the volume, or None if the pool has no volume of that name."""
        try:
            return self._pool(pool).storageVolLookupByName(name)
        except libvirt.libvirtError as exc:
            if _is_missing(exc, libvirt.VIR_ERR_NO_STORAGE_VOL):
                return None
            raise CloudVMError(f"Cannot look up volume '{name}': {exc}") from exc

    def volume_names(self, pool: str) -> list[str]:
        """Return the names of all volumes in the pool, sorted."""
        with _errors(f"Cannot list volumes of pool '{pool}'"):
            return sorted(self._pool(pool).listVolumes())

    def create_volume(
        self, pool: str, name: str, capacity: int, fmt: str = "qcow2"
    ) -> libvirt.virStorageVol:
        """Create an empty volume of ``capacity`` bytes."""
        volume = ET.Element("volume")
        ET.SubElement(volume, "name").text = name
        ET.SubElement(volume, "capacity", unit="bytes").text = str(capacity)
        target = ET.SubElement(volume, "target")
        ET.SubElement(target, "format", type=fmt)
        with _errors(f"Cannot create volume '{name}' in pool '{pool}'"):
            return self._pool(pool).createXML(ET.tostring(volume, encoding="unicode"), 0)

    def clone_volume(self, pool: str, source: str, new_name: str) -> libvirt.virStorageVol:
        """Copy volume ``source`` to ``new_name`` in the same pool, as virsh vol-clone does."""
        original = self.volume(pool, source)
        if original is None:
            raise CloudVMError(f"Volume '{source}' not found in pool '{pool}'.")
        root = ET.fromstring(original.XMLDesc(0))
        name = root.find("name")
        if name is None:
            raise CloudVMError(f"Volume '{source}' has no name in its XML.")
        name.text = new_name
        # The key and path identify the original; libvirt derives new ones.
        _remove_child(root, "key")
        target = root.find("target")
        if target is not None:
            _remove_child(target, "path")
        with _errors(f"Cannot clone '{source}' to '{new_name}'"):
            return self._pool(pool).createXMLFrom(
                ET.tostring(root, encoding="unicode"), original, 0
            )

    def upload(self, volume: libvirt.virStorageVol, path: Path) -> None:
        """Replace the volume's contents with the file at ``path``."""
        size = path.stat().st_size
        stream = self._conn.newStream(0)
        with _errors(f"Upload of {path} to '{volume.name()}' failed"):
            try:
                volume.upload(stream, 0, size, 0)
                with path.open("rb") as handle:
                    stream.sendAll(_read_chunk, handle)
                stream.finish()
            except BaseException:
                stream.abort()
                raise

    def resize_volume(self, volume: libvirt.virStorageVol, capacity: int) -> None:
        """Grow the volume to ``capacity`` bytes."""
        with _errors(f"Cannot resize '{volume.name()}'"):
            volume.resize(capacity, 0)

    @staticmethod
    def capacity(volume: libvirt.virStorageVol) -> int:
        """Return the volume's virtual size in bytes."""
        with _errors(f"Cannot read size of '{volume.name()}'"):
            return int(volume.info()[1])

    @staticmethod
    def delete_volume(volume: libvirt.virStorageVol) -> None:
        """Delete the volume and its data."""
        with _errors(f"Cannot delete volume '{volume.name()}'"):
            volume.delete(0)

    # ---------------------------------------------------------------- domains

    def domain(self, name: str) -> libvirt.virDomain | None:
        """Return the domain, or None if no domain has that name."""
        try:
            return self._conn.lookupByName(name)
        except libvirt.libvirtError as exc:
            if _is_missing(exc, libvirt.VIR_ERR_NO_DOMAIN):
                return None
            raise CloudVMError(f"Cannot look up domain '{name}': {exc}") from exc

    def domains(self) -> list[libvirt.virDomain]:
        """Return every defined domain, sorted by name."""
        with _errors("Cannot list domains"):
            return sorted(self._conn.listAllDomains(0), key=lambda dom: dom.name())

    @staticmethod
    def state(domain: libvirt.virDomain) -> str:
        """Return the domain state in virsh's wording, such as 'running' or 'shut off'."""
        with _errors(f"Cannot read state of '{domain.name()}'"):
            code = domain.state()[0]
        return _STATE_NAMES.get(code, "unknown")

    def remove_domain(self, domain: libvirt.virDomain, *, remove_storage: bool) -> Removal:
        """Stop and undefine the domain, optionally deleting its disk volumes.

        Only disks that belong to a libvirt storage pool are deleted, as with
        ``virsh undefine --remove-all-storage``; other paths are reported as
        skipped. Volumes are looked up before the domain is undefined, because
        the disk list is gone afterwards.
        """
        name = domain.name()
        volumes: list[libvirt.virStorageVol] = []
        skipped: list[str] = []
        if remove_storage:
            for disk in self._disk_sources(domain):
                volume = self._volume_for_disk(disk)
                if volume is None:
                    skipped.append(disk.get("file") or disk.get("dev") or disk.get("volume") or "?")
                else:
                    volumes.append(volume)

        with _errors(f"Cannot stop '{name}'"):
            if domain.isActive():
                domain.destroy()
        with _errors(f"Cannot undefine '{name}'"):
            try:
                domain.undefineFlags(libvirt.VIR_DOMAIN_UNDEFINE_NVRAM)
            except libvirt.libvirtError:
                # Older drivers reject the flag; the domain then has no NVRAM to remove.
                domain.undefine()

        deleted = []
        for volume in volumes:
            deleted.append(volume.path())
            self.delete_volume(volume)
        return Removal(deleted=deleted, skipped=skipped)

    @staticmethod
    def _disk_sources(domain: libvirt.virDomain) -> list[ET.Element]:
        root = ET.fromstring(domain.XMLDesc(0))
        sources = []
        for disk in root.findall("./devices/disk[@device='disk']"):
            source = disk.find("source")
            if source is not None:
                sources.append(source)
        return sources

    def _volume_for_disk(self, source: ET.Element) -> libvirt.virStorageVol | None:
        try:
            if source.get("pool") and source.get("volume"):
                pool = self._conn.storagePoolLookupByName(source.get("pool"))
                return pool.storageVolLookupByName(source.get("volume"))
            path = source.get("file") or source.get("dev")
            return self._conn.storageVolLookupByPath(path) if path else None
        except libvirt.libvirtError:
            return None

    @staticmethod
    def interfaces(domain: libvirt.virDomain) -> list[Interface]:
        """Return the domain's network interfaces from its XML."""
        root = ET.fromstring(domain.XMLDesc(0))
        found = []
        for iface in root.findall("./devices/interface"):
            mac = iface.find("mac")
            source = iface.find("source")
            if mac is None or mac.get("address") is None:
                continue
            found.append(
                Interface(
                    mac=mac.get("address", "").lower(),
                    network=source.get("network") if source is not None else None,
                )
            )
        return found

    def addresses(
        self,
        domain: libvirt.virDomain,
        network: str | None = None,
        source: Literal["lease", "agent"] = "lease",
    ) -> list[str]:
        """Return the domain's IP addresses, optionally only those on ``network``.

        Addresses are matched to the domain by MAC address. Leases of a
        destroyed VM with the same name are therefore never reported, unlike a
        match on hostname.
        """
        macs = {
            iface.mac
            for iface in self.interfaces(domain)
            if network is None or iface.network == network
        }
        try:
            reported = domain.interfaceAddresses(_ADDRESS_SOURCES[source], 0)
        except libvirt.libvirtError:
            return []
        found = []
        for details in (reported or {}).values():
            if (details.get("hwaddr") or "").lower() not in macs:
                continue
            found.extend(addr["addr"] for addr in details.get("addrs") or [])
        return found

    def network_leases(self, network: str, macs: list[str]) -> list[dict[str, Any]]:
        """Return the DHCP leases of ``network`` that belong to one of ``macs``."""
        with _errors(f"Cannot read DHCP leases of network '{network}'"):
            net = self._conn.networkLookupByName(network)
            leases = net.DHCPLeases()
        wanted = {mac.lower() for mac in macs}
        return [lease for lease in leases if (lease.get("mac") or "").lower() in wanted]

    @staticmethod
    def agent_responds(domain: libvirt.virDomain, timeout: int = 5) -> bool:
        """Return True if the QEMU guest agent in the domain answers a ping."""
        try:
            import libvirt_qemu  # noqa: PLC0415 - only needed here, and QEMU-specific
        except ImportError:  # pragma: no cover - ships with python3-libvirt
            return False
        try:
            libvirt_qemu.qemuAgentCommand(domain, '{"execute":"guest-ping"}', timeout, 0)
        except libvirt.libvirtError:
            return False
        return True


def _remove_child(parent: ET.Element, tag: str) -> None:
    child = parent.find(tag)
    if child is not None:
        parent.remove(child)


def _read_chunk(_stream: object, nbytes: int, handle: BinaryIO) -> bytes:
    return handle.read(min(nbytes, _UPLOAD_CHUNK))
