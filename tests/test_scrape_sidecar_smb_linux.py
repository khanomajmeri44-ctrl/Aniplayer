"""Run sidecar publication with real Linux directory descriptors and mount IDs."""

import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from ab_monitor.persistence import files
from ab_monitor.rules.smb_locations import read_linux_mount_table
from ab_monitor.services.scrape_sidecar import write_sidecar
from ab_monitor.uploads import mount_writes


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Requires Linux mount and fdinfo")
def test_sidecar_staging_and_poster_fetch_recheck_the_smb_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root_path = tmp_path.resolve()
    directory = root_path / "Show"
    directory.mkdir()
    video = directory / "01.mkv"
    video.write_bytes(b"video")
    table = read_linux_mount_table()
    assert table
    covering = max((key for key in table if root_path.is_relative_to(key)), key=lambda key: len(Path(key).parts))
    mount = replace(table[covering], filesystem="cifs", source="//fixture.test/Expected", mount_root="/")
    mounts = {str(root_path): mount}
    monkeypatch.setattr(mount_writes, "read_linux_mount_table", lambda: mounts)
    root = {
        "host_path": str(root_path), "mount_type": "smb", "smb_server": "fixture.test",
        "smb_share": "Expected", "enabled": True, "scrape_sidecar": True,
    }
    item = {"id": 7, "title": "First", "relative_path": "Show"}
    metadata = {"images": {"large": "https://fixture.invalid/poster.jpg"}}
    nfo, poster = directory / "tvshow.nfo", directory / "poster.jpg"

    def drop_before_publish() -> None:
        if list(directory.glob(".tvshow.nfo.*.tmp")):
            mounts.clear()

    report = write_sidecar(item, root, metadata, static_dir=tmp_path, check_scope=drop_before_publish)
    assert not report["nfo"] and "SMB" in report["errors"][0]
    assert set(directory.iterdir()) == {video}

    mounts[str(root_path)] = mount
    report = write_sidecar(
        item, root, metadata, static_dir=tmp_path,
        fetch_poster=lambda _: (b"\xff\xd8\xffsaved poster", "image/jpeg"),
    )
    assert report["nfo"] and report["poster"]
    assert b"<title>First</title>" in nfo.read_bytes()
    # Reading the prior export's digest may advance atime during replacement.
    os.utime(nfo, ns=(0, nfo.stat().st_mtime_ns))

    def drop_during_poster_fetch(_url: str) -> tuple[bytes, str]:
        mounts.clear()
        return b"\xff\xd8\xffreplacement poster", "image/jpeg"

    report = write_sidecar(
        {**item, "title": "Second"}, root, metadata, static_dir=tmp_path, fetch_poster=drop_during_poster_fetch,
    )
    assert report["nfo"] and not report["poster"] and "SMB" in report["errors"][0]
    assert b"<title>Second</title>" in nfo.read_bytes()
    assert poster.read_bytes() == b"\xff\xd8\xffsaved poster"

    mounts[str(root_path)] = mount
    fsync = files.fsync_directory
    with monkeypatch.context() as scoped:
        def disconnect_after_publication(path):
            if b"Interrupted" in nfo.read_bytes():
                mounts.clear()
                raise OSError("share disconnected after rename")
            fsync(path)

        scoped.setattr(files, "fsync_directory", disconnect_after_publication)
        report = write_sidecar({**item, "title": "Interrupted"}, root, {}, static_dir=tmp_path)
        assert not report["nfo"] and "share disconnected after rename" in report["errors"][0]
    assert b"Interrupted" in nfo.read_bytes()

    mounts[str(root_path)] = mount
    report = write_sidecar({**item, "title": "Recovered"}, root, {}, static_dir=tmp_path)
    assert report["nfo"], report
    assert b"Recovered" in nfo.read_bytes()
    assert video.read_bytes() == b"video" and not list(directory.glob("*.tmp"))
