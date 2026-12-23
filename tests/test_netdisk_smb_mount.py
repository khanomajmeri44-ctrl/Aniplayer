"""Netdisk providers cannot publish to a managed mount point's fallback directory."""

import io
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.runtime.factory import build_runtime
from ab_monitor.services.netdisk_files import NetdiskFile
from ab_monitor.services.pikpak import PikPakService
from ab_monitor.services.quark import QuarkCliService
from ab_monitor.uploads.mount_writes import UploadStorageUnavailable
from test_metadata_callers import config_for


@pytest.mark.parametrize("provider", ["quark", "pikpak"])
@pytest.mark.parametrize("mount_state", ["detached", "wrong-share"])
def test_provider_refuses_unverified_smb_before_streaming(tmp_path, monkeypatch, provider, mount_state):
    mounted = (tmp_path / "media").resolve()
    mounted.mkdir()
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(mounted))
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", "/downloads")
    runtime = build_runtime(config_for(tmp_path / "config"), compatibility=False)
    try:
        repo = runtime.media_library.repository
        [primary] = repo.list_roots()
        repo.patch_root(primary["id"], {
            "mount_type": "smb", "smb_server": "fixture.test", "smb_share": "Archive",
        })
        read_text = Path.read_text

        def mountinfo(path, *args, **kwargs):
            if path == Path("/proc/self/mountinfo"):
                default = "40 39 0:83 / / rw - ext4 /dev/fixture rw\n"
                wrong = f"43 40 0:84 / {mounted} rw - cifs //fixture.test/Wrong rw\n"
                return default + (wrong if mount_state == "wrong-share" else "")
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", mountinfo)
        data = b"synthetic film"
        response = io.BytesIO(data)
        response.status = 200
        response.headers = {"Content-Length": str(len(data)), "ETag": '"fixture"'}
        requests = []

        def open_stream(*args, **kwargs):
            requests.append(args)
            return response

        destination = mounted / "Show"
        if provider == "quark":
            service = QuarkCliService(runtime)
            monkeypatch.setattr(service, "settings", lambda: SimpleNamespace(
                webdav_base="https://fixture.invalid", webdav_user="", webdav_password="",
            ))
            monkeypatch.setattr("urllib.request.build_opener", lambda *args: SimpleNamespace(open=open_stream))
            with pytest.raises(ValueError, match="SMB"):
                service._webdav_download("/Movie.mkv", str(destination), expected_size=len(data))
        else:
            service = PikPakService(runtime)
            monkeypatch.setattr(service, "_open", open_stream)
            monkeypatch.setattr(service, "_user_agent", lambda: "fixture")
            monkeypatch.setattr(service, "quota_remaining", lambda: None)
            monkeypatch.setattr(service, "_record_traffic", lambda *args, **kwargs: None)
            monkeypatch.setattr(service, "_quota_limit_bytes", lambda: 0)
            with pytest.raises(ValueError, match="SMB"):
                service._download_to_file("https://fixture.invalid/Movie.mkv", destination / "Movie.mkv",
                                          expected_size=len(data))
        assert not requests
        assert not list(mounted.iterdir())
    finally:
        runtime.close()


def test_held_paths_checkpoint_progress_when_the_live_mount_is_lost(tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    alias = tmp_path / "pinned"
    alias.symlink_to(media, target_is_directory=True)
    available = True

    @contextmanager
    def directory(path, create, mode):
        if not available:
            raise UploadStorageUnavailable("SMB 挂载不可用")
        pinned = alias / path.relative_to(media)
        if create:
            pinned.mkdir(parents=True, exist_ok=True, mode=mode)
        yield pinned

    transfer = NetdiskFile(media / "Title" / "Episode.mkv", "fixture", 8, directory=directory)
    headers = {"ETag": '"episode-version"'}
    with pytest.raises(UploadStorageUnavailable), transfer.open_part(0, headers) as stage:
        stage.write(b"part")
        available = False
    assert not transfer.target.exists()
    assert transfer.part.read_bytes() == b"part" and transfer.receipt.is_file()
    available = True
    offset, etag = transfer.request_range()
    assert (offset, etag) == (4, headers["ETag"])
    with transfer.open_part(offset, headers) as stage:
        stage.write(b"file")
    assert transfer.publish(8) == 8
    assert transfer.target.read_bytes() == b"partfile"
