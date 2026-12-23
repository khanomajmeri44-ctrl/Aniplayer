"""Regression tests for comprehensive media scraping audit fixes."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.integrations.tmdb import TmdbClient, TmdbError
from ab_monitor.repositories.media import MediaRepository
from ab_monitor.repositories.state import StateRepository
from ab_monitor.rules.review_titles import scrape_review_display_title
from ab_monitor.services.media_library import _SCAN_STOP, MediaLibraryService
from ab_monitor.services.media_manual_metadata import save_manual_cover
from ab_monitor.services.media_provider_binding import tmdb_media_type_order
from ab_monitor.services.scrape_sidecar import detect_image_ext, write_sidecar
from capability_test_support import inject_media_test_ports, new_media_test_service


def _repo(tmp_path: Path) -> MediaRepository:
    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    return MediaRepository(state)


def _service(
    tmp_path: Path,
    *,
    scrape_sidecar: bool = False,
    frame_identify: bool = False,
    ai_client: Any = None,
) -> tuple[MediaLibraryService, MediaRepository, dict[str, Any]]:
    root_dir = tmp_path / "library"
    root_dir.mkdir(parents=True, exist_ok=True)
    repo = _repo(tmp_path)
    root = repo.create_root({
        "name": "主库",
        "host_path": str(root_dir),
        "downloader_path": "/downloads",
        "scrape_sidecar": scrape_sidecar,
    })
    service = new_media_test_service()
    service.repository = repo
    static_dir = tmp_path / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    service.runtime = inject_media_test_ports(SimpleNamespace(
        monitor=SimpleNamespace(
            static_dir=static_dir,
            bgm=SimpleNamespace(
                subject=lambda subject_id, **_kw: {
                    "id": int(subject_id),
                    "name": f"Original {subject_id}",
                    "name_cn": f"番剧 {subject_id}",
                    "summary": "简介",
                    "images": {"large": f"https://lain.bgm.tv/{subject_id}.jpg"},
                    "rating": {"score": 8.4, "total": 500},
                    "date": "2023-10-01",
                    "eps": 12,
                },
                episodes=lambda _id, **_kw: [],
                search_subject=lambda _q, **_kw: {"data": []},
            ),
            cache=SimpleNamespace(get=lambda *_a, **_kw: None, set=lambda *_a, **_kw: None, get_any=lambda *_a, **_kw: None),
            app_settings=SimpleNamespace(private_payload=lambda: {"ai": {"scrape_frame_identify": frame_identify}}),
            ai_client=lambda: ai_client if ai_client is not None else SimpleNamespace(available=lambda: False),
            video_metadata=lambda _p: {"duration": 1400.0},
            settings=SimpleNamespace(ffmpeg_path="ffmpeg"),
        ),
        images_provider=SimpleNamespace(
            feature_image=lambda _url, _purpose: SimpleNamespace(content=b"\xff\xd8\xffposter", content_type="image/jpeg")
        ),
    ))
    service.tmdb = SimpleNamespace(enabled=lambda: False)
    return service, repo, root


def test_ignored_review_deletes_pending_candidates_and_leaves_list_reviews(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    root = repo.create_root({"name": "r", "host_path": str(tmp_path)})
    item = repo.upsert_item(root["id"], "ShowA", {"folder_name": "ShowA", "title": "ShowA"})
    repo.replace_candidates(item["id"], [{"provider": "bangumi", "provider_id": "101", "title": "ShowA", "score": 0.6}])
    assert len(repo.list_reviews()) == 1

    repo.apply_item_metadata(item["id"], {"title": "ShowA", "metadata": {}}, state="ignored", confidence=0.0)
    assert repo.list_reviews() == []


def test_review_item_with_zero_stored_candidates_falls_back_to_unmatched_and_remains_visible(tmp_path: Path) -> None:
    service, repo, root = _service(tmp_path)
    item = repo.upsert_item(root["id"], "ShowB", {"folder_name": "ShowB", "title": "ShowB"})
    first = repo.replace_candidates(item["id"], [{"provider": "bangumi", "provider_id": "202", "title": "ShowB", "score": 0.6}])
    repo.resolve_review(first[0]["id"])  # now reserved in history

    service._bangumi_candidates = lambda _item, force=False: [  # type: ignore[method-assign]
        {"provider": "bangumi", "provider_id": "202", "title": "ShowB", "score": 0.6},
    ]
    outcome = service.scrape_item(item["id"], force=True)
    assert outcome["scrape_state"] == "unmatched"
    reviews = repo.list_reviews()
    assert len(reviews) == 1 and reviews[0]["item"]["id"] == item["id"]
    assert reviews[0]["candidates"] == []

    # Legacy DB rows already stuck in state="review" with 0 pending candidates must also surface & be bindable.
    repo.apply_item_metadata(item["id"], {"title": "ShowB", "metadata": {}}, state="review", confidence=0.5)
    reviews_after = repo.list_reviews()
    assert len(reviews_after) == 1 and reviews_after[0]["item"]["id"] == item["id"]
    revision = reviews_after[0]["item"]["updated_at"]
    bound = service.resolve_provider_id(item["id"], "bangumi", "303", expected_review_revision=revision)
    assert bound["scrape_state"] == "matched"
    assert bound["bangumi_subject_id"] == 303


def test_clearing_manual_fields_restores_db_columns_and_syncs_reviews(tmp_path: Path) -> None:
    service, repo, root = _service(tmp_path)
    item = repo.upsert_item(root["id"], "MyAnime (2022)", {"folder_name": "MyAnime (2022)", "title": "MyAnime", "year": 2022})
    service.apply_manual_metadata(item["library_key"], {"title": "手写名", "original_title": "ManualJP", "year": 2025})
    edited = repo.get_item(item["id"])
    assert edited is not None and edited["title"] == "手写名" and edited["original_title"] == "ManualJP" and edited["year"] == 2025

    # Rescan upsert_item on unmatched item must NOT wipe manual overrides.
    rescanned = repo.upsert_item(root["id"], "MyAnime (2022)", {"folder_name": "MyAnime (2022)", "title": "MyAnime", "year": 2022})
    assert rescanned["title"] == "手写名" and rescanned["original_title"] == "ManualJP" and rescanned["year"] == 2025

    # Clearing manual fields on unmatched item restores folder identity columns.
    cleared = service.apply_manual_metadata(item["library_key"], {"title": "", "original_title": "", "year": 0})
    assert cleared["title"] == "MyAnime"
    assert cleared["original_title"] == ""
    assert cleared["year"] == 2022

    # Clearing manual title on matched item rescrapes provider title & syncs review jobs.
    sync_calls: list[str] = []
    service.sync_review_jobs = lambda: sync_calls.append("synced")  # type: ignore[method-assign]
    service.apply_manual_metadata(item["library_key"], {"bangumi_subject_id": 500, "title": "临时名"})
    assert repo.get_item(item["id"])["title"] == "临时名"
    restored = service.apply_manual_metadata(item["library_key"], {"title": ""})
    assert restored["title"] == "番剧 500"
    assert len(sync_calls) >= 2


def test_frame_identify_auto_match_persists_note_keeps_manual_and_writes_sidecar(tmp_path: Path, monkeypatch: Any) -> None:
    vision_ai = SimpleNamespace(
        available=lambda: True,
        chat_json=lambda *_a, **_kw: {"provider": "bangumi", "provider_id": "777", "confidence": 0.92, "explanation": "画风吻合"},
    )
    service, repo, root = _service(tmp_path, scrape_sidecar=True, frame_identify=True, ai_client=vision_ai)
    anime_dir = Path(root["host_path"]) / "MysteryAnime"
    anime_dir.mkdir(parents=True, exist_ok=True)
    (anime_dir / "EP01.mkv").write_bytes(b"video")

    item = repo.upsert_item(root["id"], "MysteryAnime", {"folder_name": "MysteryAnime", "title": "MysteryAnime"})
    repo.upsert_file(item["id"], "EP01.mkv", {"filename": "EP01.mkv", "size": 1000, "mtime_ns": 1, "fingerprint": "fp1"})
    service.apply_manual_metadata(item["library_key"], {"title": "自定义标题"})

    monkeypatch.setattr(MediaLibraryService, "_extract_video_frames", lambda self, path, count=3: [b"\xff\xd8a", b"\xff\xd8b"])
    service._bangumi_candidates = lambda _item, force=False: [  # type: ignore[method-assign]
        {"provider": "bangumi", "provider_id": "777", "title": "番剧 777", "score": 0.45},
    ]

    result = service.scrape_item(item["id"], force=True)
    assert result["frame_identify"] == "auto"
    saved = repo.get_item(item["id"])
    assert saved is not None
    assert saved["scrape_state"] == "matched"
    assert saved["title"] == "自定义标题"
    assert saved["metadata"]["frame_identify"]["auto_applied"] is True
    assert saved["metadata"]["frame_identify"]["confidence"] == 0.92
    assert (anime_dir / "tvshow.nfo").is_file()


def test_resolve_candidate_and_provider_id_reconcile_stale_pin_and_sync_sidecar(tmp_path: Path) -> None:
    service, repo, root = _service(tmp_path, scrape_sidecar=True)
    anime_dir = Path(root["host_path"]) / "PinnedShow"
    anime_dir.mkdir(parents=True, exist_ok=True)
    item = repo.upsert_item(root["id"], "PinnedShow", {"folder_name": "PinnedShow", "title": "PinnedShow"})
    # Seed an old stale bangumi_subject_id pin plus a manual title override.
    repo.update_item_manual(
        item["id"],
        {"manual": {"title": "保留手写名"}, "provider_hints": {"bangumi_subject_id": 111}},
        {"title": "保留手写名", "bangumi_subject_id": 111},
    )
    candidates = repo.replace_candidates(item["id"], [
        {"provider": "bangumi", "provider_id": "222", "title": "番剧 222", "score": 0.8},
    ])
    resolved = service.resolve_candidate(candidates[0]["id"], expected_item_id=item["id"])
    assert resolved["bangumi_subject_id"] == 222
    assert resolved["title"] == "保留手写名"
    assert "bangumi_subject_id" not in (resolved["metadata"].get("provider_hints") or {})
    assert (anime_dir / "tvshow.nfo").is_file()

    # Now bind directly via resolve_provider_id to another subject -> updates & syncs sidecar.
    bound = service.resolve_provider_id(item["id"], "bangumi", "333")
    assert bound["bangumi_subject_id"] == 333
    assert bound["title"] == "保留手写名"
    assert "<bangumiid>333</bangumiid>" in (anime_dir / "tvshow.nfo").read_text(encoding="utf-8")


def test_tmdb_media_type_disambiguation_and_nfo_tmdbtype_parsing(tmp_path: Path) -> None:
    movie_dir = tmp_path / "MovieItem"
    movie_dir.mkdir()
    (movie_dir / "tvshow.nfo").write_text(
        "<tvshow><tmdbid>555</tmdbid><tmdbtype>movie</tmdbtype></tvshow>",
        encoding="utf-8",
    )
    hints = MediaLibraryService._nfo_hints(movie_dir)
    assert hints["tmdb_id"] == 555
    assert hints["tmdb_media_type"] == "movie"
    assert tmdb_media_type_order({"installment_kind": "tv"}, hints) == ("movie", "tv")
    assert tmdb_media_type_order({"installment_kind": "movie"}) == ("movie", "tv")
    assert tmdb_media_type_order({"installment_kind": "tv"}) == ("tv", "movie")

    # Verify bind_provider_metadata queries movie before tv for movie items.
    service, repo, root = _service(tmp_path)
    item = repo.upsert_item(
        root["id"], "MyMovie", {"folder_name": "MyMovie", "title": "MyMovie", "installment_kind": "movie"},
    )
    seen_order: list[str] = []

    def fake_detail(media_type: str, tmdb_id: int, **_kw: Any) -> dict[str, Any]:
        seen_order.append(media_type)
        return {
            "id": tmdb_id,
            "title": "剧场版示例",
            "original_title": "Movie Example",
            "release_date": "2020-05-01",
            "overview": "movie plot",
            "external_ids": {},
        }

    service.tmdb = SimpleNamespace(enabled=lambda: True, detail=fake_detail, season=lambda *_a, **_kw: {})
    bound = service.resolve_provider_id(item["id"], "tmdb", "555")
    assert seen_order and set(seen_order) == {"movie"}
    assert bound["tmdb_media_type"] == "movie"
    assert bound["installment_kind"] == "movie"
    assert bound["metadata"]["eps"] == 1
    assert bound["metadata"]["official_completed"] is True


def test_tmdb_metadata_season_eps_future_movie_and_external_ids_resilience(tmp_path: Path) -> None:
    service, repo, root = _service(tmp_path)
    tv_item = repo.upsert_item(root["id"], "MultiSeason", {"folder_name": "MultiSeason", "title": "MultiSeason", "season": 2})

    def fake_detail(media_type: str, tmdb_id: int, **_kw: Any) -> dict[str, Any]:
        if media_type == "tv":
            return {
                "id": tmdb_id,
                "name": "多季番",
                "original_name": "Multi",
                "first_air_date": "2021-01-01",
                "number_of_episodes": 36,
                "seasons": [
                    {"season_number": 1, "episode_count": 12},
                    {"season_number": 2, "episode_count": 13},
                ],
                "status": "Returning Series",
                "external_ids": {},
            }
        future = (date.today() + timedelta(days=30)).isoformat()
        return {
            "id": tmdb_id,
            "title": "未上映剧场版",
            "original_title": "Future Movie",
            "release_date": future,
            "status": "Planned",
            "external_ids": {},
        }

    service.tmdb = SimpleNamespace(
        enabled=lambda: True,
        detail=fake_detail,
        season=lambda *_a, **_kw: {"episodes": []},  # triggers seasons[].episode_count fallback
    )
    tv_meta = service._metadata_from_candidate(
        {"provider": "tmdb", "provider_id": "88", "title": "多季番", "payload": {"media_type": "tv"}},
        tv_item,
    )
    assert tv_meta["metadata"]["eps"] == 13  # Season 2 count, NOT all-seasons 36!

    movie_meta = service._metadata_from_candidate(
        {"provider": "tmdb", "provider_id": "89", "title": "未上映剧场版", "payload": {"media_type": "movie"}},
        tv_item,
    )
    assert movie_meta["installment_kind"] == "movie"
    assert movie_meta["metadata"]["official_completed"] is False

    # TmdbClient.detail survives external_ids failure and search does not fragment cache by year.
    cache_keys: list[str] = []
    request_calls: list[tuple[str, dict[str, Any] | None]] = []

    class FakeCache:
        def get(self, _ns: str, key: str, _ttl: int) -> Any:
            cache_keys.append(key)
            return None

        def get_any(self, _ns: str, _key: str) -> Any:
            return None

        def set(self, _ns: str, _key: str, _val: Any) -> None:
            pass

    caps = SimpleNamespace(
        configuration=SimpleNamespace(private_payload=lambda: {"metadata": {"tmdb_enabled": True, "tmdb_bearer_token": "tok"}}),
        cache=FakeCache(),
        network=SimpleNamespace(timeout_seconds=10),
    )
    client = TmdbClient(caps)  # type: ignore[arg-type]

    def fake_request(path: str, params: dict[str, Any] | None = None) -> Any:
        request_calls.append((path, params))
        if path.endswith("/external_ids"):
            raise TmdbError("TMDB HTTP 404")
        if path == "search/multi":
            return {"results": [{"id": 1, "media_type": "tv", "name": "Hit"}]}
        return {"id": 99, "name": "Show"}

    client._request = fake_request  # type: ignore[method-assign]
    detail = client.detail("tv", 99)
    assert detail["id"] == 99 and detail["external_ids"] == {}
    client.search("Hit", year=2023)
    client.search("Hit", year=2024)
    assert cache_keys[-2:] == ["zh-CN:Hit", "zh-CN:Hit"]
    assert all("year" not in (params or {}) for path, params in request_calls if path == "search/multi")


def test_transient_upstream_error_preserves_matched_item(tmp_path: Path) -> None:
    service, repo, root = _service(tmp_path)
    item = repo.upsert_item(root["id"], "MatchedShow", {"folder_name": "MatchedShow", "title": "MatchedShow"})
    repo.apply_item_metadata(
        item["id"],
        {"title": "已匹配作品", "bangumi_subject_id": 400, "metadata": {"summary": "keep me"}},
        state="matched",
        confidence=0.95,
    )

    def boom(_item: dict[str, Any], force: bool = False) -> list[dict[str, Any]]:
        raise TimeoutError("bangumi timeout")

    service._bangumi_candidates = boom  # type: ignore[method-assign]
    result = service.scrape_item(item["id"], force=True)
    assert result["scrape_state"] == "matched"
    assert result["bangumi_subject_id"] == 400
    assert result["title"] == "已匹配作品"
    assert result["metadata"].get("scrape_errors")


def test_followup_dedupe_key_and_rescrape_only_stop_context_and_availability(tmp_path: Path) -> None:
    from job_domain_test_support import build_job_service

    service, repo, root1 = _service(tmp_path)
    root2_dir = tmp_path / "library2"
    root2_dir.mkdir()
    root2 = repo.create_root({"name": "副库", "host_path": str(root2_dir)})
    service.runtime = inject_media_test_ports(SimpleNamespace(jobs=build_job_service()))

    # Followup key covers both roots 1 and 2; subsequent enqueue for root 2 must reuse active scan.
    r1_id, r2_id = int(root1["id"]), int(root2["id"])
    first = service.enqueue_scan([r1_id, r2_id], full=False, owner=None, system_task=True)
    claim = service.jobs.execution.claim(first["id"], "media_scan")
    assert claim.ok
    followup = service.enqueue_scan([r1_id, r2_id], full=False, owner=None, system_task=True, queue_after_active=True)
    assert followup["id"] != first["id"]
    # Simulate first finishing so only followup remains queued, then ask for root2.
    # Enqueue root2 while followup for [r1_id, r2_id] is queued -> must NOT create a 3rd job for r2_id.
    service.jobs.execution.complete(first["id"], token=claim.token, message="done", result={})
    deduped = service.enqueue_scan([r2_id], full=False, owner=None, system_task=True)
    assert deduped["id"] == followup["id"]

    # Bulk rescrape skips unavailable items and binds _SCAN_STOP context.
    avail = repo.upsert_item(r1_id, "AvailShow", {"folder_name": "AvailShow", "title": "AvailShow"})
    missing = repo.upsert_item(r1_id, "GoneShow", {"folder_name": "GoneShow", "title": "GoneShow"})
    repo.mark_missing_after_scan(r1_id, [avail["id"]], [])
    repo.mark_missing_after_scan(r1_id, [avail["id"]], [])
    assert repo.get_item(missing["id"])["available"] is False

    seen: list[tuple[int, bool]] = []

    def fake_scrape(item_id: int, *, force: bool = False) -> dict[str, Any]:
        seen.append((int(item_id), _SCAN_STOP.get() is not None))
        return {}

    service.scrape_item = fake_scrape  # type: ignore[method-assign]
    service.sync_review_jobs = lambda: None  # type: ignore[method-assign]
    rescrape_job = service.enqueue_scan([r1_id], full=False, owner=None, system_task=True, rescrape_only=True, queue_after_active=True)
    service.run_scan_job(rescrape_job["id"])
    assert seen == [(int(avail["id"]), True)]
    assert _SCAN_STOP.get() is None


def test_sidecar_preserves_other_poster_format_and_rejects_invalid_webp(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    anime_dir = media_root / "Show"
    anime_dir.mkdir(parents=True)
    (anime_dir / "poster.jpg").write_bytes(b"\xff\xd8\xffold")

    static_dir = tmp_path / "static"
    covers = static_dir / "media-covers"
    covers.mkdir(parents=True)
    (covers / "new.png").write_bytes(b"\x89PNGnew")

    root = {"host_path": str(media_root), "scrape_sidecar": True}
    item = {"id": 1, "title": "Show", "relative_path": "Show", "scrape_state": "matched"}
    report = write_sidecar(item, root, {"manual": {"cover": "/static/media-covers/new.png"}}, static_dir=static_dir)
    assert report["poster"] is True
    assert (anime_dir / "poster.png").is_file()
    assert (anime_dir / "poster.jpg").read_bytes() == b"\xff\xd8\xffold"

    # Missing manual cover file with empty images must NOT pass local /static/... path to fetch_poster.
    fetched_urls: list[str] = []
    report2 = write_sidecar(
        item,
        root,
        {"manual": {"cover": "/static/media-covers/deleted.png"}, "images": {}},
        static_dir=static_dir,
        fetch_poster=lambda url: (fetched_urls.append(url), (b"\xff\xd8\xffx", "image/jpeg"))[1],
    )
    assert fetched_urls == []
    assert report2["poster"] is False

    # Strict WebP magic check rejects non-WEBP RIFF headers (e.g. WAV).
    wav_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt "
    assert detect_image_ext(wav_bytes) == ""
    assert detect_image_ext(b"RIFF\x24\x00\x00\x00WEBPvp8 ") == ".webp"
    with pytest.raises(ValueError, match="WebP"):
        save_manual_cover(static_dir, "media-1", "bad.webp", wav_bytes)


def test_review_display_title_handles_multi_level_relative_paths() -> None:
    title = scrape_review_display_title({
        "title": "Season 1",
        "folder_name": "Season 1",
        "relative_path": "AnimeCollection/出包王女Darkness/Season 1",
        "season": 1,
        "installment_kind": "tv",
    })
    assert title == "出包王女Darkness 第1季"


def test_manual_cover_preserves_previous_metadata_reference(tmp_path: Path) -> None:
    old_content = b"\xff\xd8\xffold"
    new_content = b"\x89PNGnew"
    old_url = save_manual_cover(tmp_path, "media-1", "cover.jpg", old_content)
    new_url = save_manual_cover(tmp_path, "media-1", "cover.png", new_content)
    assert old_url != new_url
    assert (tmp_path / "media-covers" / Path(old_url).name).read_bytes() == old_content
    assert (tmp_path / "media-covers" / Path(new_url).name).read_bytes() == new_content


def test_sidecar_never_writes_through_old_temporary_file_links(tmp_path: Path) -> None:
    library = tmp_path / "media"
    library.mkdir()
    independent = tmp_path / "independent"
    independent.write_bytes(b"original")
    for name in (".tvshow.nfo.sidecar.tmp", ".poster.sidecar.tmp"):
        (library / name).symlink_to(independent)

    result = write_sidecar(
        {"title": "Show"}, {"host_path": str(library), "scrape_sidecar": True},
        {"images": {"large": "https://example.test/cover.jpg"}}, static_dir=tmp_path,
        fetch_poster=lambda url: (b"\xff\xd8\xffnew", "image/jpeg"),
    )

    assert independent.read_bytes() == b"original"
    assert result["nfo"] and result["poster"]
    assert not (library / "tvshow.nfo").is_symlink()
    assert not (library / "poster.jpg").is_symlink()


def test_sidecar_revalidates_directory_after_remote_artwork_fetch(tmp_path: Path) -> None:
    library = tmp_path / "media"
    item_dir = library / "Show"
    item_dir.mkdir(parents=True)
    independent = tmp_path / "other"
    independent.mkdir()

    def fetch(url: str) -> tuple[bytes, str]:
        item_dir.rename(library / "Moved")
        item_dir.symlink_to(independent, target_is_directory=True)
        return b"\xff\xd8\xffnew", "image/jpeg"

    result = write_sidecar(
        {"title": "Show", "relative_path": "Show"}, {"host_path": str(library), "scrape_sidecar": True},
        {"images": {"large": "https://example.test/cover.jpg"}}, static_dir=tmp_path, fetch_poster=fetch,
    )
    assert result["nfo"] and not result["poster"]
    assert result["errors"]
    assert list(independent.iterdir()) == []


def test_failed_manual_cover_publication_keeps_old_cover_and_discards_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = b"\xff\xd8\xffold"
    old_url = save_manual_cover(tmp_path, "media-1", "cover.jpg", original)
    cover_dir = tmp_path / "media-covers"

    def fail_replace(source: Path, target: Path) -> Path:
        raise OSError("publish unavailable")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="publish unavailable"):
        save_manual_cover(tmp_path, "media-1", "cover.jpg", b"\xff\xd8\xffreplacement")
    assert [path.name for path in cover_dir.iterdir()] == [Path(old_url).name]
    assert (cover_dir / Path(old_url).name).read_bytes() == original


def test_scrape_does_not_replace_a_manual_poster_at_the_standard_name(tmp_path: Path) -> None:
    existing = tmp_path / "poster.jpg"
    existing.write_bytes(b"\xff\xd8\xffmanual")
    result = write_sidecar(
        {"title": "Show"}, {"host_path": str(tmp_path), "scrape_sidecar": True},
        {"images": {"large": "https://example.test/cover.jpg"}}, static_dir=tmp_path,
        fetch_poster=lambda url: (b"\xff\xd8\xffonline", "image/jpeg"),
    )
    assert result["nfo"] and not result["poster"]
    assert existing.read_bytes() == b"\xff\xd8\xffmanual"


def test_scrape_refreshes_its_own_poster_but_preserves_subsequent_manual_edits(tmp_path: Path) -> None:
    def scrape(content: bytes) -> dict:
        return write_sidecar(
            {"title": "Show"}, {"host_path": str(tmp_path), "scrape_sidecar": True},
            {"images": {"large": "https://example.test/cover.jpg"}}, static_dir=tmp_path,
            fetch_poster=lambda url: (content, "image/jpeg"),
        )

    assert scrape(b"\xff\xd8\xffv1")["poster"]
    assert scrape(b"\xff\xd8\xffv2")["poster"]
    poster = tmp_path / "poster.jpg"
    assert poster.read_bytes() == b"\xff\xd8\xffv2"
    poster.write_bytes(b"\xff\xd8\xffmanual")
    assert not scrape(b"\xff\xd8\xffv3")["poster"]
    assert poster.read_bytes() == b"\xff\xd8\xffmanual"


def test_scrape_rejects_html_served_with_an_image_content_type(tmp_path: Path) -> None:
    result = write_sidecar(
        {"title": "Show"}, {"host_path": str(tmp_path), "scrape_sidecar": True},
        {"images": {"large": "https://example.test/cover.jpg"}}, static_dir=tmp_path,
        fetch_poster=lambda url: (b"<html>Unavailable</html>", "image/jpeg"),
    )
    assert result["nfo"] and not result["poster"]
    assert not (tmp_path / "poster.jpg").exists()


def test_scrape_preserves_an_external_poster_created_during_first_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ab_monitor.persistence import files

    original = files.rename_exclusive

    def concurrent_write(source: Path, target: Path, *, allow_link: bool = False) -> None:
        if target.name == "poster.jpg":
            target.write_bytes(b"\xff\xd8\xffmanual")
        original(source, target, allow_link=allow_link)

    monkeypatch.setattr(files, "rename_exclusive", concurrent_write)
    result = write_sidecar(
        {"title": "Show"}, {"host_path": str(tmp_path), "scrape_sidecar": True},
        {"images": {"large": "https://example.test/cover.jpg"}}, static_dir=tmp_path,
        fetch_poster=lambda url: (b"\xff\xd8\xffonline", "image/jpeg"),
    )
    assert result["nfo"] and not result["poster"]
    assert (tmp_path / "poster.jpg").read_bytes() == b"\xff\xd8\xffmanual"


def test_scrape_preserves_manual_nfo_and_still_publishes_the_poster(tmp_path: Path) -> None:
    original = b"<tvshow><title>Manual title</title><uniqueid type='tmdb'>456</uniqueid></tvshow>"
    nfo = tmp_path / "tvshow.nfo"
    nfo.write_bytes(original)
    result = write_sidecar(
        {"id": 1, "title": "Scraped title"}, {"host_path": str(tmp_path), "scrape_sidecar": True},
        {"images": {"large": "https://example.test/cover.jpg"}}, static_dir=tmp_path,
        fetch_poster=lambda url: (b"\xff\xd8\xffnew", "image/jpeg"),
    )

    assert not result["nfo"] and result["poster"]
    assert nfo.read_bytes() == original


def test_scrape_updates_its_own_nfo_and_preserves_edits_or_other_items(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path), "scrape_sidecar": True}
    nfo = tmp_path / "tvshow.nfo"
    assert write_sidecar({"id": 1, "title": "Original"}, root, {}, static_dir=tmp_path)["nfo"]
    assert write_sidecar({"id": 1, "title": "Updated"}, root, {}, static_dir=tmp_path)["nfo"]
    assert "<title>Updated</title>" in nfo.read_text()
    kept = nfo.read_bytes()
    assert not write_sidecar({"id": 2, "title": "Other"}, root, {}, static_dir=tmp_path)["nfo"]
    assert nfo.read_bytes() == kept
    edited = b"<tvshow><title>Local edit</title></tvshow>"
    nfo.write_bytes(edited)
    assert not write_sidecar({"id": 1, "title": "New"}, root, {}, static_dir=tmp_path)["nfo"]
    assert nfo.read_bytes() == edited


def test_nfo_hints_use_only_direct_work_ids_and_ignore_title_rating_or_episode_ids(tmp_path: Path) -> None:
    (tmp_path / "tvshow.nfo").write_text(
        '<tvshow><title>Bangumi 123456</title><ratings><rating name="tmdb" max="10"/></ratings>'
        '<uniqueid type="bangumi">333333</uniqueid></tvshow>'
    )
    (tmp_path / "z-episode.nfo").write_text("<episodedetails><bangumiid>444444</bangumiid></episodedetails>")
    assert MediaLibraryService._nfo_hints(tmp_path) == {"bangumi_subject_id": 333333}


def test_nfo_hints_skip_symlink_and_oversized_but_continue_to_valid_work(tmp_path: Path) -> None:
    series = tmp_path / "series"
    series.mkdir()
    external = tmp_path / "foreign.nfo"
    external.write_text("<tvshow><bangumiid>123456</bangumiid></tvshow>")
    (series / "tvshow.nfo").symlink_to(external)
    (series / "movie.nfo").write_bytes(b"<movie><tmdbid>222</tmdbid>" + b"x" * 1_048_576 + b"</movie>")
    (series / "series.nfo").write_text("<movie><uniqueid type='tmdb'>555</uniqueid></movie>")
    assert MediaLibraryService._nfo_hints(series) == {"tmdb_id": 555, "tmdb_media_type": "movie"}


def test_nfo_prefers_canonical_work_file_and_rejects_conflicting_canonical_files(tmp_path: Path) -> None:
    (tmp_path / "scene.nfo").write_text("<tvshow><bangumiid>555555</bangumiid></tvshow>")
    (tmp_path / "tvshow.nfo").write_text("<tvshow><bangumiid>333333</bangumiid></tvshow>")
    assert MediaLibraryService._nfo_hints(tmp_path) == {"bangumi_subject_id": 333333}
    (tmp_path / "movie.nfo").write_text("<movie><tmdbid>222</tmdbid></movie>")
    assert MediaLibraryService._nfo_hints(tmp_path) == {}


@pytest.mark.parametrize(("nfo", "expected"), [
    ("https://www.themoviedb.org/movie/555-show", {"tmdb_id": 555, "tmdb_media_type": "movie"}),
    ("https://example.test/tmdb/555", {}),
    ("<!DOCTYPE tvshow [<!ENTITY provider '333333'>]><tvshow><bangumiid>&provider;</bangumiid></tvshow>", {}),
    ("<tvshow><bangumiid>333333</bangumiid><uniqueid type='bangumi'>555555</uniqueid></tvshow>", {}),
])
def test_nfo_accepts_explicit_sources_and_rejects_ambiguous_or_unrecognized_content(tmp_path, nfo, expected):
    (tmp_path / "tvshow.nfo").write_text(nfo)
    assert MediaLibraryService._nfo_hints(tmp_path) == expected


def test_nfo_export_is_not_fed_back_into_scan_hints(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path), "scrape_sidecar": True}
    item = {"id": 1, "title": "Show", "bangumi_subject_id": 333333}
    assert write_sidecar(item, root, {}, static_dir=tmp_path)["nfo"]
    assert MediaLibraryService._nfo_hints(tmp_path) == {}

    (tmp_path / "editor.nfo").write_text("<tvshow><bangumiid>555555</bangumiid></tvshow>")
    assert MediaLibraryService._nfo_hints(tmp_path) == {"bangumi_subject_id": 555555}


def test_nfo_export_with_manual_edits_can_supply_scan_hints(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path), "scrape_sidecar": True}
    item = {"id": 1, "title": "Show", "bangumi_subject_id": 333333}
    assert write_sidecar(item, root, {}, static_dir=tmp_path)["nfo"]
    nfo = tmp_path / "tvshow.nfo"
    nfo.write_text(nfo.read_text().replace("333333", "444444"))
    assert MediaLibraryService._nfo_hints(tmp_path) == {"bangumi_subject_id": 444444}


def test_bulk_job_reports_real_outcomes_preserves_concurrent_edits_and_continues(tmp_path):
    from ab_monitor.repositories.media import RESCRAPE_SCOPE
    from job_domain_test_support import build_job_service

    service, repo, root = _service(tmp_path)
    jobs = build_job_service()
    service.runtime = inject_media_test_ports(SimpleNamespace(jobs=jobs))
    items = [repo.upsert_item(root["id"], title, {"title": title, "folder_name": title})
             for title in ("A", "B", "C", "D", "E")]
    seen = []

    def scrape(item_id, force=False):
        assert force
        seen.append(item_id)
        if item_id == items[0]["id"]:
            raise TimeoutError()
        if item_id == items[1]["id"]:
            return {"scrape_state": "matched", "metadata": {"scrape_errors": ["upstream unavailable"]}}
        if item_id == items[2]["id"]:
            from contextvars import Context
            Context().run(repo.apply_item_metadata, item_id, {"title": "Manual"}, state="matched", confidence=1)
        return repo.apply_item_metadata(item_id, {"title": "New"}, state="matched", confidence=1)

    service.scrape_item = scrape
    job = service.enqueue_scan([root["id"]], full=False, owner=None, system_task=True, rescrape_only=True)
    service.run_scan_job(job["id"])
    assert len(seen) == 5
    assert repo.get_item(items[2]["id"])["title"] == "Manual"
    assert RESCRAPE_SCOPE.get() is None
    final = jobs.get(job["id"])
    assert final["status"] == "failed"
    assert final["result"]["failed"] == 2 and final["result"]["skipped"] == 1
    assert final["result"]["rescraped"] == 2


def test_bulk_cancel_preserves_context_and_stops_iteration(tmp_path):
    from ab_monitor.repositories.media import RESCRAPE_SCOPE
    from ab_monitor.services.media_bulk_rescrape import rescrape_items
    _, repo, root = _service(tmp_path)
    for name in ("A", "B"):
        repo.upsert_item(root["id"], name, {"title": name, "folder_name": name})
    seen = []

    def cancel(item_id, force):
        seen.append(item_id)
        raise InterruptedError()

    with pytest.raises(InterruptedError):
        rescrape_items(repo, [root["id"]], cancel, lambda: None, lambda *_: None)
    assert len(seen) == 1 and RESCRAPE_SCOPE.get() is None


def test_forced_refresh_reaches_episode_detail_and_protects_unavailable_pin(tmp_path):
    service, repo, root = _service(tmp_path)
    item = repo.upsert_item(root["id"], "Show", {"title": "Show", "folder_name": "Show"})
    repo.apply_item_metadata(item["id"], {"bangumi_subject_id": 42, "metadata": {"binding_confirmed": 42}},
                             state="matched", confidence=1)
    calls = []
    service.runtime.monitor.bgm.episodes = lambda sid, **kw: calls.append((sid, kw)) or [{"sort": 0}]
    updated = service.scrape_item(item["id"], force=True)
    assert calls == [(42, {"force_refresh": True})]
    assert updated["metadata"]["episodes"][0]["episode"] == 0
    service.runtime.monitor.bgm.episodes = lambda *_args, **_kw: []
    preserved = service.scrape_item(item["id"], force=True)
    assert preserved["metadata"]["episodes"] == updated["metadata"]["episodes"]
    assert preserved["metadata"]["scrape_errors"]
    service.runtime.monitor.bgm.subject = lambda *_args, **_kw: None
    with pytest.raises(ValueError):
        service.scrape_item(item["id"], force=True)
    assert repo.get_item(item["id"])["bangumi_subject_id"] == 42


def test_bulk_real_job_with_pinned_and_unmatched_items(tmp_path):
    from job_domain_test_support import build_job_service, inject_job_role_ports
    service, repo, root = _service(tmp_path)
    jobs = build_job_service()
    service.runtime.jobs = jobs
    service.runtime = inject_job_role_ports(service.runtime)
    pinned = repo.upsert_item(root["id"], "Pinned", {"title": "Pinned", "folder_name": "Pinned"})
    repo.apply_item_metadata(pinned["id"], {"bangumi_subject_id": 7, "metadata": {
        "manual": {"title": "Manual"}, "binding_confirmed": 7}}, state="matched", confidence=1)
    repo.upsert_item(root["id"], "Unknown", {"title": "Unknown", "folder_name": "Unknown"})
    service.runtime.monitor.bgm.episodes = lambda *_a, **_kw: [{"sort": 1, "name": "New title"}]
    job = service.enqueue_scan([root["id"]], full=False, owner=None, system_task=True, rescrape_only=True)
    service.run_scan_job(job["id"])
    final = jobs.get(job["id"])
    assert final["result"]["matched"] == 1 and final["result"]["unmatched"] == 1
    assert final["result"]["failed"] == 0
    assert repo.get_item(pinned["id"])["title"] == "Manual"
    assert repo.get_item(pinned["id"])["metadata"]["episodes"][0]["title"] == "New title"
