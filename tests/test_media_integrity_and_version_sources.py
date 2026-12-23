# fmt: off
"""多版本片源聚合与完整性如实状态回归(截断标记实现见 rules/matroska_text 与 FM 批 17 用例)。"""
from __future__ import annotations

import os
from contextlib import ExitStack
from pathlib import Path

import pytest

# ---------- 投影: 残缺件如实状态 ----------

class _StubRepository:
    def __init__(self, files: list[dict], root_host: str):
        self._files = files
        self._root_host = root_host

    def files_for_item(self, item_id: int) -> list[dict]:
        return list(self._files)

    def get_root(self, root_id: int) -> dict:
        return {"id": root_id, "host_path": self._root_host, "name": "主媒体目录",
                "downloader_path": "", "is_primary": True}


def _projection(files: list[dict], root_host: str):
    from ab_monitor.catalog.media_projection import MediaCatalogProjection

    return MediaCatalogProjection(
        repository=_StubRepository(files, root_host),
        provider_identity=lambda item: {},
        review_unknown_pairs=lambda pairs: None,
        qb_index_source=lambda: None,
    )


def _movie_item() -> dict:
    return {
        "id": 9, "library_key": "media-9", "relative_path": "Movie", "root_id": 1,
        "title": "剧场版", "original_title": "劇場版", "season": 1,
        "installment_kind": "movie", "scrape_state": "matched",
        "bangumi_subject_id": 12576, "year": 2010, "metadata": {},
    }


def test_projection_keeps_complete_probe_playable(tmp_path: Path) -> None:
    row = {
        "id": 1, "item_id": 9, "filename": "Movie [1080p].mkv", "size": 1_000,
        "mtime_ns": 1, "fingerprint": "a", "episode": 1.0, "season": 1, "episode_kind": "sp",
        "media_info": {"codec_name": "h264", "duration": 3028.0}, "available": True,
        "missing_scans": 0, "last_seen_at": 0.0, "relative_path": "Movie [1080p].mkv",
    }
    entry = _projection([row], str(tmp_path))._virtual_item(_movie_item())
    statuses = {row_["episode"]: row_["status"] for row_ in entry["episode_statuses"]}
    assert statuses.get(1.0) == "complete"
    assert entry["local"]["completed_video_count"] == 1


def test_projection_marks_truncated_episode_incomplete(tmp_path: Path) -> None:
    row = {
        "id": 2, "item_id": 9, "filename": "Movie-truncated.mkv", "size": 200,
        "mtime_ns": 2, "fingerprint": "b", "episode": 1.0, "season": 1, "episode_kind": "sp",
        "media_info": {"codec_name": "h264", "duration": 3028.0, "truncated": True},
        "available": True, "missing_scans": 0, "last_seen_at": 0.0,
        "relative_path": "Movie-truncated.mkv",
    }
    entry = _projection([row], str(tmp_path))._virtual_item(_movie_item())
    statuses = {row_["episode"]: row_["status"] for row_ in entry["episode_statuses"]}
    assert statuses.get(1.0) == "incomplete"
    assert entry["local"]["completed_video_count"] == 0
    assert entry["local"]["episodes"] == []
    # 残缺行不再具备播放 completed 标记(播放候选链按 completed 过滤)
    assert entry["local"]["files"][0]["completed"] is False


# ---------- 播放源: 同 subject 多副本聚合 ----------

class _SourcesHarness:
    """只装配合并助手所需依赖(object.__new__ 绕过完整构造)。"""

    def __new__(cls, items: dict, candidates_by_item: dict):
        from ab_monitor.playback.sources import PlaybackSourcesService

        instance = object.__new__(PlaybackSourcesService)
        instance.status_item_by_id = lambda identifier: items.get(identifier)
        instance.video_candidates_for_item = lambda item, episode, kind: list(
            candidates_by_item.get(item["id"], []))
        return instance


def _candidate(path: str) -> dict:
    return {"path": Path(path), "name": Path(path).name, "relative": Path(path).name,
            "size": 123, "mtime": 0.0, "_stream_version": "v1", "manual_upload": False,
            "source_id": f"media-file-{path}", "source_label": "主媒体目录",
            "media_info": {"codec_name": "h264", "height": 1080}}


def test_merge_appends_sibling_copies_with_labels_and_stable_indices(tmp_path: Path) -> None:
    from ab_monitor.playback.sources import PlaybackSourcesService

    own = {"id": 101, "title": "天降之物 计时的悲伤女神", "bangumi_tv": {"subject_id": 12576},
           "series_entries": [{"id": 101}, {"id": 102}]}
    sibling = {"id": 102, "title": "天降之物 计时的悲伤女神 (副本)", "bangumi_tv": {"subject_id": 12576}}
    service = _SourcesHarness(
        {101: own, 102: sibling},
        {102: [_candidate(str(tmp_path / "copy" / "movie.mkv"))]},
    )
    own_candidates = [_candidate(str(tmp_path / "movie.mkv"))]
    merged = PlaybackSourcesService._merge_same_subject_alternates(service, own, own_candidates, 1.0, "sp")
    assert len(merged) == 2
    assert merged[0]["index"] == 0 and "copy_label" not in merged[0]
    assert merged[1]["copy_label"] == "天降之物 计时的悲伤女神 (副本)"
    assert merged[1]["index"] == 1


def test_merge_skips_foreign_subjects_and_duplicate_paths(tmp_path: Path) -> None:
    from ab_monitor.playback.sources import PlaybackSourcesService

    own = {"id": 101, "title": "A", "bangumi_tv": {"subject_id": 12576},
           "series_entries": [{"id": 101}, {"id": 102}, {"id": 103}]}
    same_subject = {"id": 102, "title": "A-copy", "bangumi_tv": {"subject_id": 12576}}
    other_subject = {"id": 103, "title": "B", "bangumi_tv": {"subject_id": 999}}
    service = _SourcesHarness(
        {101: own, 102: same_subject, 103: other_subject},
        {102: [_candidate(str(tmp_path / "own.mkv")), _candidate(str(tmp_path / "copy" / "x.mkv"))],
         103: [_candidate(str(tmp_path / "other" / "y.mkv"))]},
    )
    merged = PlaybackSourcesService._merge_same_subject_alternates(
        service, own, [_candidate(str(tmp_path / "own.mkv"))], 1.0, "sp")
    # 同路径去重 + 异 subject 跳过 → 仅副本的新文件入选
    assert [str(row["path"]) for row in merged] == [str(tmp_path / "own.mkv"), str(tmp_path / "copy" / "x.mkv")]
    assert merged[1]["copy_label"] == "A-copy"


def test_merge_noop_without_subject_or_candidates(tmp_path: Path) -> None:
    from ab_monitor.playback.sources import PlaybackSourcesService

    own = {"id": 101, "title": "A", "bangumi_tv": {}, "series_entries": [{"id": 101}]}
    service = _SourcesHarness({101: own}, {})
    base = [_candidate(str(tmp_path / "own.mkv"))]
    assert PlaybackSourcesService._merge_same_subject_alternates(service, own, base, 1.0, "tv") is base
    assert PlaybackSourcesService._merge_same_subject_alternates(service, own, [], 1.0, "tv") == []


# Preallocated torrents can retain the right length and a readable codec.
@pytest.fixture
def writers():
    # Keep the writer alive as during a download. APFS can allocate small
    # gaps automatically on the last writable close.
    if not hasattr(os, "SEEK_HOLE"):
        pytest.skip("filesystem extent reporting is unavailable")
    with ExitStack() as stack:
        yield stack


def _partial_video(writers: ExitStack, path: Path, box: bytes, *, missing: bool = True) -> None:
    """A valid-sized container with one missing extent or fully written bytes."""
    payload = 3 * 1024 * 1024
    if path.suffix == ".mp4":
        header = b"\0\0\0\x0cftypisom\0\0\0\x08moov" + (8 + payload).to_bytes(4, "big") + box
    else:
        def element(tag: bytes, size: int) -> bytes:
            return tag + (0x10000000 | size).to_bytes(4, "big")

        doc = b"\x42\x82\x88matroska"
        cluster = element(box, payload)
        header = element(b"\x1a\x45\xdf\xa3", len(doc)) + doc
        header += element(b"\x18\x53\x80\x67", len(cluster) + payload) + cluster
    start = 1024 * 1024
    length = 128 * 1024
    stream = writers.enter_context(path.open("wb"))
    stream.write(header + b"x" * (start - len(header)))
    if missing:
        stream.seek(length, 1)
    else:
        stream.write(b"y" * length)
    stream.write(b"z" * (payload + len(header) - start - length))
    stream.flush()


def test_missing_video_extents_excluded_from_scanning_and_streaming(tmp_path: Path, writers) -> None:
    from ab_monitor.catalog.scanning import scan_files
    from ab_monitor.matroska_text import path_container_is_truncated
    from ab_monitor.media_storage import MediaStorageGuard

    guard = MediaStorageGuard(probe_timeout=3.0)
    for suffix, media, padding in ((".mp4", b"mdat", b"free"), (".mkv", b"\x1f\x43\xb6\x75", b"\xec")):
        directory = tmp_path / suffix[1:]
        directory.mkdir()
        partial = directory / ("Show - 01" + suffix)
        intact = directory / ("Show - 02" + suffix)
        reserved = directory / ("Show - 03" + suffix)
        _partial_video(writers, partial, media)
        _partial_video(writers, intact, media, missing=False)
        _partial_video(writers, reserved, padding)
        assert partial.stat().st_size == intact.stat().st_size
        assert path_container_is_truncated(partial)
        assert not path_container_is_truncated(intact)
        assert not path_container_is_truncated(reserved)
        with pytest.raises(ValueError, match="不完整"):
            guard.probe_readable(partial, check_matroska=True)
        for tasks in ({}, {str(partial): {"progress": 1.0}}):
            rows = scan_files(directory, tasks)["files"]
            assert {r["name"] for r in rows if r["completed"]} == {intact.name, reserved.name}
            assert next(r for r in rows if r["name"] == partial.name)["truncated"]


def test_sparse_header_and_unsupported_extent_queries(tmp_path: Path, writers, monkeypatch) -> None:
    from ab_monitor.matroska_text import path_container_is_truncated

    path = tmp_path / "Show - 03.webm"
    stream = writers.enter_context(path.open("wb"))
    stream.seek(128 * 1024)
    stream.write(b"x" * (3 * 1024 * 1024))
    stream.flush()
    assert path_container_is_truncated(path)
    monkeypatch.delattr(os, "SEEK_HOLE", raising=False)
    assert not path_container_is_truncated(path)
    mp4 = path.with_suffix(".mp4")
    mp4.write_bytes(b"\0\0\0\x20mdatpartial!")
    assert path_container_is_truncated(mp4)


def test_cached_probe_rechecks_missing_extent_and_recovers_after_fill(tmp_path: Path, writers) -> None:
    from test_media_scan_execution import fixture

    library, jobs, initial, rid = fixture(tmp_path)
    path = next(library.capabilities.roots.host_path().rglob("EP01.mp4"))
    _partial_video(writers, path, b"mdat")
    library.run_scan_job(initial)
    assert jobs.get(initial)["status"] == "succeeded"
    repository = library.repository
    [item] = repository.list_items()

    def read():
        return next(r for r in repository.files_for_item(item["id"]) if r["filename"] == path.name)

    first = read()
    assert first["media_info"].get("truncated") is True
    # Same inode and fingerprint as a pre-upgrade successful codec-only scan.
    assert repository.save_file_probe(first["id"], first["fingerprint"], {"duration": 10})
    calls = []
    library.capabilities.video_metadata = lambda video: calls.append(video) or {"duration": 10}
    library.scan_root(rid)
    assert read()["media_info"] == {"duration": 10, "truncated": True}
    assert not calls
    view = library._catalog_projection()._virtual_item(item)
    assert [r["status"] for r in view["episode_statuses"] if r["episode"] == 1] == ["incomplete"]
    with path.open("r+b") as stream:
        stream.seek(1024 * 1024)
        stream.write(b"y" * (128 * 1024))
    library.scan_root(rid)
    assert calls == [path]
    assert read()["media_info"] == {"duration": 10}
    assert read()["fingerprint"] != first["fingerprint"]


def test_matroska_trailing_hole_requires_broken_segment_evidence(tmp_path: Path, writers) -> None:
    from ab_monitor.matroska_text import path_container_is_truncated

    # A trailing allocation by itself is outside the declared media segment.
    doc = b"\x1a\x45\xdf\xa3\x8b\x42\x82\x88matroska"
    cluster = b"\x1f\x43\xb6\x75\x87" + b"x" * 7
    for missing in (0, 1, 8):
        path = tmp_path / f"segment-{missing}.mkv"
        stream = writers.enter_context(path.open("wb"))
        payload = cluster * 4 + b"\x1f\x43\xb6\x75" + bytes([0x87 + missing]) + b"y" * 7
        stream.write(doc + b"\x18\x53\x80\x67" + bytes([0x80 + len(payload)]) + payload)
        stream.seek(1024 * 1024)
        stream.write(b"x" * 4096)
        stream.flush()
        assert path_container_is_truncated(path) == bool(missing)
