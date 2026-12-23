"""Generic regression tests for movie categorization, scraper guards, and stale-binding recovery."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.catalog.media_projection import MediaCatalogProjection
from ab_monitor.repositories.media import MediaRepository
from ab_monitor.repositories.state import StateRepository
from ab_monitor.rules.folder_identity import (
    _refine_item_identity,
    parse_folder_identity,
    parse_media_episode,
)
from ab_monitor.rules.scrape_evidence import (
    incompatible_candidate,
    movie_search_queries,
    source_identity,
    unrelated_subtitle_suffix,
)
from ab_monitor.services.media_library import MediaLibraryService, media_item_needs_scrape
from capability_test_support import inject_media_test_ports, new_media_test_service


class MemoryCache:
    def get(self, *_args: Any) -> None:
        return None

    def get_any(self, *_args: Any) -> None:
        return None

    def set(self, *_args: Any) -> None:
        return None


class RecordingBgm:
    def __init__(self, rows: list[dict[str, Any]], subjects: dict[int, dict[str, Any]] | None = None) -> None:
        self._rows = rows
        self._subjects = subjects or {int(r["id"]): r for r in rows}
        self.queries: list[str] = []

    def search_subject(self, query: str, force_refresh: bool = False, **_kw: Any) -> dict[str, Any]:
        del force_refresh
        self.queries.append(query)
        return {"data": self._rows}

    def subject(self, subject_id: int, **_kw: Any) -> dict[str, Any]:
        return dict(self._subjects[int(subject_id)])

    def episodes(self, _subject_id: int, **_kw: Any) -> list[dict[str, Any]]:
        return []


def _service_with_bgm(bgm: Any) -> MediaLibraryService:
    service = MediaLibraryService.__new__(MediaLibraryService)
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=SimpleNamespace(bgm=bgm, cache=MemoryCache())))
    return service


def _repo_service(tmp_path: Path, bgm: Any, tmdb: Any | None = None) -> tuple[MediaLibraryService, MediaRepository, dict[str, Any]]:
    root_dir = tmp_path / "library"
    root_dir.mkdir(parents=True, exist_ok=True)
    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    repo = MediaRepository(state)
    root = repo.create_root({"name": "主库", "host_path": str(root_dir), "downloader_path": "/downloads"})
    service = new_media_test_service()
    service.repository = repo
    static_dir = tmp_path / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    service.runtime = inject_media_test_ports(SimpleNamespace(
        monitor=SimpleNamespace(
            static_dir=static_dir,
            bgm=bgm,
            cache=MemoryCache(),
            app_settings=SimpleNamespace(private_payload=lambda: {"ai": {"scrape_frame_identify": False}}),
            ai_client=lambda: SimpleNamespace(available=lambda: False),
            video_metadata=lambda _p: {"duration": 6600.0},
            settings=SimpleNamespace(ffmpeg_path="ffmpeg"),
        ),
        images_provider=SimpleNamespace(
            feature_image=lambda _url, _purpose: SimpleNamespace(content=b"\xff\xd8\xff", content_type="image/jpeg")
        ),
    ))
    service.tmdb = tmdb if tmdb is not None else SimpleNamespace(enabled=lambda: False)
    return service, repo, root


# ---------------------------------------------------------------- folder identity


@pytest.mark.parametrize(
    ("folder", "expected_title_substr"),
    [
        ("星际侦探 M29", "M29"),
        ("星际侦探剧场版m29", "m29"),
        ("银河车站 剧场版 29", "29"),
        ("Detective Story M12", "M12"),
        ("[Studio-Raws][星际侦探][M29][暗夜迷宫][1080p]", "暗夜迷宫"),
        ("[Studio-Raws][银河车站][剧场版][12][终章][1080p]", "终章"),
    ],
)
def test_movie_shorthand_and_ordinals_keep_movie_kind_and_season_one(
    folder: str, expected_title_substr: str,
) -> None:
    identity = parse_folder_identity(folder)
    assert identity["installment_kind"] == "movie", identity
    assert identity["season"] == 1, identity
    assert expected_title_substr in identity["title"], identity


@pytest.mark.parametrize(
    ("folder", "expected_season"),
    [
        ("M3 〜ソノ黒キ鋼〜", 1),
        ("Room12", 1),
        ("Team20", 1),
        ("To LOVE-Ru 2", 2),
        ("[VCB-Studio] Nisekoi II [Ma10p_1080p]", 2),
    ],
)
def test_non_movie_m_tokens_and_tv_sequels_stay_tv(folder: str, expected_season: int) -> None:
    identity = parse_folder_identity(folder)
    assert identity["installment_kind"] == "tv", identity
    assert identity["season"] == expected_season, identity


def test_movie_ordinal_in_filename_is_not_parsed_as_episode() -> None:
    assert parse_media_episode("银河车站 剧场版 29 [1080p].mkv")[0] is None
    assert parse_media_episode("[字幕组][银河车站][剧场版][29][1080p].mkv")[0] is None
    assert parse_media_episode("Galaxy Station Movie 12 [BDRip].mkv")[0] is None
    assert parse_media_episode("星际侦探 M29 暗夜迷宫 [1080p].mkv")[0] is None
    # Regular TV episode numbers remain unaffected.
    assert parse_media_episode("银河车站 29 [1080p].mkv") == (29.0, 1, "tv")
    assert parse_media_episode("[字幕组] 银河车站 - 12 [1080p].mkv") == (12.0, 1, "tv")
    assert parse_media_episode("银河车站 EP01.mkv") == (1.0, 1, "tv")


def test_refine_item_identity_recognizes_single_feature_with_bonus_extras() -> None:
    base = {"title": "星际侦探 暗夜迷宫", "season": 1, "installment_kind": "tv", "year": None}
    movie = _refine_item_identity(base, [
        "星际侦探 暗夜迷宫 [BDRip 1080p].mkv",
        "星际侦探 暗夜迷宫 [PV].mkv",
        "星际侦探 暗夜迷宫 [NCOP].mkv",
    ])
    assert movie["installment_kind"] == "movie"
    ncop_only = _refine_item_identity(base, ["星际侦探 [NCOP].mkv"])
    assert ncop_only["installment_kind"] == "tv"


# --------------------------------------------------------- query & suffix guards


def test_movie_search_queries_expand_shorthand_and_avoid_duplicate_marker() -> None:
    q1 = movie_search_queries("星际侦探剧场版m29")
    assert "星际侦探 剧场版 29" in q1
    assert "星际侦探 剧场版" in q1
    assert all("剧场版剧场版" not in q for q in q1)

    q2 = movie_search_queries("星际侦探 M29 暗夜迷宫")
    assert "星际侦探 暗夜迷宫" in q2


def test_unrelated_subtitle_suffix_catches_long_subtitles_and_m_markers_but_allows_bilingual() -> None:
    assert unrelated_subtitle_suffix("星际侦探高速公路的堕天使", ("星际侦探",))
    assert unrelated_subtitle_suffix("星际侦探剧场版m29", ("星际侦探",))
    assert unrelated_subtitle_suffix("星际侦探m29", ("星际侦探",))
    assert unrelated_subtitle_suffix("刀剑神域外传gungaleonline", ("刀剑神域",))
    assert not unrelated_subtitle_suffix("星际侦探第2季", ("星际侦探",))
    assert not unrelated_subtitle_suffix(
        "为美好的世界献上祝福この素晴らしい世界に祝福を",
        ("为美好的世界献上祝福", "この素晴らしい世界に祝福を"),
    )


# --------------------------------------------------------------- Bangumi scoring


def test_numbered_movie_with_subtitle_auto_matches_film_and_blocks_base_tv() -> None:
    bgm = RecordingBgm([
        {"id": 899, "name_cn": "星际侦探", "name": "Star Detective", "date": "1996-01-08", "platform": "TV", "eps": 1100},
        {"id": 90028, "name_cn": "星际侦探：昨日的残影", "name": "Movie 28", "date": "2025-04-18", "platform": "剧场版", "eps": 1},
        {"id": 90029, "name_cn": "星际侦探：高速公路的堕天使", "name": "Movie 29", "date": "2026-04-17", "platform": "剧场版", "eps": 1},
    ])
    service = _service_with_bgm(bgm)
    rows = service._bangumi_candidates({
        "title": "星际侦探 M29 高速公路的堕天使",
        "folder_name": "星际侦探 M29 高速公路的堕天使",
        "season": 1,
        "installment_kind": "movie",
        "metadata": {"scan_file_count": 1, "scan_episode_count": 0},
    })
    assert rows[0]["provider_id"] == "90029"
    assert rows[0]["score"] >= 0.88
    tv_row = next((r for r in rows if r["provider_id"] == "899"), None)
    assert tv_row is None or (tv_row["score"] <= 0.86 and tv_row.get("structural_conflict"))


def test_ordinal_only_movie_folder_never_auto_matches_tv_or_unconfirmed_film() -> None:
    bgm = RecordingBgm([
        {"id": 899, "name_cn": "星际侦探", "name": "Star Detective", "date": "1996-01-08", "platform": "TV", "eps": 0},
        {"id": 90028, "name_cn": "星际侦探：昨日的残影", "name": "Star Detective 28", "date": "2025-04-18", "platform": "剧场版", "eps": 1},
        {"id": 90029, "name_cn": "星际侦探：高速公路的堕天使", "name": "Star Detective 29", "date": "2026-04-17", "platform": "剧场版", "eps": 1},
    ])
    service = _service_with_bgm(bgm)
    # Without year or subtitle: must go to review, never auto-match 1996 TV or guess a movie.
    rows = service._bangumi_candidates({
        "title": "星际侦探剧场版m29",
        "folder_name": "星际侦探剧场版m29",
        "season": 1,
        "installment_kind": "movie",
        "metadata": {"scan_file_count": 1, "scan_episode_count": 0},
    })
    assert all(r["score"] < 0.88 for r in rows), rows
    # With matching year (2026): auto-matches the 2026 film, still blocks 1996 TV.
    dated = service._bangumi_candidates({
        "title": "星际侦探剧场版m29",
        "folder_name": "星际侦探剧场版m29 (2026)",
        "year": 2026,
        "season": 1,
        "installment_kind": "movie",
        "metadata": {"scan_file_count": 1, "scan_episode_count": 0},
    })
    assert dated[0]["provider_id"] == "90029"
    assert dated[0]["score"] >= 0.88


def test_long_subtitle_movie_scanned_as_tv_does_not_promote_base_tv_chronologically() -> None:
    bgm = RecordingBgm([
        {"id": 899, "name_cn": "星际侦探", "name": "Star Detective", "date": "1996-01-08", "platform": "TV", "eps": 1100},
    ])
    service = _service_with_bgm(bgm)
    rows = service._bangumi_candidates({
        "title": "星际侦探 高速公路的堕天使",
        "folder_name": "星际侦探 高速公路的堕天使",
        "season": 1,
        "installment_kind": "tv",
        "metadata": {"scan_file_count": 1, "scan_episode_count": 0},
    })
    assert all(r["score"] < 0.88 for r in rows), rows


def test_incompatible_candidate_blocks_structural_mismatches() -> None:
    assert incompatible_candidate(
        {"title": "星际侦探 M29", "installment_kind": "movie"},
        {"provider": "bangumi", "title": "星际侦探 剧场版 28", "candidate_kind": "movie", "payload": {"platform": "剧场版", "eps": 1}},
    )
    assert incompatible_candidate(
        {"title": "星际侦探", "installment_kind": "tv", "metadata": {"scan_episode_count": 12}},
        {"provider": "bangumi", "title": "星际侦探 剧场版", "candidate_kind": "movie", "payload": {"platform": "剧场版", "eps": 1}},
    )
    assert incompatible_candidate(
        {"title": "星际侦探", "installment_kind": "tv", "metadata": {"scan_file_count": 1, "scan_episode_count": 0}},
        {"provider": "bangumi", "title": "星际侦探", "candidate_kind": "tv", "payload": {"platform": "TV", "eps": 1100}},
    )


# ------------------------------------------------------------------ TMDB scoring


def test_tmdb_candidates_penalize_tv_for_movie_folder(tmp_path: Path) -> None:
    tmdb = SimpleNamespace(
        enabled=lambda: True,
        search=lambda query, **_kw: [
            {"id": 100, "name": "星际侦探", "first_air_date": "1996-01-08", "media_type": "tv"},
            {"id": 200, "title": "星际侦探：高速公路的堕天使", "release_date": "2026-04-17", "media_type": "movie"},
        ],
    )
    service, _repo, root = _repo_service(tmp_path, RecordingBgm([]), tmdb=tmdb)
    rows = service._tmdb_candidates({
        "root_id": root["id"],
        "title": "星际侦探 M29 高速公路的堕天使",
        "folder_name": "星际侦探 M29 高速公路的堕天使",
        "installment_kind": "movie",
        "metadata": {"scan_file_count": 1, "scan_episode_count": 0},
    })
    assert rows[0]["provider_id"] == "200"
    assert rows[0]["score"] >= 0.88
    tv_row = next((r for r in rows if r["provider_id"] == "100"), None)
    assert tv_row is None or (tv_row["score"] <= 0.86 and tv_row.get("structural_conflict"))


# ------------------------------------------------ stale TV mis-binding recovery


def test_stale_tv_misbinding_auto_rebinds_to_movie_on_rescrape(tmp_path: Path) -> None:
    bgm = RecordingBgm([
        {"id": 899, "name_cn": "星际侦探", "name": "Star Detective", "date": "1996-01-08", "platform": "TV", "eps": 1100},
        {"id": 90029, "name_cn": "星际侦探：高速公路的堕天使", "name": "Star Detective Movie 29", "date": "2026-04-17", "platform": "剧场版", "eps": 1},
    ])
    service, repo, root = _repo_service(tmp_path, bgm)
    item = repo.upsert_item(root["id"], "星际侦探 M29 高速公路的堕天使", {
        "folder_name": "星际侦探 M29 高速公路的堕天使",
        "title": "星际侦探",
        "year": 1996,
        "season": 1,
        "installment_kind": "tv",
        "metadata": {"scan_file_count": 1, "scan_episode_count": 0},
    })
    repo.apply_item_metadata(item["id"], {
        "title": "星际侦探",
        "year": 1996,
        "installment_kind": "tv",
        "bangumi_subject_id": 899,
        "metadata": {"platform": "TV", "eps": 1100, "official_completed": False},
    }, state="matched", confidence=0.92)
    stale = repo.get_item(item["id"])
    assert stale is not None
    assert media_item_needs_scrape(stale, full=False) is True

    repaired = service.scrape_item(item["id"], force=False)
    assert repaired["scrape_state"] == "matched"
    assert repaired["bangumi_subject_id"] == 90029
    assert repaired["installment_kind"] == "movie"
    assert repaired["year"] == 2026
    assert repaired["title"] == "星际侦探：高速公路的堕天使"


def test_stale_tv_misbinding_demoting_to_review_clears_wrong_tv_fields(tmp_path: Path) -> None:
    bgm = RecordingBgm([
        {"id": 899, "name_cn": "星际侦探", "name": "Star Detective", "date": "1996-01-08", "platform": "TV", "eps": 1100},
        {"id": 90028, "name_cn": "星际侦探：昨日的残影", "name": "Star Detective 28", "date": "2025-04-18", "platform": "剧场版", "eps": 1},
    ])
    service, repo, root = _repo_service(tmp_path, bgm)
    item = repo.upsert_item(root["id"], "星际侦探剧场版m29", {
        "folder_name": "星际侦探剧场版m29",
        "title": "星际侦探",
        "year": 1996,
        "season": 1,
        "installment_kind": "tv",
        "metadata": {"scan_file_count": 1, "scan_episode_count": 0},
    })
    repo.apply_item_metadata(item["id"], {
        "title": "星际侦探",
        "year": 1996,
        "installment_kind": "tv",
        "bangumi_subject_id": 899,
        "metadata": {"platform": "TV", "eps": 1100, "episodes": [{"episode": 1.0, "title": "ep1"}]},
    }, state="matched", confidence=0.90)

    demoted = service.scrape_item(item["id"], force=True)
    assert demoted["scrape_state"] == "review"
    assert demoted["bangumi_subject_id"] is None
    assert demoted["installment_kind"] == "movie"
    assert demoted["year"] is None
    assert "m29" in demoted["title"].lower()
    assert "eps" not in (demoted["metadata"] or {})
    assert "platform" not in (demoted["metadata"] or {})


def test_source_identity_respects_confirmed_and_manual_bindings() -> None:
    confirmed = {
        "relative_path": "星际侦探 M29",
        "folder_name": "星际侦探 M29",
        "title": "星际侦探",
        "installment_kind": "tv",
        "bangumi_subject_id": 899,
        "metadata": {"platform": "TV", "binding_confirmed": 899},
    }
    assert source_identity(confirmed) is confirmed


# ----------------------------------------------------------- catalog projection


def test_projection_promotes_unmatched_and_stale_ordinal_movie_to_playable_ep1(tmp_path: Path) -> None:
    projection = MediaCatalogProjection(SimpleNamespace(), lambda _row: {}, lambda _pairs: None)

    # Case 1: review/unmatched movie (eps=0) with episodeless main feature + PV extra.
    review_item = {
        "id": 42,
        "root_id": 1,
        "library_key": "media-42",
        "relative_path": "星际侦探剧场版m29",
        "folder_name": "星际侦探剧场版m29",
        "title": "星际侦探剧场版m29",
        "season": 1,
        "installment_kind": "movie",
        "scrape_state": "review",
        "metadata": {},
    }
    files = [
        {
            "id": 1, "filename": "星际侦探 M29 [1080p].mkv", "relative_path": "星际侦探 M29 [1080p].mkv",
            "size": 4_000_000_000, "mtime_ns": 1, "episode": None, "episode_kind": "tv",
            "media_info": {"codec_name": "hevc", "duration": 6600.0},
        },
        {
            "id": 2, "filename": "星际侦探 M29 [PV].mkv", "relative_path": "星际侦探 M29 [PV].mkv",
            "size": 50_000_000, "mtime_ns": 2, "episode": None, "episode_kind": "sp",
            "media_info": {"codec_name": "hevc", "duration": 90.0},
        },
    ]
    view = projection._virtual_item(review_item, files=files, root={"host_path": str(tmp_path), "name": "主库"})
    assert view["status"] == "ok"
    assert view["summary"]["expected_count"] == 1
    assert view["summary"]["landed_count"] == 1
    assert len(view["episode_statuses"]) == 1
    assert view["episode_statuses"][0]["episode"] == 1.0
    assert view["episode_statuses"][0]["playable"] is True

    # Case 2: matched movie (eps=1) whose main file still carries stale stamped_episode=29.0 + PV extra.
    matched_item = {**review_item, "scrape_state": "matched", "bangumi_subject_id": 90029, "metadata": {"eps": 1}}
    stale_files = [
        {**files[0], "episode": 29.0},
        files[1],
    ]
    matched_view = projection._virtual_item(matched_item, files=stale_files, root={"host_path": str(tmp_path), "name": "主库"})
    assert matched_view["summary"]["expected_count"] == 1
    assert matched_view["summary"]["landed_count"] == 1
    assert matched_view["episode_statuses"][0]["episode"] == 1.0
    assert matched_view["episode_statuses"][0]["playable"] is True
