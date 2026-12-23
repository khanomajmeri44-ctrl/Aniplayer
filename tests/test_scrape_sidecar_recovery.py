"""Recover optional media exports after publication errors without claiming unrelated files."""

import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from ab_monitor.persistence import files
from ab_monitor.services import scrape_sidecar


def export(directory: Path, label: str, item_id: int = 7) -> dict:
    content = b"\xff\xd8\xff" + label.encode()
    return scrape_sidecar.write_sidecar(
        {"id": item_id, "title": label}, {"host_path": str(directory), "scrape_sidecar": True},
        {"images": {"large": "https://fixture.invalid/poster.jpg"}},
        static_dir=directory, fetch_poster=lambda _: (content, "image/jpeg"),
    )


@pytest.mark.parametrize("target_name", ["tvshow.nfo", "poster.jpg"])
@pytest.mark.parametrize("previous_export", [False, True])
def test_retry_after_uncertain_commit_updates_the_published_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_name: str, previous_export: bool,
) -> None:
    directory = tmp_path.resolve()
    target = directory / target_name
    if previous_export:
        first = export(directory, "Original")
        assert first["nfo"] and first["poster"]
    fsync_directory = files.fsync_directory
    interrupted = False

    def fail_after_rename(path: Path) -> None:
        nonlocal interrupted
        if not interrupted and target.exists() and b"Interrupted" in target.read_bytes():
            interrupted = True
            raise OSError("directory sync interrupted after publication")
        fsync_directory(path)

    with monkeypatch.context() as scoped:
        scoped.setattr(files, "fsync_directory", fail_after_rename)
        report = export(directory, "Interrupted")
    assert interrupted and any("directory sync interrupted" in error for error in report["errors"])
    assert b"Interrupted" in target.read_bytes()
    assert not list(directory.glob("*.tmp"))

    retry = export(directory, "Retry")
    assert retry["nfo"] and retry["poster"], retry
    assert b"Retry" in target.read_bytes()


def test_ownership_write_failure_leaves_the_previous_exports_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = tmp_path.resolve()
    first = export(directory, "Original")
    assert first["nfo"] and first["poster"]
    before = {entry.name: entry.read_bytes() for entry in directory.iterdir()}
    write = scrape_sidecar.atomic_write_bytes

    def fail_receipt(path, *args, **kwargs):
        if path.name.endswith(".sha256"):
            raise OSError("cannot persist ownership")
        write(path, *args, **kwargs)

    monkeypatch.setattr(scrape_sidecar, "atomic_write_bytes", fail_receipt)
    result = export(directory, "Changed")
    assert any("cannot persist ownership" in error for error in result["errors"])
    assert {entry.name: entry.read_bytes() for entry in directory.iterdir()} == before


def test_manual_replacement_with_identical_bytes_is_not_claimed(tmp_path: Path) -> None:
    directory = tmp_path.resolve()
    assert export(directory, "Original")["nfo"]
    nfo = directory / "tvshow.nfo"
    replacement = directory / "copied.nfo"
    replacement.write_bytes(nfo.read_bytes())
    original_info = nfo.stat()
    os.utime(replacement, ns=(original_info.st_atime_ns, original_info.st_mtime_ns))
    replacement.replace(nfo)
    assert nfo.stat().st_ino != original_info.st_ino
    before = nfo.read_bytes()

    report = export(directory, "Changed")
    assert not report["nfo"] and report["errors"]
    assert nfo.read_bytes() == before


def test_old_digest_receipts_remain_readable_and_updates_retire_previous_proof(tmp_path: Path) -> None:
    directory = tmp_path.resolve()
    nfo = directory / "tvshow.nfo"
    old = b"<tvshow><title>Legacy export</title></tvshow>"
    nfo.write_bytes(old)
    legacy = directory / ".aniplayer-tvshow.nfo.sha256"
    legacy.write_text(hashlib.sha256(b"7\0" + old).hexdigest(), encoding="ascii")

    for label in ("First refresh", "Next refresh"):
        result = export(directory, label)
        assert result["nfo"] and result["poster"]
        assert label.encode() in nfo.read_bytes()
        assert not legacy.exists()
        assert len(list(directory.glob(".aniplayer-tvshow.nfo.file-*.sha256"))) == 1


def test_overlapping_writers_keep_the_published_versions_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = tmp_path.resolve()
    root = {"host_path": str(directory), "scrape_sidecar": True}

    def nfo(label):
        return scrape_sidecar.write_sidecar({"id": 7, "title": label}, root, {}, static_dir=directory)

    assert nfo("Original")["nfo"]
    prepared = threading.Event()
    resume = threading.Event()
    write = scrape_sidecar.atomic_write_bytes

    def wait_after_record(path, *args, **kwargs):
        write(path, *args, **kwargs)
        if threading.current_thread().name.startswith("stale-sidecar") and path.suffix == ".sha256":
            prepared.set()
            assert resume.wait(5)

    monkeypatch.setattr(scrape_sidecar, "atomic_write_bytes", wait_after_record)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="stale-sidecar") as pool:
        stale = pool.submit(nfo, "Stale")
        try:
            assert prepared.wait(5)
            assert nfo("Current")["nfo"]
        finally:
            resume.set()
        assert not stale.result(timeout=5)["nfo"]

    target = directory / "tvshow.nfo"
    assert b"Current" in target.read_bytes()
    assert len(list(directory.glob(".aniplayer-tvshow.nfo.file-*.sha256"))) == 1
    assert nfo("Next")["nfo"]
    assert b"Next" in target.read_bytes()
