from __future__ import annotations

import io
import threading
from pathlib import Path

import pytest

from cloudvm import CloudVMError
from cloudvm.image import base_image_lock, download


def test_download_writes_file(tmp_path: Path) -> None:
    source = tmp_path / "image.qcow2"
    source.write_bytes(b"x" * 3000)
    dest = tmp_path / "out"
    assert download(source.as_uri(), dest, out=io.StringIO()) == 3000
    assert dest.read_bytes() == source.read_bytes()


def test_failed_download_raises(tmp_path: Path) -> None:
    """A failed wget used to be ignored and its empty file imported as the base image."""
    with pytest.raises(CloudVMError, match="failed"):
        download((tmp_path / "missing").as_uri(), tmp_path / "out", out=io.StringIO())


def test_empty_download_raises(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.touch()
    with pytest.raises(CloudVMError, match="no data"):
        download(empty.as_uri(), tmp_path / "out", out=io.StringIO())


def test_lock_makes_second_holder_wait(tmp_path: Path) -> None:
    events: list[str] = []
    waiting = io.StringIO()
    first = base_image_lock("pool", "img", lock_dir=tmp_path, out=io.StringIO())
    first.__enter__()

    def second() -> None:
        with base_image_lock("pool", "img", lock_dir=tmp_path, out=waiting):
            events.append("second")

    thread = threading.Thread(target=second)
    thread.start()
    thread.join(timeout=0.5)
    assert thread.is_alive(), "second holder should block while the first holds the lock"
    events.append("first released")
    first.__exit__(None, None, None)
    thread.join(timeout=5)
    assert events == ["first released", "second"]
    assert "Waiting for another run" in waiting.getvalue()


def test_locks_on_different_images_do_not_block(tmp_path: Path) -> None:
    with (
        base_image_lock("pool", "a", lock_dir=tmp_path, out=io.StringIO()),
        base_image_lock("pool", "b", lock_dir=tmp_path, out=io.StringIO()),
    ):
        pass
