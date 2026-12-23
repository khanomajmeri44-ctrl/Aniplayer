"""刮削文件 sidecar(番剧同目录)开关与写入回归。

- media_roots.scrape_sidecar 每根开关(默认关=只存应用内), 含加列迁移; 
- write_sidecar 写 tvshow.nfo + poster.<ext>, NFO 须能被本应用
  MediaLibraryService._nfo_hints 读回(bangumi/tmdb/imdb id 往返一致); 
- 关闭/不可写/取图失败只记报告, 绝不抛出影响刮削主流程。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ab_monitor.repositories.media import MediaRepository
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.scrape_sidecar import (
    build_tvshow_nfo,
    detect_image_ext,
    sidecar_enabled,
    write_sidecar,
)


def _repo(tmp_path: Path) -> MediaRepository:
    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    return MediaRepository(state)


def _item(item_id: int = 7) -> dict:
    return {
        "id": item_id,
        "title": "葬送的芙莉莲",
        "original_title": "葬送のフリーレン",
        "year": 2023,
        "season": 1,
        "bangumi_subject_id": 400602,
        "tmdb_id": 209867,
        "tmdb_media_type": "tv",
        "imdb_id": "",
        "relative_path": "葬送的芙莉莲",
        "scrape_state": "matched",
        "metadata": {
            "summary": "勇者与魔法使的旅途<续>。",
            "rating": {"score": 9.1, "total": 12345},
            "images": {"large": "https://lain.bgm.tv/pic/cover/l/ab/cd/400602.jpg"},
        },
    }


def test_scrape_sidecar_defaults_off_and_persists_per_root(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    root = repo.create_root({"name": "默认根", "host_path": "/data/a", "downloader_path": "/downloads"})
    assert root["scrape_sidecar"] is False, "开关默认关（保持应用内存储的现状）"
    flipped = repo.patch_root(root["id"], {"scrape_sidecar": True})
    assert flipped["scrape_sidecar"] is True
    reread = repo.get_root(root["id"])
    assert reread is not None and reread["scrape_sidecar"] is True
    other = repo.create_root({"name": "另一根", "host_path": "/data/b", "scrape_sidecar": True})
    assert other["scrape_sidecar"] is True
    assert repo.get_root(root["id"])["scrape_sidecar"] is True, "每个资源盘独立设置"


def test_media_roots_gain_scrape_sidecar_column_on_migration(tmp_path: Path) -> None:
    """旧库(无该列)经 initialize 加列后默认 0, 既有行不受影响。"""
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE media_roots (id INTEGER PRIMARY KEY, name TEXT NOT NULL,"
        " host_path TEXT NOT NULL UNIQUE, enabled INTEGER NOT NULL DEFAULT 1,"
        " llm_assist INTEGER NOT NULL DEFAULT 1, created_at REAL, updated_at REAL)"
    )
    conn.execute(
        "INSERT INTO media_roots (name, host_path, enabled, llm_assist, created_at, updated_at)"
        " VALUES ('旧根', '/data/old', 1, 1, 1.0, 1.0)"
    )
    conn.commit()
    conn.close()
    state = StateRepository(db)
    state.initialize()
    columns = {row[1] for row in sqlite3.connect(db).execute("PRAGMA table_info(media_roots)").fetchall()}
    assert "scrape_sidecar" in columns
    value = sqlite3.connect(db).execute("SELECT scrape_sidecar FROM media_roots").fetchone()[0]
    assert value == 0


def test_build_tvshow_nfo_round_trips_through_app_nfo_hints(tmp_path: Path) -> None:
    from ab_monitor.services.media_library import MediaLibraryService

    item = _item()
    item["imdb_id"] = "tt20986700"
    nfo = build_tvshow_nfo(item, item["metadata"])
    assert "<tvshow>" in nfo and "<title>葬送的芙莉莲</title>" in nfo
    assert "<bangumiid>400602</bangumiid>" in nfo
    assert '<uniqueid type="bangumi" default="true">400602</uniqueid>' in nfo
    assert "<tmdbid>209867</tmdbid>" in nfo
    assert "tt20986700" in nfo
    assert "勇者与魔法使的旅途&lt;续&gt;。" in nfo, "XML 特殊字符必须转义"
    # 本应用读取器(_nfo_hints)的解析规则必须能从写出的 NFO 恢复 id(防自不兼容)。
    (tmp_path / "tvshow.nfo").write_text(nfo, encoding="utf-8")
    hints = MediaLibraryService._nfo_hints(tmp_path)
    assert hints.get("bangumi_subject_id") == 400602
    assert hints.get("tmdb_id") == 209867
    assert hints.get("imdb_id") == "tt20986700"


def test_write_sidecar_writes_nfo_and_poster_when_enabled(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path / "media"), "scrape_sidecar": True}
    item = _item()
    static_dir = tmp_path / "static"
    calls: list[str] = []

    def fetch_poster(url: str) -> tuple[bytes, str] | None:
        calls.append(url)
        return b"\xff\xd8\xff\xe0posterbytes", "image/jpeg"

    report = write_sidecar(item, root, item["metadata"], static_dir=static_dir, fetch_poster=fetch_poster)
    assert report["nfo"] is True and report["poster"] is True
    assert report["poster_source"] == "remote"
    assert calls == ["https://lain.bgm.tv/pic/cover/l/ab/cd/400602.jpg"]
    directory = tmp_path / "media" / "葬送的芙莉莲"
    assert (directory / "tvshow.nfo").is_file()
    assert (directory / "poster.jpg").read_bytes().startswith(b"\xff\xd8\xff")
    assert not list(directory.glob(".*tmp")), "临时文件不得残留"


def test_write_sidecar_skips_when_disabled_or_root_empty(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path / "media"), "scrape_sidecar": False}
    report = write_sidecar(_item(), root, {}, static_dir=tmp_path, fetch_poster=None)
    assert report.get("skipped") == "disabled"
    assert not (tmp_path / "media").exists()
    assert write_sidecar(_item(), None, {}, static_dir=tmp_path)["skipped"] == "disabled"
    assert sidecar_enabled(None) is False


def test_write_sidecar_prefers_manual_cover_file_before_remote(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path / "media"), "scrape_sidecar": True}
    static_dir = tmp_path / "static"
    covers = static_dir / "media-covers"
    covers.mkdir(parents=True)
    (covers / "abcdef.png").write_bytes(b"\x89PNGmanualcover")
    item = _item()
    item["metadata"]["manual"] = {"cover": "/static/media-covers/abcdef.png"}
    remote: list[str] = []

    def fetch_poster(url: str) -> tuple[bytes, str] | None:
        remote.append(url)
        return b"\xff\xd8\xff", "image/jpeg"

    report = write_sidecar(item, root, item["metadata"], static_dir=static_dir, fetch_poster=fetch_poster)
    assert report["poster"] is True and report["poster_source"] == "manual-cover"
    assert remote == [], "已有应用内封面文件时不得再走网络"
    assert (tmp_path / "media" / "葬送的芙莉莲" / "poster.png").read_bytes() == b"\x89PNGmanualcover"


def test_write_sidecar_tolerates_unwritable_dir_and_bad_image(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path / "media"), "scrape_sidecar": True}
    item = _item()
    # 取图器返回不支持的类型: nfo 仍写入, poster 报告失败但不抛出。
    report = write_sidecar(item, root, item["metadata"], static_dir=tmp_path,
                           fetch_poster=lambda url: (b"<html>", "text/html"))
    assert report["nfo"] is True and report["poster"] is False
    assert any("poster" in e for e in report["errors"])
    # 目录不可写: 折叠为 errors, 不抛出。
    readonly = tmp_path / "ro"
    readonly.mkdir()
    readonly.chmod(0o555)
    try:
        broken_root = {"host_path": str(readonly), "scrape_sidecar": True}
        report = write_sidecar(item, broken_root, {}, static_dir=tmp_path)
        assert report["nfo"] is False and report["errors"]
    finally:
        readonly.chmod(0o755)


def test_detect_image_ext_by_magic_and_type() -> None:
    assert detect_image_ext(b"\xff\xd8\xffabc") == ".jpg"
    assert detect_image_ext(b"\x89PNG\r\n") == ".png"
    assert detect_image_ext(b"RIFFxxxxWEBP") == ".webp"
    assert detect_image_ext(b"??", "image/webp; charset=x") == ".webp"
    assert detect_image_ext(b"??", "text/html") == ""
