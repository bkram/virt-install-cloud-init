"""Read the configuration: the shipped distributions.ini and the user's launch-vm.ini.

Both are INI files read with :mod:`configparser`. ``distributions.ini`` is
part of the package. ``launch-vm.ini`` is the user's own file, in
``$XDG_CONFIG_HOME/virt-install-cloud-init/`` (normally
``~/.config/virt-install-cloud-init/``) or wherever ``LAUNCH_VM_INI`` points.
It holds a ``[launch]`` section with site settings and may add or override
distributions with sections of the same layout as ``distributions.ini``.
"""

from __future__ import annotations

import configparser
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from cloudvm import CloudVMError

APP_NAME = "virt-install-cloud-init"
LAUNCH_SECTION = "launch"
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_LAUNCH_KEYS = frozenset(
    {"network", "domain", "vcpus", "memory", "pool", "wait_minutes", "cloud_config"}
)
_DISTRIBUTION_KEYS = frozenset({"url", "os_variant", "source", "console"})
# Only keys that make sense for every distribution may go in [DEFAULT].
_DEFAULT_KEYS = frozenset({"console"})


@dataclass(frozen=True)
class Distribution:
    """A cloud image to build VMs from."""

    name: str
    url: str
    source: str
    os_variant: str
    console: str | None = None


@dataclass(frozen=True)
class Settings:
    """Site-wide settings from the ``[launch]`` section, with defaults."""

    cloud_config: Path
    network: str = "default"
    domain: str = "lan"
    vcpus: int = 2
    memory: int = 2048
    pool: str = "vm-pool"
    wait_minutes: int = 20


@dataclass(frozen=True)
class Config:
    """Everything read from the configuration files."""

    settings: Settings
    distributions: dict[str, Distribution] = field(default_factory=dict)
    user_file: Path | None = None

    def distribution(self, name: str) -> Distribution:
        """Return the named distribution, or explain which ones exist."""
        try:
            return self.distributions[name]
        except KeyError:
            available = ", ".join(sorted(self.distributions)) or "none"
            raise CloudVMError(f"Unknown distribution '{name}'. Available: {available}.") from None


def config_dir(environ: Mapping[str, str]) -> Path:
    """Return the directory for the user's launch-vm.ini and cloud-config.yml.

    The XDG Base Directory specification says a relative ``XDG_CONFIG_HOME``
    is invalid and must be ignored.
    """
    xdg = environ.get("XDG_CONFIG_HOME")
    if xdg and Path(xdg).is_absolute():
        return Path(xdg) / APP_NAME
    return Path(environ.get("HOME") or Path.home()) / ".config" / APP_NAME


def user_config_file(environ: Mapping[str, str]) -> Path | None:
    """Return the user's launch-vm.ini, or None when there is none.

    A ``LAUNCH_VM_INI`` that points at a missing file is an error: falling back
    to the default file would quietly build on the wrong network or pool.
    """
    custom = environ.get("LAUNCH_VM_INI")
    if custom:
        path = Path(custom)
        if not path.is_file():
            raise CloudVMError(f"LAUNCH_VM_INI={custom!r} is not a readable file.")
        return path
    default = config_dir(environ) / "launch-vm.ini"
    return default if default.is_file() else None


def load_config(environ: Mapping[str, str]) -> Config:
    """Read and validate the shipped distributions and the user's launch-vm.ini."""
    # No interpolation: image URLs may contain '%'.
    parser = configparser.ConfigParser(interpolation=None)
    shipped = resources.files("cloudvm").joinpath("distributions.ini")
    _read(parser, shipped.read_text(encoding="utf-8"), "distributions.ini")

    user_file = user_config_file(environ)
    if user_file is not None:
        try:
            text = user_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise CloudVMError(f"Cannot read {user_file}: {exc.strerror}") from exc
        _read(parser, text, str(user_file))

    unknown_defaults = sorted(set(parser.defaults()) - _DEFAULT_KEYS)
    if unknown_defaults:
        raise CloudVMError(
            f"Unknown setting {', '.join(unknown_defaults)} in [DEFAULT]. "
            f"Allowed: {', '.join(sorted(_DEFAULT_KEYS))}."
        )
    base_dir = user_file.parent if user_file else config_dir(environ)
    settings = _settings(parser, base_dir, config_dir(environ))
    distributions = {
        name: _distribution(parser, name) for name in parser.sections() if name != LAUNCH_SECTION
    }
    return Config(settings=settings, distributions=distributions, user_file=user_file)


def _read(parser: configparser.ConfigParser, text: str, source: str) -> None:
    try:
        parser.read_string(text, source=source)
    except configparser.Error as exc:
        raise CloudVMError(f"{source}: {exc.message}") from exc


def _unknown_keys(section: configparser.SectionProxy, allowed: frozenset[str]) -> None:
    # DEFAULT values appear in every section; only report keys set in it.
    defaults = set(section.parser.defaults())
    unknown = sorted(key for key in section if key not in allowed and key not in defaults)
    if unknown:
        raise CloudVMError(
            f"Unknown setting {', '.join(unknown)} in [{section.name}]. "
            f"Allowed: {', '.join(sorted(allowed))}."
        )


def _positive_int(section: configparser.SectionProxy, key: str, default: int) -> int:
    value = section.get(key, str(default)).strip()
    if not value.isdigit() or int(value) <= 0:
        raise CloudVMError(f"{key} in [{section.name}] must be a positive integer, got {value!r}.")
    return int(value)


def _settings(parser: configparser.ConfigParser, base_dir: Path, app_dir: Path) -> Settings:
    default_cloud_config = app_dir / "cloud-config.yml"
    if not parser.has_section(LAUNCH_SECTION):
        return Settings(cloud_config=default_cloud_config)
    section = parser[LAUNCH_SECTION]
    _unknown_keys(section, _LAUNCH_KEYS)
    defaults = Settings(cloud_config=default_cloud_config)

    pool = section.get("pool", defaults.pool).strip()
    if not _SAFE_NAME.match(pool):
        raise CloudVMError(f"pool in [{LAUNCH_SECTION}] is not a valid pool name: {pool!r}.")
    cloud_config = default_cloud_config
    if section.get("cloud_config"):
        # A relative path is relative to the file that sets it.
        cloud_config = base_dir / Path(section["cloud_config"]).expanduser()

    return Settings(
        cloud_config=cloud_config,
        network=section.get("network", defaults.network).strip(),
        domain=section.get("domain", defaults.domain).strip(),
        vcpus=_positive_int(section, "vcpus", defaults.vcpus),
        memory=_positive_int(section, "memory", defaults.memory),
        pool=pool,
        wait_minutes=_positive_int(section, "wait_minutes", defaults.wait_minutes),
    )


def _distribution(parser: configparser.ConfigParser, name: str) -> Distribution:
    if not _SAFE_NAME.match(name):
        raise CloudVMError(f"Invalid distribution name [{name}].")
    section = parser[name]
    _unknown_keys(section, _DISTRIBUTION_KEYS)
    url = section.get("url", "").strip()
    if not url:
        raise CloudVMError(f"Distribution [{name}] has no url.")
    source = section.get("source", f"source-{name}.img").strip()
    if not _SAFE_NAME.match(source):
        raise CloudVMError(f"source in [{name}] is not a valid volume name: {source!r}.")
    return Distribution(
        name=name,
        url=url,
        source=source,
        os_variant=section.get("os_variant", name).strip(),
        console=section.get("console", "").strip() or None,
    )
