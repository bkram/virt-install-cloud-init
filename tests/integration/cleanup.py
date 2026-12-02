"""Remove VMs and volumes left behind by the integration test.

The test cleans up after itself, but a killed run (Ctrl-C twice, a CI
timeout, a lost SSH session) skips its teardown. Run ``make
integration-clean`` to sweep every ``cloudvm-it-*`` domain and volume.
"""

from __future__ import annotations

import os
import sys

from cloudvm import CloudVMError
from cloudvm.config import load_config
from cloudvm.hypervisor import Hypervisor, default_uri

PREFIX = "cloudvm-it-"


def remove_test_vm(hypervisor: Hypervisor, pool: str, name: str) -> list[str]:
    """Remove one test VM and its volumes; return a message for each step that failed.

    Every step runs even when an earlier one fails, so a failed undefine does
    not leave the volumes behind as well.
    """
    if not name.startswith(PREFIX):
        raise ValueError(f"refusing to remove {name!r}: not a {PREFIX}* test VM")
    problems = []
    try:
        domain = hypervisor.domain(name)
        if domain is not None:
            hypervisor.remove_domain(domain, remove_storage=True)
    except CloudVMError as exc:
        problems.append(str(exc))
    for volume_name in (f"vm-{name}.qcow2", f"vm-{name}-data.qcow2"):
        try:
            volume = hypervisor.volume(pool, volume_name)
            if volume is not None:
                hypervisor.delete_volume(volume)
        except CloudVMError as exc:  # noqa: PERF203 - later steps must still run
            problems.append(str(exc))
    return problems


def leftover_names(hypervisor: Hypervisor, pool: str) -> set[str]:
    """Return the names of test VMs that still have a domain or a volume."""
    names = {dom.name() for dom in hypervisor.domains() if dom.name().startswith(PREFIX)}
    for volume_name in hypervisor.volume_names(pool):
        stem = volume_name.removeprefix("vm-").removesuffix(".qcow2").removesuffix("-data")
        if volume_name.startswith(f"vm-{PREFIX}"):
            names.add(stem)
    return names


def main() -> int:
    """Sweep all leftover test VMs; exit 1 if any could not be removed."""
    pool = load_config(os.environ).settings.pool
    failed = False
    with Hypervisor.connect(default_uri(os.environ)) as hypervisor:
        names = sorted(leftover_names(hypervisor, pool))
        if not names:
            print("No leftover test VMs.")
        for name in names:
            problems = remove_test_vm(hypervisor, pool, name)
            print(f"{name}: {'; '.join(problems) if problems else 'removed'}")
            failed = failed or bool(problems)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
