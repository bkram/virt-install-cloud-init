"""Remove a VM and the storage volumes of its disks (bin/remove-vm)."""

from __future__ import annotations

import argparse
import os
from collections.abc import Mapping, Sequence

from cloudvm import CloudVMError, __version__, cli
from cloudvm.hypervisor import Hypervisor, default_uri


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        prog="remove-vm",
        description="Stop and undefine a VM and delete the pool volumes of its disks.",
    )
    parser.add_argument(
        "-d", dest="domain", metavar="DOMAIN", required=True, help="name of the VM to remove"
    )
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def remove(hypervisor: Hypervisor, name: str) -> None:
    """Remove the VM, printing which volumes were deleted and which were left."""
    domain = hypervisor.domain(name)
    if domain is None:
        raise CloudVMError(f"The domain '{name}' does not exist on {hypervisor.uri}.")
    removal = hypervisor.remove_domain(domain, remove_storage=True)
    print(f"Domain '{name}' removed.")
    for path in removal.deleted:
        print(f"  deleted volume {path}")
    for path in removal.skipped:
        print(f"  left {path} in place: it is not in a storage pool")


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Entry point for bin/remove-vm."""
    env = os.environ if environ is None else environ

    def run() -> None:
        args = parse_args(argv)
        with Hypervisor.connect(default_uri(env)) as hypervisor:
            remove(hypervisor, args.domain)

    return cli.run(run)
