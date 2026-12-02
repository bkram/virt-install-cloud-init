from __future__ import annotations

import io
import subprocess
from pathlib import Path
from typing import Any

import pytest

from cloudvm import CloudVMError
from cloudvm.config import Distribution, Settings
from cloudvm.hypervisor import GIB
from cloudvm.launch import Launcher, Options, parse_args, virt_install_command

from .fakes import FakeTransferHypervisor

SETTINGS = Settings(cloud_config=Path("/unused"), pool="vm-pool", wait_minutes=20)
DISTRO = Distribution(
    name="ubuntu24.04",
    url="https://example.org/noble.img",
    source="source-ubuntu24.04.img",
    os_variant="ubuntu24.04",
    console="pty,target_type=virtio",
)


class Recorder:
    """Stand-in for subprocess.run that records virt-install command lines."""

    def __init__(self, returncode: int = 0) -> None:
        self.commands: list[list[str]] = []
        self.returncode = returncode

    def __call__(self, command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        meta = next(c for c in command if c.startswith("user-data=")).split("meta-data=")[1]
        assert "local-hostname:" in Path(meta).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode)


class Downloads:
    """Stand-in for image.download."""

    def __init__(self, fail: bool = False) -> None:
        self.urls: list[str] = []
        self.fail = fail

    def __call__(self, url: str, dest: Path, **_kwargs: Any) -> int:
        self.urls.append(url)
        if self.fail:
            raise CloudVMError(f"Download of {url} failed: HTTP Error 404")
        dest.write_bytes(b"QFI\xfb image")
        return dest.stat().st_size


@pytest.fixture
def cloud_config(tmp_path: Path) -> Path:
    path = tmp_path / "cloud-config.yml"
    path.write_text("#cloud-config\npower_state:\n  mode: poweroff\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _virt_install_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cloudvm.launch.find_virt_install", lambda: "/usr/bin/virt-install")


def options(**overrides: Any) -> Options:
    values: dict[str, Any] = {
        "name": "t1",
        "distribution": "ubuntu24.04",
        "vcpus": 2,
        "memory": 2048,
    }
    values.update(overrides)
    return Options(**values)


def launcher(  # noqa: PLR0913 - test helper mirrors Launcher's collaborators
    hv: FakeTransferHypervisor,
    cloud_config: Path,
    tmp_path: Path,
    *,
    opts: Options | None = None,
    runner: Recorder | None = None,
    downloads: Downloads | None = None,
) -> Launcher:
    return Launcher(
        hv,
        SETTINGS,
        DISTRO,
        opts or options(),
        cloud_config,
        runner=runner or Recorder(),
        downloader=downloads or Downloads(),
        lock_dir=tmp_path,
        out=io.StringIO(),
    )


def volumes(hv: FakeTransferHypervisor) -> set[str]:
    return {
        name
        for name in ("source-ubuntu24.04.img", "vm-t1.qcow2", "vm-t1-data.qcow2")
        if hv.volume("vm-pool", name) is not None
    }


def test_full_launch(hv: FakeTransferHypervisor, cloud_config: Path, tmp_path: Path) -> None:
    runner = Recorder()
    launcher(hv, cloud_config, tmp_path, opts=options(size=32, extra_size=10), runner=runner).run()

    assert volumes(hv) == {"source-ubuntu24.04.img", "vm-t1.qcow2", "vm-t1-data.qcow2"}
    assert hv.uploads == [("source-ubuntu24.04.img", b"QFI\xfb image")]
    assert hv.resizes == [("vm-t1.qcow2", 32 * GIB)]
    (command,) = runner.commands
    assert "--wait" in command
    assert command[command.index("--wait") + 1] == "20"
    assert "--noreboot" not in command
    assert command[command.index("--connect") + 1] == hv.uri


def test_noreboot_flag(hv: FakeTransferHypervisor, cloud_config: Path, tmp_path: Path) -> None:
    runner = Recorder()
    launcher(hv, cloud_config, tmp_path, opts=options(noreboot=True), runner=runner).run()
    assert "--noreboot" in runner.commands[0]


def test_failed_download_changes_nothing(
    hv: FakeTransferHypervisor, cloud_config: Path, tmp_path: Path
) -> None:
    runner = Recorder()
    with pytest.raises(CloudVMError, match="404"):
        launcher(hv, cloud_config, tmp_path, runner=runner, downloads=Downloads(fail=True)).run()
    assert volumes(hv) == set()
    assert runner.commands == []


def test_interrupted_upload_leaves_no_base_volume(
    hv: FakeTransferHypervisor, cloud_config: Path, tmp_path: Path
) -> None:
    """A half-uploaded base volume used to be reused by every later run."""
    hv.fail_upload = True
    with pytest.raises(KeyboardInterrupt):
        launcher(hv, cloud_config, tmp_path).run()
    assert volumes(hv) == set()


def test_existing_base_image_is_reused(
    hv: FakeTransferHypervisor, cloud_config: Path, tmp_path: Path
) -> None:
    hv.create_volume("vm-pool", DISTRO.source, 3 * GIB)
    downloads = Downloads()
    launcher(hv, cloud_config, tmp_path, downloads=downloads).run()
    assert downloads.urls == []


def test_fetch_replaces_existing_base_image(
    hv: FakeTransferHypervisor, cloud_config: Path, tmp_path: Path
) -> None:
    hv.create_volume("vm-pool", DISTRO.source, 3 * GIB)
    downloads = Downloads()
    launcher(hv, cloud_config, tmp_path, opts=options(fetch=True), downloads=downloads).run()
    assert downloads.urls == [DISTRO.url]


def test_disk_smaller_than_image_is_refused_before_cloning(
    hv: FakeTransferHypervisor, cloud_config: Path, tmp_path: Path
) -> None:
    hv.create_volume("vm-pool", DISTRO.source, 3 * GIB)
    with pytest.raises(CloudVMError, match="smaller than the base image"):
        launcher(hv, cloud_config, tmp_path, opts=options(size=2)).run()
    assert volumes(hv) == {DISTRO.source}


def test_existing_vm_volume_needs_recreate(
    hv: FakeTransferHypervisor, cloud_config: Path, tmp_path: Path
) -> None:
    hv.create_volume("vm-pool", "vm-t1.qcow2", GIB)
    with pytest.raises(CloudVMError, match="Use -r"):
        launcher(hv, cloud_config, tmp_path).run()
    launcher(hv, cloud_config, tmp_path, opts=options(recreate=True)).run()


def test_existing_domain_needs_recreate(
    hv: FakeTransferHypervisor, cloud_config: Path, tmp_path: Path
) -> None:
    with pytest.raises(CloudVMError, match="already exists"):
        launcher(hv, cloud_config, tmp_path, opts=options(name="web")).run()
    launcher(hv, cloud_config, tmp_path, opts=options(name="web", recreate=True)).run()
    assert hv.domain("web") is None  # removed; the stub virt-install defines nothing


def test_virt_install_failure_is_reported(
    hv: FakeTransferHypervisor, cloud_config: Path, tmp_path: Path
) -> None:
    with pytest.raises(CloudVMError, match="exit status 1"):
        launcher(hv, cloud_config, tmp_path, runner=Recorder(returncode=1)).run()


def test_missing_cloud_config(hv: FakeTransferHypervisor, tmp_path: Path) -> None:
    with pytest.raises(CloudVMError, match="not found"):
        launcher(hv, tmp_path / "missing.yml", tmp_path).run()


def test_cloud_config_without_power_state_warns(
    hv: FakeTransferHypervisor, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "cc.yml"
    config.write_text("#cloud-config\n", encoding="utf-8")
    launcher(hv, config, tmp_path).run()
    assert "no 'power_state' section" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["-d", "ubuntu24.04", "-n", "a,b"],
        ["-d", "ubuntu24.04", "-n", "Upper"],
        ["-d", "ubuntu24.04", "-n", "x" * 64],
        ["-d", "ubuntu24.04", "-n", "ok", "-s", "32G"],
        ["-d", "ubuntu24.04", "-n", "ok", "-c", "0"],
        ["-d", "ubuntu24.04", "-n", "ok", "-x"],
        ["-n", "ok", "-d"],
    ],
)
def test_bad_arguments_are_usage_errors(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        parse_args(argv, SETTINGS)
    assert exc.value.code == 2


def test_arguments_default_from_settings() -> None:
    parsed = parse_args(["-d", "debian13", "-n", "db-01"], SETTINGS)
    assert parsed == Options(name="db-01", distribution="debian13", vcpus=2, memory=2048)


def test_virt_install_command_layout() -> None:
    command = virt_install_command(
        virt_install="/usr/bin/virt-install",
        uri="qemu:///system",
        options=options(secondary_network="isolated", noreboot=True),
        settings=SETTINGS,
        distribution=DISTRO,
        vm_volume="vm-t1.qcow2",
        extra_volume="vm-t1-data.qcow2",
        user_data=Path("/u.yml"),
        meta_data=Path("/m"),
    )
    assert command[1:] == [
        "/usr/bin/virt-install",
        "--connect", "qemu:///system",
        "--name", "t1",
        "--memory", "2048",
        "--vcpus", "2",
        "--cpu", "host-model",
        "--disk", "vol=vm-pool/vm-t1.qcow2,bus=virtio,format=qcow2",
        "--disk", "vol=vm-pool/vm-t1-data.qcow2,bus=virtio,format=qcow2",
        "--os-variant", "ubuntu24.04",
        "--network", "network=default,model=virtio",
        "--network", "network=isolated,model=virtio",
        "--virt-type", "kvm",
        "--import",
        "--cloud-init", "user-data=/u.yml,meta-data=/m",
        "--wait", "20",
        "--noreboot",
        "--noautoconsole",
        "--console", "pty,target_type=virtio",
        "--video", "none",
        "--qemu-commandline=-smbios type=1,serial=ds=nocloud;h=t1.lan",
    ]  # fmt: skip
