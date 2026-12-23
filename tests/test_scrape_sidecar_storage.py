"""The metadata saved in SQLite and its optional media exports have independent lifecycles."""

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.services import scrape_sidecar
from ab_monitor.services.media_manual_metadata import sync_scrape_sidecar
from test_media_scrape_audit_fixes import _service

POSTER = b"\xff\xd8\xfffixture cover"
POSTER_URL = "https://fixture.invalid/poster.jpg"


@pytest.mark.parametrize("state", [
    "detached", "wrong-share", "redirected", "missing-item-directory", "local-missing", "local-redirected",
])
def test_manual_metadata_saves_without_exporting_into_unavailable_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str,
) -> None:
    service, repository, root = _service(tmp_path.resolve(), scrape_sidecar=True)
    service.runtime.monitor.settings.static_dir = tmp_path / "static"
    local = Path(root["host_path"])
    if not state.startswith("local-"):
        repository.patch_root(root["id"], {
            "mount_type": "smb", "smb_server": "fixture.test", "smb_share": "Expected",
        })
    source = local / "Show"
    if state.endswith("redirected"):
        original = local.rename(local.with_name("old-library"))
        elsewhere = tmp_path.resolve() / "fallback"
        elsewhere.mkdir()
        local.symlink_to(elsewhere, target_is_directory=True)
    missing = state in {"missing-item-directory", "local-missing"}
    if not missing:
        source.mkdir()
        (source / "01.mkv").write_bytes(b"video")
    item = repository.upsert_item(root["id"], "Show", {
        "title": "Original", "scrape_state": "matched", "metadata": {"images": {"large": POSTER_URL}},
    })
    read_text = Path.read_text

    def mountinfo(path, *args, **kwargs):
        if path == Path("/proc/self/mountinfo"):
            return f"43 40 0:84 / {local} rw - cifs //fixture.test/Wrong rw\n" if state == "wrong-share" else ""
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", mountinfo)
    service.apply_manual_metadata(item["library_key"], {"title": "Edited"}, cover=("cover.jpg", POSTER))
    saved = repository.get_item(item["id"])
    assert saved and saved["title"] == "Edited" and saved["metadata"]["manual"]["cover"]
    if missing:
        assert not source.exists()
    else:
        assert {entry.name for entry in source.iterdir()} == {"01.mkv"}
        assert (source / "01.mkv").read_bytes() == b"video"
    if state.endswith("redirected"):
        assert not list(original.iterdir())


@pytest.mark.parametrize("change", ["root-path", "disabled-export", "item-metadata"])
def test_poster_download_cannot_publish_to_superseded_export_scope(tmp_path: Path, change: str) -> None:
    _, repository, root = _service(tmp_path.resolve(), scrape_sidecar=True)
    original = Path(root["host_path"]) / "Show"
    original.mkdir()
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    item = repository.upsert_item(root["id"], "Show", {
        "title": "Before", "scrape_state": "matched", "metadata": {"images": {"large": POSTER_URL}},
    })

    def read_poster(_url, _purpose):
        if change == "root-path":
            repository.patch_root(root["id"], {"host_path": str(replacement)})
        elif change == "disabled-export":
            repository.patch_root(root["id"], {"scrape_sidecar": False})
        else:
            repository.update_item_manual(item["id"], {"manual": {"title": "After"}}, {"title": "After"})
        return SimpleNamespace(content=POSTER, content_type="image/jpeg")

    sync_scrape_sidecar(
        item["id"], repository=repository, static_dir=tmp_path,
        images_provider=SimpleNamespace(feature_image=read_poster),
    )
    assert "<title>Before</title>" in (original / "tvshow.nfo").read_text()
    assert not (original / "poster.jpg").exists() and not list(replacement.iterdir())


def test_published_sidecar_keeps_its_receipt_when_metadata_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, repository, root = _service(tmp_path.resolve(), scrape_sidecar=True)
    directory = Path(root["host_path"]) / "Show"
    directory.mkdir()
    item = repository.upsert_item(root["id"], "Show", {"title": "Before", "scrape_state": "matched"})
    write = scrape_sidecar.atomic_write_bytes

    def update_after_publish(path, *args, **kwargs):
        write(path, *args, **kwargs)
        if path.name == "tvshow.nfo":
            repository.update_item_manual(item["id"], {"manual": {"title": "After"}}, {"title": "After"})

    monkeypatch.setattr(scrape_sidecar, "atomic_write_bytes", update_after_publish)
    sync_scrape_sidecar(item["id"], repository=repository, static_dir=tmp_path, images_provider=None)
    assert "<title>Before</title>" in (directory / "tvshow.nfo").read_text()
    monkeypatch.setattr(scrape_sidecar, "atomic_write_bytes", write)

    sync_scrape_sidecar(item["id"], repository=repository, static_dir=tmp_path, images_provider=None)
    assert "<title>After</title>" in (directory / "tvshow.nfo").read_text()


def test_sidecar_preserves_replacement_after_its_ownership_record_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path.resolve() / "tvshow.nfo"
    receipt = target.with_name(".aniplayer-tvshow.nfo.sha256")
    replacement = b"<tvshow><title>Concurrent change</title></tvshow>"
    replacement_receipt = hashlib.sha256(b"7\0" + replacement).hexdigest().encode()
    root = {"host_path": str(tmp_path.resolve()), "scrape_sidecar": True}
    assert scrape_sidecar.write_sidecar(
        {"id": 7, "title": "Original"}, root, {}, static_dir=tmp_path,
    )["nfo"]
    original_records = set(target.parent.glob(".aniplayer-tvshow.nfo.file-*.sha256"))
    write = scrape_sidecar.atomic_write_bytes

    def replace_after_receipt(path, *args, **kwargs):
        write(path, *args, **kwargs)
        if path.name.startswith(".aniplayer-tvshow.nfo.file-"):
            target.write_bytes(replacement)
            receipt.write_bytes(replacement_receipt)

    monkeypatch.setattr(scrape_sidecar, "atomic_write_bytes", replace_after_receipt)
    report = scrape_sidecar.write_sidecar(
        {"id": 7, "title": "Scraped"}, root, {}, static_dir=tmp_path,
    )
    assert report["errors"]
    assert target.read_bytes() == replacement
    assert receipt.read_bytes() == replacement_receipt
    assert set(target.parent.glob(".aniplayer-tvshow.nfo.file-*.sha256")) == original_records
