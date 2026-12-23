"""app-releases 扫描: 更新内容侧车文件约定 AniPlayer-<version>[variant].md。"""

from pathlib import Path

from ab_monitor.main import scan_app_releases


def _write_release(root: Path, version: str, variant: str = "", notes: str | None = None) -> None:
    suffix = f"-{variant}" if variant else ""
    (root / f"AniPlayer-{version}{suffix}.apk").write_bytes(b"apk-bytes")
    if notes is not None:
        (root / f"AniPlayer-{version}{suffix}.md").write_text(notes, encoding="utf-8")


def test_notes_sidecar_is_picked_up(tmp_path):
    _write_release(tmp_path, "1.0.2", notes="修复锁屏无法解锁\n更新弹窗显示更新内容")
    releases = scan_app_releases(tmp_path)
    assert len(releases) == 1
    item = releases[0]
    assert item["version"] == "1.0.2"
    assert item["variant"] == "release"
    assert "锁屏" in item["notes"]
    assert item["download_url"].endswith("AniPlayer-1.0.2.apk")


def test_missing_sidecar_yields_empty_notes(tmp_path):
    _write_release(tmp_path, "1.0.3")
    releases = scan_app_releases(tmp_path)
    assert releases[0]["notes"] == ""


def test_debug_variant_reads_debug_notes_only(tmp_path):
    _write_release(tmp_path, "2.0.0", variant="debug", notes="debug channel notes")
    releases = scan_app_releases(tmp_path)
    assert releases[0]["variant"] == "debug"
    assert releases[0]["notes"] == "debug channel notes"


def test_releases_sorted_desc_and_stray_files_ignored(tmp_path):
    _write_release(tmp_path, "1.0.1", notes="old")
    _write_release(tmp_path, "1.10.0", notes="new")
    (tmp_path / "README.txt").write_text("ignore me")
    (tmp_path / "AniPlayer-1.0.0.md").write_text("orphan notes without apk")
    releases = scan_app_releases(tmp_path)
    assert [item["version"] for item in releases] == ["1.10.0", "1.0.1"]
    assert {item["notes"] for item in releases} == {"old", "new"}


def test_long_notes_truncated_to_limit(tmp_path):
    _write_release(tmp_path, "3.0.0", notes="字" * 5000)
    assert len(scan_app_releases(tmp_path)[0]["notes"]) == 4000


def test_notes_trimmed_and_sha256_present(tmp_path):
    _write_release(tmp_path, "4.0.0", notes="  padded  \n")
    item = scan_app_releases(tmp_path)[0]
    assert item["notes"] == "padded"
    assert len(item["sha256"]) == 64


def test_missing_directory_returns_empty(tmp_path):
    assert scan_app_releases(tmp_path / "nope") == []


def test_replaced_same_size_and_mtime_apk_never_reuses_predecessor_hash(tmp_path):
    import hashlib
    import os

    _write_release(tmp_path, "2.0.1")
    package = next(tmp_path.glob("*.apk"))
    old = package.stat()
    first = scan_app_releases(tmp_path)[0]
    replacement = tmp_path / "upload"
    data = b"x" * old.st_size
    replacement.write_bytes(data)
    os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
    replacement.replace(package)
    current = scan_app_releases(tmp_path)[0]
    assert current["sha256"] != first["sha256"]
    assert current["sha256"] == hashlib.sha256(data).hexdigest()


def test_links_broken_sidecars_and_non_regular_entries_do_not_break_the_channel(tmp_path):
    directory = tmp_path / "channel"
    directory.mkdir()
    elsewhere = tmp_path / "other"
    elsewhere.write_bytes(b"not a release")
    _write_release(directory, "1.0.4")
    _write_release(directory, "1.0.5")
    (directory / "AniPlayer-2.0.0.apk").symlink_to(elsewhere)
    (directory / "AniPlayer-2.1.0.apk").mkdir()
    (directory / "AniPlayer-1.0.4.md").symlink_to(elsewhere)
    (directory / "AniPlayer-1.0.5.md").write_bytes(b"\xff")
    rows = scan_app_releases(directory)
    assert [row["version"] for row in rows] == ["1.0.5", "1.0.4"]
    assert all(not row["notes"] for row in rows)


def test_channel_routes_need_permission_keep_history_and_run_cold_scan_off_event_loop(tmp_path, monkeypatch):
    import asyncio
    from dataclasses import replace

    from ab_monitor.api import app_releases
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    from tests.test_runtime_factory_domain import _config

    config = replace(_config(tmp_path), legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    root = config.app_releases_dir
    root.mkdir(parents=True, exist_ok=True)
    _write_release(root, "3.0.1", "debug", notes="preview")
    _write_release(root, "2.2.0", notes="current")
    _write_release(root, "2.1.0")
    (root / "AniPlayer-4.0.0.apk").symlink_to(root / "AniPlayer-2.1.0.apk")
    scans = []

    def observe(path):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            scans.append(path)
        return scan_app_releases(path)

    monkeypatch.setattr(app_releases, "scan_app_releases", observe)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        endpoint = "/api/v1/app/latest"
        assert client.get(endpoint).status_code in (401, 403)
        assert not scans
        assert client.post("/api/auth/setup", json={"username": "tester", "password": "testing-only"}).status_code == 200
        payload = client.get(endpoint).json()
        assert scans == [root]
        assert payload["latest"]["version"] == "2.2.0"
        assert payload["latest"]["notes"] == "current"
        assert len(payload["releases"]) == 3
        assert client.get(payload["latest"]["download_url"]).content == b"apk-bytes"
        for name in ("AniPlayer-4.0.0.apk", "AniPlayer-2.2.0.md", "missing.apk", "AniPlayer-2.2.1.apk"):
            assert client.get("/api/v1/app/download/" + name).status_code == 404
