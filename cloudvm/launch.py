"""Create a VM from a cloud image and let cloud-init configure it (bin/launch-vm)."""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from cloudvm import CloudVMError, __version__, cli, image
from cloudvm.config import Distribution, Settings, load_config
from cloudvm.hypervisor import GIB, Hypervisor, default_uri

VM_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# virsh vol-create-as used 10G for the base volume; the upload replaces the
# contents and a pool refresh then reports the image's real virtual size.
_BASE_VOLUME_CAPACITY = 10 * GIB

Runner = Callable[..., subprocess.CompletedProcess[Any]]


@dataclass(frozen=True)
class Options:
    """What the user asked for on the command line."""

    name: str
    distribution: str
    vcpus: int
    memory: int
    size: int | None = None
    extra_size: int | None = None
    secondary_network: str | None = None
    noreboot: bool = False
    fetch: bool = False
    recreate: bool = False


def _positive_int(value: str) -> int:
    if not value.isdigit() or int(value) <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive integer, got {value!r}")
    return int(value)


def _vm_name(value: str) -> str:
    if not VM_NAME.match(value):
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a valid hostname (use a-z, 0-9 and '-', max 63 characters)"
        )
    return value


def parse_args(argv: Sequence[str] | None, settings: Settings) -> Options:
    """Parse the command line, using ``settings`` for defaults."""
    parser = argparse.ArgumentParser(
        prog="launch-vm",
        description="Deploy a cloud image to a libvirt-managed hypervisor.",
    )
    parser.add_argument(
        "-d",
        dest="distribution",
        metavar="DISTRIB",
        required=True,
        help="distribution, a section of distributions.ini or launch-vm.ini (e.g. ubuntu24.04)",
    )
    parser.add_argument(
        "-n",
        dest="name",
        metavar="NAME",
        required=True,
        type=_vm_name,
        help="VM name, also used as hostname",
    )
    parser.add_argument(
        "-c",
        dest="vcpus",
        metavar="VCPUS",
        type=_positive_int,
        default=settings.vcpus,
        help="number of CPUs (default: %(default)s)",
    )
    parser.add_argument(
        "-m",
        dest="memory",
        metavar="MEM",
        type=_positive_int,
        default=settings.memory,
        help="memory in MB (default: %(default)s)",
    )
    parser.add_argument(
        "-s",
        dest="size",
        metavar="SIZE",
        type=_positive_int,
        help="root disk size in GB (default: the cloud image's own size, often only 2-4 GB)",
    )
    parser.add_argument(
        "-a",
        dest="extra_size",
        metavar="SIZE",
        type=_positive_int,
        help="add a data disk of SIZE GB",
    )
    parser.add_argument(
        "-N",
        dest="secondary_network",
        metavar="NETWORK",
        help="attach a second NIC to libvirt network NETWORK",
    )
    parser.add_argument(
        "-S",
        dest="noreboot",
        action="store_true",
        help="leave the VM shut off when cloud-init has finished",
    )
    parser.add_argument(
        "-f",
        dest="fetch",
        action="store_true",
        help="download the base image again even if it exists",
    )
    parser.add_argument(
        "-r",
        dest="recreate",
        action="store_true",
        help="destroy an existing VM of the same name and its volumes first",
    )
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    return Options(**vars(args))


def virt_install_command(  # noqa: PLR0913 - one argument per input to the command line
    *,
    virt_install: str,
    uri: str,
    options: Options,
    settings: Settings,
    distribution: Distribution,
    vm_volume: str,
    extra_volume: str | None,
    user_data: Path,
    meta_data: Path,
) -> list[str]:
    """Return the virt-install command line for this VM.

    virt-install is run with this interpreter rather than through its
    ``#!/usr/bin/env python3`` line, so an active virtual environment without
    the ``gi`` bindings cannot break it.
    """
    pool = settings.pool
    command = [
        sys.executable,
        virt_install,
        "--connect",
        uri,
        "--name",
        options.name,
        "--memory",
        str(options.memory),
        "--vcpus",
        str(options.vcpus),
        "--cpu",
        "host-model",
        "--disk",
        f"vol={pool}/{vm_volume},bus=virtio,format=qcow2",
    ]
    if extra_volume:
        command += ["--disk", f"vol={pool}/{extra_volume},bus=virtio,format=qcow2"]
    command += [
        "--os-variant",
        distribution.os_variant,
        "--network",
        f"network={settings.network},model=virtio",
    ]
    if options.secondary_network:
        command += ["--network", f"network={options.secondary_network},model=virtio"]
    command += [
        "--virt-type",
        "kvm",
        "--import",
        "--cloud-init",
        f"user-data={user_data},meta-data={meta_data}",
        # virt-install boots with the cloud-init ISO attached, waits for
        # cloud-init to power the VM off, then restarts it without the ISO.
        "--wait",
        str(settings.wait_minutes),
    ]
    if options.noreboot:
        command.append("--noreboot")
    command.append("--noautoconsole")
    if distribution.console:
        command += ["--console", distribution.console]
    command += [
        "--video",
        "none",
        f"--qemu-commandline=-smbios type=1,serial=ds=nocloud;h={options.name}.{settings.domain}",
    ]
    return command


class Launcher:
    """Carry out one launch: import the base image, prepare volumes, run virt-install."""

    def __init__(  # noqa: PLR0913 - collaborators are injected so tests can replace them
        self,
        hypervisor: Hypervisor,
        settings: Settings,
        distribution: Distribution,
        options: Options,
        cloud_config: Path,
        *,
        runner: Runner = subprocess.run,
        downloader: Callable[..., int] = image.download,
        lock_dir: Path | None = None,
        out: TextIO = sys.stdout,
    ) -> None:
        """Store what the launch needs; nothing is touched until :meth:`run`."""
        self.hv = hypervisor
        self.settings = settings
        self.distribution = distribution
        self.options = options
        self.cloud_config = cloud_config
        self.runner = runner
        self.downloader = downloader
        self.lock_dir = lock_dir
        self.out = out

    def say(self, message: str) -> None:
        """Print a progress message."""
        print(message, file=self.out)

    def run(self) -> None:
        """Build the VM. Every check that can fail runs before storage is changed."""
        self.check_cloud_config()
        virt_install = find_virt_install()
        self.hv.check_pool(self.settings.pool)
        self.remove_existing_domain()

        self.import_base_image()
        self.check_resize()
        vm_volume = self.clone_root_volume()
        extra_volume = self.create_extra_volume()
        self.install(virt_install, vm_volume, extra_volume)

        if self.options.noreboot:
            self.say(
                f"VM '{self.options.name}' is shut off. "
                f"Start it with: virsh start {self.options.name}"
            )
        else:
            self.say(f"VM '{self.options.name}' has been restarted and is running.")

    def check_cloud_config(self) -> None:
        """Require the cloud-config file and warn if it never powers the VM off."""
        if not self.cloud_config.is_file():
            raise CloudVMError(f"Cloud-init config file '{self.cloud_config}' not found.")
        text = self.cloud_config.read_text(encoding="utf-8")
        if not re.search(r"^power_state:", text, re.MULTILINE):
            print(
                f"Warning: {self.cloud_config} has no 'power_state' section. The VM will "
                f"not power itself off, so this run will wait "
                f"{self.settings.wait_minutes} minutes and fail.",
                file=sys.stderr,
            )

    def remove_existing_domain(self) -> None:
        """Stop if the VM exists, unless -r asked to rebuild it."""
        domain = self.hv.domain(self.options.name)
        if domain is None:
            return
        if not self.options.recreate:
            raise CloudVMError(
                f"The VM '{self.options.name}' already exists. Use -r to rebuild it."
            )
        self.say(f"Recreate: removing existing VM '{self.options.name}'...")
        self.hv.remove_domain(domain, remove_storage=False)

    def import_base_image(self) -> None:
        """Download and upload the base image unless the pool already has it."""
        pool, source = self.settings.pool, self.distribution.source
        with image.base_image_lock(pool, source, lock_dir=self.lock_dir, out=self.out):
            existing = self.hv.volume(pool, source)
            if existing is not None and self.options.fetch:
                self.say(f"Deleting existing base image '{source}'...")
                self.hv.delete_volume(existing)
                existing = None
            if existing is not None:
                self.say(f"Base image '{source}' already exists. Skipping import.")
                return

            with tempfile.TemporaryDirectory(prefix="cloudimg-") as tmp:
                downloaded = Path(tmp) / source
                size = self.downloader(self.distribution.url, downloaded, out=self.out)
                self.say(f"Creating volume '{source}' in pool '{pool}'...")
                volume = self.hv.create_volume(pool, source, max(size, _BASE_VOLUME_CAPACITY))
                try:
                    self.hv.upload(volume, downloaded)
                except BaseException:
                    # A half-written base image would be reused by every later
                    # run, so it must not survive a failed or interrupted upload.
                    self.say(f"Removing incomplete volume '{source}'...")
                    self.hv.delete_volume(volume)
                    raise
            self.hv.refresh_pool(pool)

    def check_resize(self) -> None:
        """Refuse a root disk smaller than the image, before anything is cloned."""
        if self.options.size is None:
            return
        base = self.hv.volume(self.settings.pool, self.distribution.source)
        if base is None:
            raise CloudVMError(f"Base image '{self.distribution.source}' disappeared.")
        capacity = self.hv.capacity(base)
        if self.options.size * GIB < capacity:
            raise CloudVMError(
                f"Disk size {self.options.size}G is smaller than the base image "
                f"({capacity / GIB:.1f}G). Disks can only grow."
            )

    def _claim_volume_name(self, name: str) -> None:
        existing = self.hv.volume(self.settings.pool, name)
        if existing is None:
            return
        if not self.options.recreate:
            raise CloudVMError(f"Volume '{name}' already exists. Use -r to recreate it.")
        self.say(f"Recreate: deleting volume '{name}'...")
        self.hv.delete_volume(existing)

    def clone_root_volume(self) -> str:
        """Clone the base image into the VM's root volume and grow it if asked."""
        name = f"vm-{self.options.name}.qcow2"
        self._claim_volume_name(name)
        self.say(f"Cloning '{self.distribution.source}' to '{name}'...")
        volume = self.hv.clone_volume(self.settings.pool, self.distribution.source, name)
        if self.options.size is not None:
            self.say(f"Resizing volume '{name}' to {self.options.size}G...")
            self.hv.resize_volume(volume, self.options.size * GIB)
        return name

    def create_extra_volume(self) -> str | None:
        """Create the data disk requested with -a."""
        if self.options.extra_size is None:
            return None
        name = f"vm-{self.options.name}-data.qcow2"
        self._claim_volume_name(name)
        self.say(f"Creating additional volume '{name}' ({self.options.extra_size}G)...")
        self.hv.create_volume(self.settings.pool, name, self.options.extra_size * GIB)
        return name

    def install(self, virt_install: str, vm_volume: str, extra_volume: str | None) -> None:
        """Run virt-install and wait for cloud-init to finish."""
        fd, meta_name = tempfile.mkstemp(prefix="meta-data-")
        meta_data = Path(meta_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(f"instance-id: iid-{self.options.name}\n")
                handle.write(f"local-hostname: {self.options.name}\n")
            command = virt_install_command(
                virt_install=virt_install,
                uri=self.hv.uri,
                options=self.options,
                settings=self.settings,
                distribution=self.distribution,
                vm_volume=vm_volume,
                extra_volume=extra_volume,
                user_data=self.cloud_config,
                meta_data=meta_data,
            )
            # Our messages must reach a pipe before virt-install's own output.
            self.out.flush()
            result = self.runner(command, check=False)
        finally:
            meta_data.unlink(missing_ok=True)
        if result.returncode != 0:
            raise CloudVMError(
                f"virt-install failed with exit status {result.returncode}. "
                f"Fix the cause and rerun with -r to rebuild '{self.options.name}'."
            )


def find_virt_install() -> str:
    """Return the path of virt-install, checking this interpreter can run it."""
    path = shutil.which("virt-install")
    if path is None:
        raise CloudVMError("virt-install not found. Install the virtinst package.")
    if importlib.util.find_spec("gi") is None:
        raise CloudVMError(
            f"{sys.executable} cannot import 'gi', which virt-install needs. "
            "Install python3-gi, or run this tool with /usr/bin/python3."
        )
    return path


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Entry point for bin/launch-vm."""
    env = os.environ if environ is None else environ

    def launch() -> None:
        config = load_config(env)
        settings = config.settings
        if env.get("LAUNCH_VM_INI"):
            print(f"Using custom launch-vm.ini: {env['LAUNCH_VM_INI']}")
        options = parse_args(argv, settings)
        distribution = config.distribution(options.distribution)
        cloud_config = Path(env.get("CLOUD_CONFIG") or settings.cloud_config)
        uri = default_uri(env)
        print(f"Using libvirt connection: {uri}")
        with Hypervisor.connect(uri) as hypervisor:
            Launcher(hypervisor, settings, distribution, options, cloud_config).run()

    return cli.run(launch)
