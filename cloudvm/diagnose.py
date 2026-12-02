"""Show how libvirt can discover a VM's network addresses (bin/diagnose-vm-network)."""

from __future__ import annotations

import argparse
import os
from collections.abc import Mapping, Sequence

from cloudvm import CloudVMError, __version__, cli
from cloudvm.config import Settings, load_config
from cloudvm.hypervisor import Hypervisor, default_uri


def report(hypervisor: Hypervisor, settings: Settings, name: str) -> str:
    """Return the diagnosis of one VM as text."""
    lines = [f"VM: {name}"]
    domain = hypervisor.domain(name)
    if domain is None:
        lines += ["  Status: not defined", ""]
        return "\n".join(lines)

    lines.append(f"  State: {hypervisor.state(domain)}")
    agent = "connected" if hypervisor.agent_responds(domain) else "unavailable"
    lines.append(f"  Guest agent: {agent}")

    interfaces = hypervisor.interfaces(domain)
    lines.append("  Interfaces:")
    lines += [f"    {iface.mac}  network={iface.network or '-'}" for iface in interfaces]
    if not interfaces:
        lines.append("    none")

    for source in ("lease", "agent"):
        addresses = hypervisor.addresses(domain, source=source)
        lines.append(f"  Addresses from {source}: {', '.join(addresses) or 'none'}")

    lines.append(f"  DHCP leases on {settings.network}:")
    macs = [iface.mac for iface in interfaces]
    try:
        leases = hypervisor.network_leases(settings.network, macs)
    except CloudVMError as exc:
        lines.append(f"    unavailable ({exc})")
    else:
        lines += [
            f"    {lease.get('mac')}  {lease.get('ipaddr')}/{lease.get('prefix')}  "
            f"{lease.get('hostname') or '-'}"
            for lease in leases
        ]
        if not leases:
            lines.append("    none")
    lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Entry point for bin/diagnose-vm-network."""
    env = os.environ if environ is None else environ

    def run() -> None:
        parser = argparse.ArgumentParser(
            prog="diagnose-vm-network",
            description="Show how libvirt can discover networking for one or more VMs.",
        )
        parser.add_argument("names", nargs="+", metavar="VM", help="VM name")
        parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {__version__}")
        args = parser.parse_args(argv)
        settings = load_config(env).settings
        with Hypervisor.connect(default_uri(env)) as hypervisor:
            for name in args.names:
                print(report(hypervisor, settings, name))

    return cli.run(run)
