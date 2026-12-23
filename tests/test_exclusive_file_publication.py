from __future__ import annotations

import errno
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.persistence import exclusive

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX hard-link publication fallback")


@pytest.fixture
def force_link_fallback(monkeypatch):
    monkeypatch.setattr(exclusive.ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace())


@pytest.mark.parametrize("change", [
    "source_after_link", "source_before_link", "target_after_link", "target_removed", "source_during_target_check",
])
def test_link_fallback_never_removes_an_unconfirmed_source(tmp_path, monkeypatch, force_link_fallback, change):
    source, target = tmp_path / ".staged", tmp_path / "media.mkv"
    source.write_bytes(b"uploaded")
    replacement = tmp_path / ".foreign"
    replacement.write_bytes(b"foreign")
    saved_link = os.link

    def link(old, new, **options):
        if change == "source_before_link":
            replacement.replace(source)
        saved_link(old, new, **options)
        if change == "source_after_link":
            replacement.replace(source)
        elif change == "target_after_link":
            replacement.replace(target)
        elif change == "target_removed":
            target.unlink()

    monkeypatch.setattr(exclusive.os, "link", link)
    if change == "source_during_target_check":
        read_stat = Path.lstat

        def replace_while_checking(path):
            observed = read_stat(path)
            if path == target and replacement.exists():
                replacement.replace(source)
            return observed

        monkeypatch.setattr(Path, "lstat", replace_while_checking)

    if change in {"source_after_link", "source_during_target_check"}:
        exclusive.rename_exclusive(source, target, allow_link=True)
        assert source.read_bytes() == b"foreign"
        assert target.read_bytes() == b"uploaded"
    else:
        with pytest.raises(OSError) as caught:
            exclusive.rename_exclusive(source, target, allow_link=True)
        assert caught.value.errno == errno.ESTALE
        assert source.read_bytes() == (b"foreign" if change == "source_before_link" else b"uploaded")
        if change == "target_removed":
            assert not target.exists()
        else:
            assert target.read_bytes() == b"foreign"


def test_link_fallback_keeps_non_clobber_and_move_contract(tmp_path, force_link_fallback):
    source, target = tmp_path / ".staged", tmp_path / "media.mkv"
    source.write_bytes(b"uploaded")
    target.write_bytes(b"existing")

    with pytest.raises(FileExistsError):
        exclusive.rename_exclusive(source, target, allow_link=True)
    assert target.read_bytes() == b"existing" and source.read_bytes() == b"uploaded"
    target.unlink()
    exclusive.rename_exclusive(source, target, allow_link=True)
    assert target.read_bytes() == b"uploaded" and not source.exists()


def test_link_fallback_cleanup_failure_leaves_the_verified_source_link(tmp_path, monkeypatch, force_link_fallback):
    source, target = tmp_path / ".staged", tmp_path / "media.mkv"
    source.write_bytes(b"uploaded")
    original_unlink = Path.unlink

    def fail_cleanup(path, *args, **kwargs):
        if path == source:
            raise PermissionError(errno.EACCES, "permission denied")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_cleanup)
    exclusive.rename_exclusive(source, target, allow_link=True)
    assert source.samefile(target)
    assert target.read_bytes() == b"uploaded"
