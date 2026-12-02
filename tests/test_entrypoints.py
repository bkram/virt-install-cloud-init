"""Each tool's main() end to end, against the in-memory test driver."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from cloudvm import CloudVMError, cli, diagnose, ips, launch, remove

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_run_returns_zero_on_success() -> None:
    assert cli.run(lambda: None) == 0


def test_run_reports_cloudvm_error(capsys: pytest.CaptureFixture[str]) -> None:
    def fail() -> None:
        raise CloudVMError("pool is full")

    assert cli.run(fail) == 1
    assert capsys.readouterr().err == "Error: pool is full\n"


def test_run_returns_130_on_ctrl_c(capsys: pytest.CaptureFixture[str]) -> None:
    def interrupted() -> None:
        raise KeyboardInterrupt

    assert cli.run(interrupted) == 130
    assert "Interrupted" in capsys.readouterr().err


def test_list_vm_ips_main(tool_env: dict[str, str], capsys: pytest.CaptureFixture[str]) -> None:
    assert ips.main([], tool_env) == 0
    assert "192.168.122.3" in capsys.readouterr().out


def test_diagnose_main(tool_env: dict[str, str], capsys: pytest.CaptureFixture[str]) -> None:
    assert diagnose.main(["web"], tool_env) == 0
    assert "State: running" in capsys.readouterr().out


def test_remove_main(tool_env: dict[str, str], capsys: pytest.CaptureFixture[str]) -> None:
    assert remove.main(["-d", "web"], tool_env) == 0
    assert "Domain 'web' removed." in capsys.readouterr().out
    assert remove.main(["-d", "missing"], tool_env) == 1


def test_launch_main_unknown_distribution(
    tool_env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert launch.main(["-d", "nope", "-n", "vm1"], tool_env) == 1
    assert "Unknown distribution 'nope'" in capsys.readouterr().err


def test_launch_main_missing_cloud_config(
    tool_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {**tool_env, "CLOUD_CONFIG": str(tmp_path / "missing.yml")}
    assert launch.main(["-d", "ubuntu24.04", "-n", "vm1"], env) == 1
    assert "missing.yml' not found" in capsys.readouterr().err


def test_find_virt_install_requires_the_program(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch.shutil, "which", lambda _name: None)
    with pytest.raises(CloudVMError, match="virt-install not found"):
        launch.find_virt_install()


def test_find_virt_install_requires_gi(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch.shutil, "which", lambda _name: "/usr/bin/virt-install")
    monkeypatch.setattr(launch.importlib.util, "find_spec", lambda _name: None)
    with pytest.raises(CloudVMError, match="cannot import 'gi'"):
        launch.find_virt_install()


@pytest.mark.parametrize(
    "command", ["launch-vm", "remove-vm", "list-vm-ips", "diagnose-vm-network", "gen-passwd-hash"]
)
def test_bin_wrapper_runs(command: str) -> None:
    """The bin/ wrappers import the package from the checkout without installing it."""
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "bin" / command), "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(command)
