"""Download cloud images and serialise base-image imports between runs."""

from __future__ import annotations

import fcntl
import os
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, TextIO

from cloudvm import CloudVMError

_CHUNK = 1024 * 1024
_TIMEOUT_SECONDS = 60

Opener = Callable[..., BinaryIO]


def download(
    url: str,
    dest: Path,
    *,
    opener: Opener = urllib.request.urlopen,
    out: TextIO = sys.stdout,
) -> int:
    """Download ``url`` to ``dest`` and return the number of bytes written.

    Any failure, including an empty response, raises CloudVMError. The caller
    must never import a partial or empty file: a broken base image is reused
    by every later VM of that distribution.
    """
    print(f"Downloading {url}", file=out)
    total = 0
    try:
        with opener(url, timeout=_TIMEOUT_SECONDS) as response, dest.open("wb") as handle:
            while chunk := response.read(_CHUNK):
                handle.write(chunk)
                total += len(chunk)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise CloudVMError(f"Download of {url} failed: {exc}") from exc
    if total == 0:
        raise CloudVMError(f"Download of {url} returned no data.")
    print(f"Downloaded {total / 1024 / 1024:.0f} MiB", file=out)
    return total


def _lock_dir() -> Path:
    run_lock = Path("/run/lock")
    if run_lock.is_dir() and os.access(run_lock, os.W_OK):
        return run_lock
    return Path(tempfile.gettempdir())


@contextmanager
def base_image_lock(
    pool: str,
    source: str,
    *,
    lock_dir: Path | None = None,
    out: TextIO = sys.stdout,
) -> Generator[None, None, None]:
    """Hold an exclusive lock on one base image for the duration of the block.

    Two runs that need the same missing image would otherwise both download
    it, or one would clone a volume the other is still uploading. The lock
    covers only the import, so parallel builds still run their installs side
    by side.
    """
    path = (lock_dir or _lock_dir()) / f"launch-vm-{pool}-{source}.lock"
    # Read-only is enough for flock, and lets another user's lock file be used.
    fd = os.open(path, os.O_RDONLY | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"Waiting for another run to finish importing '{source}'...", file=out)
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)
