from __future__ import annotations

from pathlib import Path

import pytest

from cloudvm import CloudVMError
from cloudvm.config import Distribution, Settings, config_dir, load_config

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """Point the config directory at an empty temporary one, never the real ~/.config."""
    return {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}


def app_dir(env: dict[str, str]) -> Path:
    path = config_dir(env)
    path.mkdir(parents=True, exist_ok=True)
    return path


def with_user_ini(env: dict[str, str], text: str) -> dict[str, str]:
    path = app_dir(env) / "launch-vm.ini"
    path.write_text(text, encoding="utf-8")
    return env


def test_config_dir_follows_xdg_and_home() -> None:
    assert config_dir({"XDG_CONFIG_HOME": "/x"}) == Path("/x/virt-install-cloud-init")
    assert config_dir({"HOME": "/home/u"}) == Path("/home/u/.config/virt-install-cloud-init")


def test_defaults_without_user_file(env: dict[str, str]) -> None:
    config = load_config(env)
    assert config.user_file is None
    assert config.settings == Settings(cloud_config=config_dir(env) / "cloud-config.yml")


def test_user_file_in_config_dir_is_used(env: dict[str, str]) -> None:
    config = load_config(with_user_ini(env, "[launch]\nvcpus = 4\n"))
    assert config.settings.vcpus == 4
    assert config.user_file == config_dir(env) / "launch-vm.ini"


def test_launch_vm_ini_overrides_config_dir(env: dict[str, str], tmp_path: Path) -> None:
    with_user_ini(env, "[launch]\nvcpus = 4\n")
    other = tmp_path / "other.ini"
    other.write_text("[launch]\nvcpus = 8\n", encoding="utf-8")
    assert load_config({**env, "LAUNCH_VM_INI": str(other)}).settings.vcpus == 8


def test_partial_launch_section_keeps_defaults(env: dict[str, str]) -> None:
    """A launch-vm.ini without memory or vcpus used to crash after volumes existed."""
    settings = load_config(with_user_ini(env, "[launch]\nnetwork = br0\npool = fast\n")).settings
    assert (settings.network, settings.pool) == ("br0", "fast")
    assert (settings.vcpus, settings.memory, settings.wait_minutes) == (2, 2048, 20)


def test_missing_launch_vm_ini_is_an_error(env: dict[str, str], tmp_path: Path) -> None:
    """A typo in LAUNCH_VM_INI used to fall back to the default file silently."""
    with pytest.raises(CloudVMError, match="not a readable file"):
        load_config({**env, "LAUNCH_VM_INI": str(tmp_path / "typo.ini")})


@pytest.mark.parametrize("line", ["vcpus = two", "memory = 0", "wait_minutes = -5"])
def test_non_positive_numbers_are_refused(env: dict[str, str], line: str) -> None:
    with pytest.raises(CloudVMError, match="positive integer"):
        load_config(with_user_ini(env, f"[launch]\n{line}\n"))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[launch]\nvmpool = typo\n", r"Unknown setting vmpool in \[launch\]"),
        ("[ubuntu24.04]\nosvariant = typo\n", r"Unknown setting osvariant in \[ubuntu24.04\]"),
        ("[DEFAULT]\nurl = https://x\n", r"Unknown setting url in \[DEFAULT\]"),
        ("[launch]\npool = ../etc\n", "not a valid pool name"),
        ("[newdistro]\nos_variant = x\n", r"\[newdistro\] has no url"),
        ("[bad name]\nurl = https://x\n", "Invalid distribution name"),
        ("not ini at all\n", "launch-vm.ini"),
    ],
)
def test_invalid_configuration_is_refused(env: dict[str, str], text: str, message: str) -> None:
    with pytest.raises(CloudVMError, match=message):
        load_config(with_user_ini(env, text))


def test_relative_cloud_config_is_relative_to_its_file(env: dict[str, str]) -> None:
    settings = load_config(with_user_ini(env, "[launch]\ncloud_config = cc/user.yml\n")).settings
    assert settings.cloud_config == config_dir(env) / "cc" / "user.yml"


def test_shipped_distributions_use_derived_defaults(env: dict[str, str]) -> None:
    config = load_config(env)
    assert config.distribution("ubuntu24.04") == Distribution(
        name="ubuntu24.04",
        url="https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img",
        source="source-ubuntu24.04.img",
        os_variant="ubuntu24.04",
        console="pty,target_type=virtio",
    )
    assert config.distribution("debian13").console == "pty,target_type=serial"
    assert config.distribution("rockylinux10").os_variant == "rocky9"


def test_every_shipped_distribution_has_an_https_url(env: dict[str, str]) -> None:
    config = load_config(env)
    assert len(config.distributions) >= 9
    for distribution in config.distributions.values():
        assert distribution.url.startswith("https://"), distribution.name


def test_user_file_adds_and_overrides_distributions(env: dict[str, str]) -> None:
    config = load_config(
        with_user_ini(
            env,
            "[ubuntu24.04]\nurl = file:///mirror/noble.img\n\n"
            "[fedora42]\nurl = https://example.org/f42.qcow2\nos_variant = fedora41\n",
        )
    )
    assert config.distribution("ubuntu24.04").url == "file:///mirror/noble.img"
    assert config.distribution("ubuntu24.04").source == "source-ubuntu24.04.img"
    assert config.distribution("fedora42").os_variant == "fedora41"


def test_url_with_percent_is_kept_literally(env: dict[str, str]) -> None:
    config = load_config(with_user_ini(env, "[x]\nurl = https://example.org/a%20b.img\n"))
    assert config.distribution("x").url == "https://example.org/a%20b.img"


def test_unknown_distribution_lists_available(env: dict[str, str]) -> None:
    with pytest.raises(CloudVMError, match="Available: almalinux10, almalinux9, debian12"):
        load_config(env).distribution("nope")


def test_example_launch_ini_loads(env: dict[str, str]) -> None:
    example = EXAMPLES / "launch-vm.ini"
    settings = load_config({**env, "LAUNCH_VM_INI": str(example)}).settings
    assert settings == Settings(cloud_config=EXAMPLES / "cloud-config.yml")


def test_relative_xdg_config_home_is_ignored() -> None:
    """The XDG specification says a relative XDG_CONFIG_HOME is invalid."""
    assert config_dir({"XDG_CONFIG_HOME": "rel", "HOME": "/home/u"}) == Path(
        "/home/u/.config/virt-install-cloud-init"
    )
