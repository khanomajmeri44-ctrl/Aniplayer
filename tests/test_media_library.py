from __future__ import annotations

import os
import threading
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from ab_monitor.repositories.media import MediaRepository
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.media_library import (
    MEDIA_ID_OFFSET,
    MediaLibraryService,
    clean_media_folder_title,
    directory_installment_identity,
    legacy_series_digest,
    media_item_needs_scrape,
    parse_folder_identity,
    parse_media_episode,
)
from capability_test_support import inject_media_test_ports, new_media_test_service
from job_domain_test_support import build_job_service, read_job_rows
from sqlalchemy import create_engine, inspect, text


def repository_for(tmp_path: Path) -> MediaRepository:
    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    return MediaRepository(state)


def test_preview_database_additive_migration_is_idempotent(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE media_items (id INTEGER PRIMARY KEY)"))
    engine.dispose()

    state = StateRepository(database)
    state.initialize()
    state.initialize()

    columns = {row["name"] for row in inspect(state.engine).get_columns("media_items")}
    assert "last_scraped_at" in columns


def root_values(path: Path, *, name: str, primary: bool = False) -> dict[str, Any]:
    return {
        "name": name,
        "host_path": str(path),
        "downloader_path": "/downloads" if primary else "",
        "is_primary": primary,
        "enabled": True,
        "layout_mode": "auto",
        "scan_interval_seconds": 21600,
        "recursive_depth": 5,
        "source_priority": ["bangumi", "tmdb"],
        "metadata_language": "zh-CN",
        "ignore_patterns": [],
        "llm_assist": True,
    }


def test_legacy_root_migration_and_primary_switch_are_idempotent(tmp_path: Path) -> None:
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    repository = repository_for(tmp_path)

    first = repository.migrate_legacy_root(str(first_dir), "/downloads")
    repeated = repository.migrate_legacy_root(str(tmp_path / "ignored"), "/wrong")
    second = repository.create_root(root_values(second_dir, name="只读目录"))

    assert first["id"] == repeated["id"]
    assert repeated["host_path"] == str(first_dir)
    switched = repository.patch_root(int(second["id"]), {"is_primary": True, "downloader_path": "/archive"})
    assert switched["is_primary"] is True
    assert sum(bool(row["is_primary"]) for row in repository.list_roots()) == 1

    removed = repository.delete_root(int(first["id"]))
    assert removed["is_primary"] is False
    with pytest.raises(ValueError, match="必须指定"):
        repository.delete_root(int(second["id"]))


def test_media_parser_handles_seasons_specials_decimals_and_technical_tokens() -> None:
    assert parse_media_episode("Anime S02E08.mkv") == (8.0, 2, "tv")
    assert parse_media_episode("Anime SP 03.mkv") == (3.0, 1, "sp")
    assert parse_media_episode("Anime - 11.5 [1080p HEVC-10bit].mkv") == (11.5, 1, "tv")
    assert parse_media_episode("Anime [1080p HEVC-10bit AAC].mkv")[0] is None
    assert parse_folder_identity("作品名 第3季 (2026)")["season"] == 3
    assert parse_folder_identity("作品名 第四季")["season"] == 4
    assert parse_folder_identity("作品名 剧场版")["installment_kind"] == "movie"
    assert parse_folder_identity("【剧场版】凉宫春日的消失")["title"] == "凉宫春日的消失"
    assert parse_folder_identity("【ONA】小凉宫春日的忧郁 全25话") == {
        "title": "小凉宫春日的忧郁",
        "normalized_title": "小凉宫春日的忧郁",
        "year": None,
        "season": 1,
        "installment_kind": "ova",
    }
    assert clean_media_folder_title("【ONA】小凉宫春日的忧郁 全25话") == "小凉宫春日的忧郁"
    assert parse_folder_identity("欺诈游戏 (2026)")["title"] == "欺诈游戏"
    assert parse_folder_identity("欺诈游戏 (2026)")["year"] == 2026
    assert parse_folder_identity("凉宫春日的忧郁2006【14集】")["title"] == "凉宫春日的忧郁"
    assert parse_folder_identity("凉宫春日的忧郁2006【14集】")["year"] == 2006
    release_identity = parse_folder_identity("[SAIO-Raws] Gin no Saji [BD 1920x1080 HEVC-10bit OPUS]")
    assert release_identity["title"] == "Gin no Saji"
    assert release_identity["year"] is None
    airota_identity = parse_folder_identity(
        "[Airota][Sakurasou no Pet na Kanojo][BDRip 1080p AVC AAC][CHT]"
    )
    assert airota_identity["title"] == "Sakurasou no Pet na Kanojo"
    assert airota_identity["normalized_title"] == "sakurasounopetnakanojo"
    assert parse_folder_identity("作品名 总集篇")["installment_kind"] == "recap"
    assert directory_installment_identity("Season 02") == {"season": 2, "installment_kind": "tv"}
    assert directory_installment_identity("Specials") == {"season": 1, "installment_kind": "sp"}


def test_tmdb_candidates_query_decodes_html_entity_and_truncated_tag(tmp_path: Path) -> None:
    service = new_media_test_service()
    repository = repository_for(tmp_path)
    root_dir = tmp_path / "media"
    root_dir.mkdir()
    root = repository.create_root(root_values(root_dir, name="媒体", primary=True))
    service.repository = repository
    queries: list[str] = []

    class Tmdb:
        @staticmethod
        def enabled() -> bool:
            return True

        @staticmethod
        def search(query: str, **_kwargs: Any) -> list[dict[str, Any]]:
            queries.append(query)
            return [{
                "id": 123,
                "title": "Heaven's Lost Property: Final Eternal My Master",
                "release_date": "2014-01-01",
            }]

    service.tmdb = Tmdb()
    rows = service._tmdb_candidates({
        "title": "Heaven&#39;s Lost Property Final Eternal My Master [BDRip",
        "root_id": root["id"],
        "year": 2014,
    })

    assert queries == ["Heaven's Lost Property Final Eternal My Master"]
    assert rows and rows[0]["provider_id"] == "123"


def test_review_items_are_rescraped_during_incremental_scan() -> None:
    assert media_item_needs_scrape({"scrape_state": "review"}, full=False)
    assert media_item_needs_scrape({"scrape_state": "unmatched"}, full=False)
    assert not media_item_needs_scrape(
        {"scrape_state": "matched", "last_scraped_at": 1_000, "metadata": {}},
        full=False,
        now=1_100,
    )


def test_pending_item_is_auto_scraped_without_waiting_for_next_root_scan() -> None:
    service = new_media_test_service()
    service._pending_scrape_checked_at = 0.0
    service.repository = SimpleNamespace(
        list_roots=lambda: [{"id": 1, "enabled": True, "status": "online"}],
        list_items=lambda: [
            {"id": 8, "root_id": 1, "scrape_state": "matched", "first_seen_at": 1},
            {"id": 7, "root_id": 1, "scrape_state": "pending", "first_seen_at": 2},
        ],
    )
    scraped: list[int] = []
    synced: list[bool] = []
    service.scrape_item = lambda item_id: scraped.append(item_id) or {  # type: ignore[method-assign]
        "id": item_id,
        "scrape_state": "matched",
    }
    service.sync_review_jobs = lambda: synced.append(True)  # type: ignore[method-assign]

    result = service.auto_scrape_pending_item(now=100)

    assert result == {"id": 7, "scrape_state": "matched"}
    assert scraped == [7]
    assert synced == [True]
    assert service.auto_scrape_pending_item(now=110) is None


def test_metadata_provider_status_and_tmdb_configuration_error() -> None:
    service = new_media_test_service()
    service.repository = SimpleNamespace(get_item=lambda item_id: {"id": item_id, "title": "测试作品"})
    service.tmdb = SimpleNamespace(enabled=lambda: False)

    status = service.metadata_provider_status()

    assert status["bangumi"]["enabled"] is True
    assert status["tmdb"]["enabled"] is False
    assert "Bearer Token" in status["tmdb"]["reason"]
    with pytest.raises(ValueError, match="TMDB 尚未配置"):
        service.resolve_provider_id(1, "TMDB", "83958")
    with pytest.raises(ValueError, match="正整数"):
        service.resolve_provider_id(1, "bangumi", "not-an-id")


def test_season_and_special_directories_form_separate_media_items(tmp_path: Path) -> None:
    root = tmp_path / "library"
    season_one = root / "作品" / "Season 1"
    season_two = root / "作品" / "Season 2"
    specials = root / "作品" / "Specials"
    for directory in (season_one, season_two, specials):
        directory.mkdir(parents=True, exist_ok=True)

    first = season_one / "Show S01E01.mkv"
    second = season_two / "Show S02E01.mkv"
    special = specials / "Show SP01.mkv"
    assert MediaLibraryService._item_folder(root, first, "library") == season_one
    assert MediaLibraryService._item_folder(root, second, "library") == season_two
    assert MediaLibraryService._item_folder(root, special, "library") == specials
    assert MediaLibraryService._item_identity(root, season_one)["season"] == 1
    assert MediaLibraryService._item_identity(root, season_two)["season"] == 2
    assert MediaLibraryService._item_identity(root, specials)["installment_kind"] == "sp"
    assert MediaLibraryService._item_identity(root, specials)["title"] == "作品"

    explicit_parent = root / "恶魔高校 第三季" / "Season 1"
    explicit_parent.mkdir(parents=True)
    explicit_identity = MediaLibraryService._item_identity(root, explicit_parent)
    assert explicit_identity["title"] == "恶魔高校"
    assert explicit_identity["season"] == 3

    # 续作目录「标题 2/Season 1」: 父目录的裸序号是季号证据, 不能被 "Season 1"
    # 覆盖, 否则续作会被并进第一季(生产: 赛博朋克 边缘行者 2)。
    sequel_parent = root / "赛博朋克：边缘行者 2" / "Season 1"
    sequel_parent.mkdir(parents=True)
    sequel_identity = MediaLibraryService._item_identity(root, sequel_parent)
    assert sequel_identity["season"] == 2
    assert sequel_identity["installment_kind"] == "tv"


def test_missing_media_requires_two_successful_scans(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Show", {"folder_name": "Show", "title": "Show"})
    media_file, _changed = repository.upsert_file(
        int(item["id"]),
        "Season 1/Show S01E01.mkv",
        {
            "filename": "Show S01E01.mkv",
            "size": 100,
            "mtime_ns": 1,
            "fingerprint": "one",
            "episode": 1,
            "season": 1,
            "episode_kind": "tv",
        },
    )

    repository.mark_missing_after_scan(int(root["id"]), [], [])
    assert repository.get_item(int(item["id"]))["available"] is True  # type: ignore[index]
    assert repository.files_for_item(int(item["id"]), available_only=False)[0]["available"] is True
    repository.mark_missing_after_scan(int(root["id"]), [], [])
    assert repository.get_item(int(item["id"]))["available"] is False  # type: ignore[index]
    assert repository.files_for_item(int(item["id"]), available_only=False)[0]["available"] is False
    assert media_file["id"] > 0


def test_overlapping_media_roots_are_rejected(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    child = root_dir / "child"
    child.mkdir(parents=True)
    repository = repository_for(tmp_path)
    repository.migrate_legacy_root(str(root_dir), "/downloads")
    service = new_media_test_service()
    service.repository = repository
    service.mounts = lambda: [{"path": str(tmp_path.resolve()), "filesystem": "test", "source": "test"}]  # type: ignore[method-assign]

    with pytest.raises(ValueError, match="不能与现有目录重叠"):
        service.validate_root_values(root_values(child, name="重叠目录"))


def test_host_to_downloader_mapping_uses_longest_prefix(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    nested = root_dir / "fast"
    nested.mkdir(parents=True)
    repository = repository_for(tmp_path)
    repository.migrate_legacy_root(str(root_dir), "/downloads")
    repository.create_root({**root_values(nested, name="高速目录"), "downloader_path": "/fast"})
    service = new_media_test_service()
    service.repository = repository

    assert service.downloader_path_for_host(nested / "Show" / "episode.mkv") == "/fast/Show/episode.mkv"


class MemoryCache:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], Any] = {}

    def get(self, namespace: str, key: str, _ttl: int) -> Any:
        return self.values.get((namespace, key))

    def get_any(self, namespace: str, key: str) -> Any:
        return self.values.get((namespace, key))

    def set(self, namespace: str, key: str, value: Any) -> None:
        self.values[(namespace, key)] = value


def test_llm_ranking_never_auto_accepts_low_confidence_match(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Unknown", {"folder_name": "Unknown", "title": "Unknown"})

    class Bgm:
        @staticmethod
        def search_subject(_query: str, force_refresh: bool = False) -> dict[str, Any]:
            del force_refresh
            return {"data": [{"id": 42, "name": "Unknown Side Story", "name_cn": "", "date": "2026-01-01"}]}

    class Ai:
        @staticmethod
        def available() -> bool:
            return True

        @staticmethod
        def chat_json(_messages: list[dict[str, str]], max_tokens: int) -> dict[str, Any]:
            del max_tokens
            return {"provider": "bangumi", "provider_id": "42", "confidence": 0.99, "explanation": "看起来相近"}

    monitor = SimpleNamespace(bgm=Bgm(), cache=MemoryCache(), ai_client=lambda: Ai())
    service = new_media_test_service()
    service.repository = repository
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=monitor))
    service.tmdb = cast(Any, SimpleNamespace(enabled=lambda: False))

    result = service.scrape_item(int(item["id"]))

    assert result["scrape_state"] == "review"
    reviews = repository.list_reviews()
    assert reviews[0]["item"]["id"] == item["id"]
    assert reviews[0]["candidates"][0]["llm_explanation"] == "看起来相近"


def test_review_candidate_survives_remote_failure_and_accepts_atomically(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Show", {"folder_name": "Show", "title": "Show"})
    candidate = repository.replace_candidates(
        int(item["id"]),
        [{"provider": "bangumi", "provider_id": "42", "title": "候选", "score": 0.7, "payload": {}}],
    )[0]
    service = new_media_test_service()
    service.repository = repository
    service._metadata_from_candidate = lambda *_args: (_ for _ in ()).throw(TimeoutError("upstream"))  # type: ignore[method-assign]

    with pytest.raises(TimeoutError, match="upstream"):
        service.resolve_candidate(int(candidate["id"]), expected_item_id=int(item["id"]))
    assert repository.list_reviews()[0]["candidates"][0]["id"] == candidate["id"]

    accepted = repository.apply_review_metadata(
        int(candidate["id"]),
        {"title": "已确认", "bangumi_subject_id": 42, "metadata": {"summary": "ok"}},
        expected_item_id=int(item["id"]),
        confidence=0.7,
    )
    assert accepted["scrape_state"] == "matched"
    assert accepted["title"] == "已确认"
    assert repository.list_reviews() == []
    with pytest.raises(KeyError):
        repository.apply_review_metadata(
            int(candidate["id"]),
            {"title": "重复写入", "metadata": {}},
            expected_item_id=int(item["id"]),
            confidence=1,
        )


def test_rescrape_preserves_manual_overrides_and_provider_pin(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Show", {"folder_name": "Show", "title": "Show"})
    metadata = {
        "manual": {"title": "手动标题", "original_title": "Manual Title", "year": 2001},
        "provider_hints": {"bangumi_subject_id": 42},
    }
    repository.update_item_manual(
        int(item["id"]),
        metadata,
        {"title": "手动标题", "original_title": "Manual Title", "year": 2001},
    )

    matched = repository.apply_item_metadata(
        int(item["id"]),
        {
            "title": "Provider Title",
            "original_title": "Provider Original",
            "normalized_title": "providertitle",
            "year": 2020,
            "bangumi_subject_id": 99,
            "metadata": {"summary": "provider summary"},
        },
        state="matched",
        confidence=1,
    )
    assert matched["title"] == "手动标题"
    assert matched["original_title"] == "Manual Title"
    assert matched["year"] == 2001
    assert matched["bangumi_subject_id"] == 42
    assert matched["metadata"]["summary"] == "provider summary"
    assert matched["metadata"]["manual"] == metadata["manual"]
    assert matched["metadata"]["provider_hints"] == metadata["provider_hints"]

    candidate = repository.replace_candidates(
        int(item["id"]),
        [{"provider": "bangumi", "provider_id": "42", "title": "候选", "score": 0.7, "payload": {}}],
    )[0]
    accepted = repository.apply_review_metadata(
        int(candidate["id"]),
        {"title": "Accepted Title", "metadata": {"summary": "accepted summary"}},
        expected_item_id=int(item["id"]),
        confidence=0.7,
    )
    assert accepted["title"] == "手动标题"
    assert accepted["metadata"]["summary"] == "accepted summary"
    assert accepted["metadata"]["manual"] == metadata["manual"]
    assert accepted["metadata"]["provider_hints"] == metadata["provider_hints"]


def test_automatic_match_removes_stale_pending_candidates(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Show", {"folder_name": "Show", "title": "Show"})
    repository.replace_candidates(
        int(item["id"]),
        [{"provider": "bangumi", "provider_id": "1", "title": "错误候选", "score": 0.2, "payload": {}}],
    )

    matched = repository.apply_item_metadata(
        int(item["id"]),
        {"title": "正确作品", "bangumi_subject_id": 42, "metadata": {}},
        state="matched",
        confidence=1,
    )

    assert matched["scrape_state"] == "matched"
    assert repository.list_reviews() == []
    with repository.state.session() as db:
        assert db.execute(text("select count(*) from scrape_candidates where item_id = :item_id"), {"item_id": item["id"]}).scalar_one() == 0


def test_incremental_discovery_does_not_overwrite_matched_metadata(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(
        int(root["id"]),
        "Series/Season 4",
        {"folder_name": "Season 4", "title": "Series", "season": 4, "installment_kind": "tv"},
    )
    repository.apply_item_metadata(
        int(item["id"]),
        {
            "title": "Series 第四季",
            "normalized_title": "series第四季",
            "season": 4,
            "installment_kind": "tv",
            "bangumi_subject_id": 42,
            "metadata": {},
        },
        state="matched",
        confidence=1,
    )

    rediscovered = repository.upsert_item(
        int(root["id"]),
        "Series/Season 4",
        {"folder_name": "Season 4", "title": "Series", "season": 4, "installment_kind": "tv"},
    )

    assert rediscovered["title"] == "Series 第四季"
    assert rediscovered["normalized_title"] == "series第四季"
    assert rediscovered["bangumi_subject_id"] == 42


def test_same_save_path_merges_subscription_and_media_item(tmp_path: Path) -> None:
    """生产回归(2026-10-24): 订阅项与其 save_path 扫描出的本地媒体项生成两张
    一模一样的卡片。同一目录必须直接绑定, 不再依赖 subject/season/kind 全等。"""
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(
        int(root["id"]), "Show/Season 1", {"folder_name": "Season 1", "title": "Show", "season": 1, "installment_kind": "tv"}
    )
    repository.apply_item_metadata(
        int(item["id"]),
        {"title": "Show", "bangumi_subject_id": 123, "season": 1, "installment_kind": "tv", "metadata": {}},
        state="matched", confidence=1,
    )
    repository.upsert_file(
        int(item["id"]), "Show S01E01.mkv",
        {"filename": "Show S01E01.mkv", "size": 100, "mtime_ns": 1, "fingerprint": "f1",
         "episode": 1, "season": 1, "episode_kind": "tv"},
    )
    service = new_media_test_service()
    service.repository = repository
    ab_item = {
        "id": 8, "title": "Show", "season": 1, "installment_kind": "tv",
        "bangumi_tv": {},
        "local": {"paths": [str(root_dir / "Show/Season 1")], "path": str(root_dir / "Show/Season 1"), "files": []},
    }
    merged = service.enrich_catalog({"items": [ab_item]})
    assert len(merged["items"]) == 1
    assert merged["items"][0]["id"] == 8


def test_catalog_merges_only_exact_provider_season_and_kind(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Show", {"folder_name": "Show", "title": "Show", "season": 1})
    repository.apply_item_metadata(
        int(item["id"]),
        {"title": "Show", "bangumi_subject_id": 123, "season": 1, "installment_kind": "tv", "metadata": {}},
        state="matched",
        confidence=1,
    )
    repository.upsert_file(
        int(item["id"]),
        "Show S01E01.mkv",
        {"filename": "Show S01E01.mkv", "size": 100, "mtime_ns": 1, "fingerprint": "f1", "episode": 1, "season": 1, "episode_kind": "tv"},
    )
    service = new_media_test_service()
    service.repository = repository
    ab_item = {
        "id": 8,
        "title": "Show",
        "season": 1,
        "installment_kind": "tv",
        "bangumi_tv": {"subject_id": 123, "subject": {"id": 123}},
        "local": {"paths": [], "files": []},
    }

    merged = service.enrich_catalog({"items": [ab_item]})
    assert len(merged["items"]) == 1
    assert merged["items"][0]["scan_sources"] == [item["library_key"]]

    ab_item["season"] = 2
    separate = service.enrich_catalog({"items": [ab_item]})
    assert len(separate["items"]) == 2


def test_parse_media_episode_ignores_credit_menu_and_preview_tracks() -> None:
    assert parse_media_episode("[DBD-Raws][Date a Live][Director's Cut][PV][13][1080P].mkv")[0] is None
    assert parse_media_episode("[Group][Show][menu][D1][01][1080P].mkv")[0] is None
    # OP/ED/NC 等 credit 文件保留为 sp 记录, 但不带集号: 旧行为给它们编号
    # 会把 NCED01..14 变成特别篇 SP1..14(生产 2026-10-28 天降之物详情页)。
    assert parse_media_episode("[Group][Show][NCOP][1080P].mkv")[:3] == (None, 1, "sp")
    assert parse_media_episode("[Group][Show][NCED10][1080P].mkv")[:3] == (None, 1, "sp")
    assert parse_media_episode("[Group][Show][OP2][1080P].mkv")[:3] == (None, 1, "sp")
    assert parse_media_episode("[Group][Show][LOGO][1080P].mkv")[0] is None
    assert parse_media_episode("[Group][Show][13][1080P].mkv")[0] == 13.0
    assert parse_media_episode("恶魔高校 第三季 S01E13.mkv")[0] == 13.0


def test_virtual_item_specials_exclude_creditless_tracks() -> None:
    """NCED/NCOP 不再生成「特别篇 N」空卡, 真 SP 仍然保留。"""
    from ab_monitor.catalog.media_projection import MediaCatalogProjection

    def file_row(identifier: int, name: str, episode: float | None, kind: str,
                 duration: float | str = "00:24:00") -> dict[str, Any]:
        return {
            "id": identifier, "filename": name, "relative_path": name, "size": 10,
            "mtime_ns": identifier, "episode": episode, "episode_kind": kind,
            "media_info": {"codec_name": "h264", "duration": duration},
        }

    files = [
        file_row(1, "[G] Show [01][1080p].mkv", 1.0, "tv"),
        file_row(2, "[G] Show [02][1080p].mkv", 2.0, "tv"),
        # 存量行仍带旧编号: 展示层也必须跳过 credit 文件, 不必等重扫。
        file_row(3, "[G] Show [NCOP][1080p].mkv", 1.0, "sp"),
        file_row(4, "[G] Show [NCED03][1080p].mkv", 3.0, "sp"),
        file_row(5, "[G] Show [SP01][1080p].mkv", 1.0, "sp"),
        file_row(6, "[G] Show [SP02][1080p].mkv", 2.0, "sp"),
    ]
    projection = MediaCatalogProjection(SimpleNamespace(), lambda row: {}, lambda _pairs: None)
    item = {
        "id": 5, "root_id": 1, "library_key": "lib", "relative_path": "Show", "folder_name": "Show",
        "title": "Show", "original_title": "Show", "season": 1, "installment_kind": "tv",
        "bangumi_subject_id": 1, "year": 2026, "scrape_state": "matched",
        "metadata": {"eps": 2, "episodes": [{"episode": 1.0}, {"episode": 2.0}]},
    }
    virtual = projection._virtual_item(item, files=files, root={"host_path": "/library", "name": "本地"})
    assert [row["episode"] for row in virtual["episode_statuses"]] == [1.0, 2.0]
    assert [row["episode"] for row in virtual["special_episode_statuses"]] == [1.0, 2.0]
    # credit 文件仍被记录(没有静默丢弃), 只是不冒充特别篇。
    assert virtual["local"]["video_count"] == 6


def test_single_credit_file_folder_is_not_reclassified_as_movie() -> None:
    from ab_monitor.rules.folder_identity import _refine_item_identity

    identity = {"title": "Show NCOP", "season": 1, "installment_kind": "tv"}
    refined = _refine_item_identity(identity, ["[G] Show [NCOP][1080p].mkv"])
    assert refined["installment_kind"] == "tv"
    movie = _refine_item_identity(identity, ["Show Movie [BD][1080p].mkv"])
    assert movie["installment_kind"] == "movie"


def test_extra_release_covers_credits_menus_cm_pv_but_not_features() -> None:
    from ab_monitor.rules.folder_identity import is_extra_release

    for name in (
        "[G] Show [NCOP][1080p].mkv", "[G] Show [NCED01][1080p].mkv",
        "[G] Show [CM01][1080p].mkv", "[G] Show [Menu_Vol.1_2][1080p].mkv",
        "[G] Show [PV][1080p].mkv", "[G] Show [SP01][1080p].mkv",
    ):
        assert is_extra_release(name), name
    for name in (
        "[G] Show [01][1080p].mkv", "[G] Show [Movie][1080p].mkv",
        "[G] Show [Voice Drama][1080p].mkv", "EDENS ZERO - 05.mkv",
    ):
        assert not is_extra_release(name), name


def test_series_relations_maintenance_backfills_missing_subjects_once(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    for index, subject_id in enumerate((7150, 2617), start=1):
        item = repository.upsert_item(
            int(root["id"]), f"Show {index}", {"folder_name": f"Show {index}", "title": f"Show {index}"}
        )
        repository.apply_item_metadata(
            int(item["id"]),
            {"title": f"Show {index}", "bangumi_subject_id": subject_id},
            state="matched",
            confidence=1.0,
        )

    class Source:
        def __init__(self) -> None:
            self.fetched: list[int] = []
            self.values: dict[int, list[dict[str, Any]]] = {}

        def cached_related_subjects(self, subject_id: int) -> list[dict[str, Any]] | None:
            return self.values.get(subject_id)

        def related_subjects(self, subject_id: int) -> list[dict[str, Any]]:
            self.fetched.append(subject_id)
            self.values[subject_id] = [{"id": subject_id + 1, "type": 2, "relation": "续集"}]
            return self.values[subject_id]

    source = Source()
    service = object.__new__(MediaLibraryService)
    service.repository = repository
    service.runtime = SimpleNamespace(media_catalog=SimpleNamespace(bangumi=source))
    service._series_relations_synced_at = 0.0
    service._series_relation_failures = {}

    service.series_relations_maintenance()
    assert source.fetched == [2617, 7150]

    # Cache hit suppresses a second fetch on the next maintenance tick.
    service._series_relations_synced_at = 0.0
    service.series_relations_maintenance()
    assert source.fetched == [2617, 7150]


def test_bangumi_relation_chain_merges_franchise_without_title_matching(tmp_path: Path) -> None:
    from ab_monitor.catalog.media_projection import MediaCatalogProjection

    relations = {
        2617: [{"id": 7150, "type": 2, "relation": "续集"}],
        7150: [{"id": 2617, "type": 2, "relation": "前传"}, {"id": 12576, "type": 2, "relation": "续集"}],
        12576: [{"id": 7150, "type": 2, "relation": "前传"}, {"id": 86445, "type": 2, "relation": "续集"}],
        86445: [{"id": 12576, "type": 2, "relation": "前传"}],
    }
    rows = [
        {
            "id": 101,
            "title": "天降之物",
            "series_title": "天降之物",
            "series_key": "series-sora-1",
            "season": 1,
            "installment_kind": "tv",
            "summary": {"landed_count": 14, "expected_count": 14},
            "bangumi_tv": {"subject": {"id": 2617}},
        },
        {
            "id": 102,
            "title": "天降之物f",
            "series_title": "天降之物f",
            "series_key": "series-sora-2",
            "season": 1,
            "installment_kind": "tv",
            "summary": {"landed_count": 12, "expected_count": 12},
            "bangumi_tv": {"subject": {"id": 7150}},
        },
        {
            "id": 103,
            "title": "天降之物 计时的悲伤女神",
            "series_title": "天降之物 计时的悲伤女神",
            "series_key": "series-sora-movie",
            "season": 1,
            "installment_kind": "movie",
            "summary": {"landed_count": 1, "expected_count": 1},
            "bangumi_tv": {"subject": {"id": 12576}},
        },
        {
            "id": 104,
            "title": "そらのおとしものFinal 永遠の私の鳥籠",
            "series_title": "そらのおとしものFinal 永遠の私の鳥籠",
            "series_key": "series-sora-final",
            "season": 1,
            "installment_kind": "movie",
            "summary": {"landed_count": 1, "expected_count": 1},
            "bangumi_tv": {"subject": {"id": 86445}},
        },
    ]
    projection = MediaCatalogProjection(
        repository_for(tmp_path),
        lambda row: {},
        lambda _pairs: None,
        related_subjects=lambda subject_id: relations.get(subject_id, []),
    )

    projection._merge_series_groups(rows)

    assert len({row["series_key"] for row in rows}) == 1
    assert len({row["series_title"] for row in rows}) == 1


def test_single_episode_item_promotes_longest_feature_file() -> None:
    """天降之物 Final: 正片无集号时按最长非特典文件补成第 1 集。"""
    from ab_monitor.catalog.media_projection import MediaCatalogProjection

    def row(identifier: int, name: str, duration: float) -> dict[str, Any]:
        return {
            "id": identifier, "filename": name, "relative_path": name, "size": 10,
            "mtime_ns": identifier, "episode": None, "episode_kind": "tv",
            "media_info": {"codec_name": "h264", "duration": duration},
        }

    files = [
        row(1, "[G] Movie [Movie][1080p].mkv", 3028.0),
        row(2, "[G] Movie [CM01][1080p].mkv", 18.0),
        row(3, "[G] Movie [PV][1080p].mkv", 110.0),
    ]
    projection = MediaCatalogProjection(SimpleNamespace(), lambda value: {}, lambda _pairs: None)
    item = {
        "id": 7, "root_id": 1, "library_key": "lib", "relative_path": "Movie", "folder_name": "Movie",
        "title": "Movie", "original_title": "Movie", "season": 1, "installment_kind": "tv",
        "bangumi_subject_id": 2, "year": 2026, "scrape_state": "matched",
        "metadata": {"eps": 1, "episodes": []},
    }
    virtual = projection._virtual_item(item, files=files, root={"host_path": "/library", "name": "本地"})
    assert [entry["episode"] for entry in virtual["episode_statuses"]] == [1.0]
    assert virtual["episode_statuses"][0]["status"] == "complete"
    promoted = [file for file in virtual["local"]["files"] if file["episode"] == 1.0]
    assert [file["name"] for file in promoted] == ["[G] Movie [Movie][1080p].mkv"]


def test_upsert_file_persists_media_info_when_fingerprint_unchanged(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Show", {"folder_name": "Show", "title": "Show", "season": 1})
    base = {"filename": "Show S01E01.mkv", "size": 100, "mtime_ns": 1, "fingerprint": "f1", "episode": 1, "season": 1, "episode_kind": "tv"}
    repository.upsert_file(int(item["id"]), "Show S01E01.mkv", base)

    _, changed = repository.upsert_file(
        int(item["id"]), "Show S01E01.mkv", {**base, "media_info": {"codec_name": "hevc", "duration": 1440.0}}
    )

    assert changed is False
    row = repository.files_for_item(int(item["id"]))[0]
    assert row["media_info"] == {"codec_name": "hevc", "duration": 1440.0}


def test_local_media_seasons_collapse_into_one_franchise_card(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    probe = {"codec_name": "hevc", "duration": 1440.0}

    def seed(relative: str, folder: str, title: str, season: int, episodes: list[int]) -> dict[str, Any]:
        item = repository.upsert_item(
            int(root["id"]), relative,
            {"folder_name": folder, "title": title, "season": season, "installment_kind": "tv", "scrape_state": "matched"},
        )
        for number in episodes:
            name = f"S{season:02d}E{number:02d}.mkv"
            repository.upsert_file(
                int(item["id"]), name,
                {
                    "filename": name, "size": 100, "mtime_ns": number, "fingerprint": f"{relative}:{number}",
                    "episode": float(number), "season": season, "episode_kind": "tv",
                    **({"media_info": probe} if number != 90 else {}),
                },
            )
        return item

    season1 = seed("恶魔高校 第一季/Season 1", "Season 1", "恶魔高校 D×D", 1, [1, 2])
    season3 = seed("恶魔高校 第三季/Season 1", "Season 1", "恶魔高校 D×D BorN", 3, [1, 2, 90])
    duplicate1 = seed("恶魔高校 第一季", "恶魔高校 第一季", "恶魔高校 D×D", 1, [1])
    broken_title = repository.upsert_item(
        int(root["id"]), "Working!! (2010)/Season 01", {"folder_name": "Season 01", "title": "Working!! (2010", "season": 1, "installment_kind": "tv", "scrape_state": "matched"},
    )
    repository.upsert_file(
        int(broken_title["id"]), "W S01E01.mkv",
        {"filename": "W S01E01.mkv", "size": 1, "mtime_ns": 1, "fingerprint": "w1", "episode": 1.0, "season": 1, "episode_kind": "tv", "media_info": probe},
    )

    service = new_media_test_service()
    service.repository = repository
    merged = service.enrich_catalog({"items": []})

    by_media_id = {int(row["media_item_id"]): row for row in merged["items"]}
    # the duplicate same-title season-1 scan merges into the season-1 row
    assert int(duplicate1["id"]) not in by_media_id
    card1 = by_media_id[int(season1["id"])]
    card3 = by_media_id[int(season3["id"])]
    working = by_media_id[int(broken_title["id"])]

    assert card1["series_key"] == card3["series_key"]
    assert working["title"] == "Working!! (2010)"
    entry_ids = {entry["id"] for entry in card1["series_entries"]}
    assert entry_ids == {int(card1["id"]), int(card3["id"])}
    assert card1["series_title"] == "恶魔高校 D×D"
    assert [entry["season"] for entry in card1["series_entries"]] == [1, 3]
    # Episode 90 has no probe result (still-downloading preallocation) and must
    # not count as a landed episode nor a playable file.
    assert card3["local"]["episodes"] == [1.0, 2.0]
    assert card3["summary"]["landed_count"] == 2
    unplayed = next(row for row in card3["local"]["files"] if row["episode"] == 90.0)
    assert unplayed["completed"] is False
    # the still-downloading episode stays visible as a placeholder
    assert [(s["episode"], s["status"]) for s in card3["episode_statuses"]] == [(1.0, "complete"), (2.0, "complete"), (90.0, "downloading")]


def test_local_media_season_joins_subscription_series_card(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    probe = {"codec_name": "hevc", "duration": 1440.0}
    item = repository.upsert_item(
        int(root["id"]), "约会大作战/Season 1",
        {"folder_name": "Season 1", "title": "约会大作战", "season": 1, "installment_kind": "tv", "scrape_state": "matched"},
    )
    repository.upsert_file(
        int(item["id"]), "Date S01E01.mkv",
        {"filename": "Date S01E01.mkv", "size": 10, "mtime_ns": 1, "fingerprint": "d1", "episode": 1.0, "season": 1, "episode_kind": "tv", "media_info": probe},
    )

    service = new_media_test_service()
    service.repository = repository
    digest = legacy_series_digest("约会大作战")
    ab_item = {
        "id": 44,
        "title": "约会大作战 第三季",
        "season": 3,
        "installment_kind": "tv",
        "series_key": f"series-{digest}",
        "series_title": "约会大作战",
        "series_entries": [{"id": 44, "title": "约会大作战 第三季", "season": 3, "kind": "tv", "label": "第 3 季", "landed_count": 12, "expected_count": 12}],
        "bangumi_tv": {"subject_id": 999, "subject": {"id": 999}},
        "local": {"paths": [], "files": []},
    }

    merged = service.enrich_catalog({"items": [ab_item]})

    assert len(merged["items"]) == 2
    rows = merged["items"]
    entry_ids = {entry["id"] for entry in rows[0]["series_entries"]}
    assert entry_ids == {44, MEDIA_ID_OFFSET + int(item["id"])}
    assert rows[1]["series_entries"] == rows[0]["series_entries"]
    assert {row["series_key"] for row in rows} == {f"series-{digest}"}


def test_unlanded_local_media_episodes_render_as_placeholders(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(
        int(root["id"]), "新番",
        {"folder_name": "新番", "title": "新番", "season": 1, "installment_kind": "tv"},
    )
    repository.apply_item_metadata(
        int(item["id"]),
        {
            "title": "新番",
            "season": 1,
            "installment_kind": "tv",
            "metadata": {
                "eps": 12,
                "episodes": [
                    {
                        "episode": float(number),
                        "title": f"第 {number} 话",
                        "original_title": f"Episode {number}",
                        "airdate": "2024-01-10",
                    }
                    for number in range(1, 13)
                ],
            },
        },
        state="matched",
        confidence=1,
    )
    probe = {"codec_name": "hevc", "duration": 1440.0}
    repository.upsert_file(
        int(item["id"]), "Show S01E01.mkv",
        {"filename": "Show S01E01.mkv", "size": 100, "mtime_ns": 1, "fingerprint": "p1", "episode": 1.0, "season": 1, "episode_kind": "tv", "media_info": probe},
    )
    repository.upsert_file(
        int(item["id"]), "Show S01E02.mkv",
        {"filename": "Show S01E02.mkv", "size": 100, "mtime_ns": 2, "fingerprint": "p2", "episode": 2.0, "season": 1, "episode_kind": "tv"},
    )

    service = new_media_test_service()
    service.repository = repository
    merged = service.enrich_catalog({"items": []})

    row = merged["items"][0]
    statuses = {float(s["episode"]): s["status"] for s in row["episode_statuses"]}
    assert statuses[1.0] == "complete"
    assert statuses[2.0] == "downloading"
    assert all(statuses[float(number)] == "missing" for number in range(3, 13))
    assert row["summary"]["landed_count"] == 1
    assert row["summary"]["expected_count"] == 12


class _LiveJobsView(Mapping):
    """Read-through view over the job service: assertions see fresh state."""

    def __init__(self, jobs_service: Any) -> None:
        self._jobs = jobs_service

    def __getitem__(self, job_id: str) -> dict[str, Any]:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def __iter__(self):
        return iter(read_job_rows(self._jobs))

    def __len__(self) -> int:
        return len(read_job_rows(self._jobs))


def _series_service(
    repository: MediaRepository, *, ai_available: bool = False, ai_reply: dict[str, Any] | None = None
) -> tuple[MediaLibraryService, _LiveJobsView]:
    jobs_service = build_job_service()

    class FakeAi:
        def available(self) -> bool:
            return ai_available

        def chat_json(self, _messages: object, **_kwargs: object) -> dict[str, Any]:
            return ai_reply or {}

    class FakeMonitor:
        def ai_client(self) -> FakeAi:
            return FakeAi()

    service = new_media_test_service()
    service.repository = repository
    service._series_review_synced_at = 0.0
    service._jobs = None
    service.runtime = inject_media_test_ports(SimpleNamespace(
        repository=repository.state,
        monitor=FakeMonitor(),
        legacy=SimpleNamespace(now_iso=lambda: "2026-08-25T00:00:00+08:00"),
        jobs=jobs_service,
    ))
    return service, _LiveJobsView(jobs_service)


def test_franchise_merge_requires_decision_and_applies_user_approval(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    service, jobs_store = _series_service(repository)
    items = [
        {"id": 40, "title": "青春猪头少年不会梦到怀梦美少女", "season": 1, "installment_kind": "tv", "series_key": "series-a", "series_title": "青春猪头少年不会梦到怀梦美少女", "local": {"paths": [], "files": []}},
        {"id": 41, "title": "青春猪头少年不会梦到圣诞服女郎", "season": 1, "installment_kind": "tv", "series_key": "series-b", "series_title": "青春猪头少年不会梦到圣诞服女郎", "local": {"paths": [], "files": []}},
    ]

    pending = service.enrich_catalog({"items": [dict(row) for row in items]})

    assert len(pending["items"]) == 2
    assert len({row["series_key"] for row in pending["items"]}) == 2
    review_jobs = [job for job in jobs_store.values() if job.get("type") == "series_review"]
    assert len(review_jobs) == 1
    assert review_jobs[0]["status"] == "waiting_input"
    assert review_jobs[0]["series_pair"]["left_title"] == "青春猪头少年不会梦到怀梦美少女"

    decision = service.resolve_series_review(review_jobs[0]["series_pair"]["key"], True)
    assert decision["ok"] is True
    assert jobs_store[review_jobs[0]["id"]]["status"] == "succeeded"

    merged = service.enrich_catalog({"items": [dict(row) for row in items]})

    assert len({row["series_key"] for row in merged["items"]}) == 1
    labels = [entry["label"] for entry in merged["items"][0]["series_entries"]]
    assert labels == ["怀梦美少女", "圣诞服女郎"]
    assert merged["items"][0]["series_title"] == "青春猪头少年不会梦到"


def test_explicit_seasons_with_same_title_merge_across_save_folders(tmp_path: Path) -> None:
    from legacy_test_support import load_legacy_module

    legacy = load_legacy_module(Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    service, _ = _series_service(repository_for(tmp_path))
    rows = []
    for item_id, title, save_path in (
        (8, "Re：从零开始的异世界生活 第四季 丧失篇", "/media/Re：从零开始的异世界生活 (2016)/Season 01"),
        (53, "Re：从零开始的异世界生活 第四季 夺还篇", "/media/Re：从零开始的异世界生活 夺还篇/Season 4"),
    ):
        rows.append({
            "id": item_id,
            "title": title,
            "summary": {"landed_count": 8, "expected_count": 8},
            **legacy.installment_identity(title, 4, save_path),
        })
    for media_id, landed in ((2, 12), (3, 25)):
        rows.append({
            "id": MEDIA_ID_OFFSET + media_id,
            "title": "Re：从零开始的异世界生活",
            "summary": {"landed_count": landed, "expected_count": 25},
            **legacy.installment_identity(
                "Re：从零开始的异世界生活", 1,
                "/media/Re：从零开始的异世界生活 (2016)/Season 01",
            ),
        })
    assert rows[0]["series_key"] != rows[1]["series_key"]

    service._merge_series_groups(rows)

    assert rows[0]["series_key"] == rows[1]["series_key"]
    assert rows[0]["series_title"] == rows[1]["series_title"] == "Re：从零开始的异世界生活"
    assert len({row["series_key"] for row in rows}) == 1
    assert {entry["id"] for entry in rows[0]["series_entries"]} == {8, 53, MEDIA_ID_OFFSET + 3}


def test_franchise_candidate_accepts_short_base_with_sequel_or_subtitle() -> None:
    from ab_monitor.rules.media_catalog import franchise_candidate_title_pair

    assert franchise_candidate_title_pair("天降之物", "天降之物f")
    assert franchise_candidate_title_pair("天降之物", "天降之物 计时的悲伤女神")
    assert not franchise_candidate_title_pair("天降之物f", "天降之物 计时的悲伤女神")
    assert not franchise_candidate_title_pair("LoveLive!", "LoveLive! Sunshine!!")


def test_short_base_franchise_proposes_review_and_merges_after_approval(tmp_path: Path) -> None:
    repository = repository_for(tmp_path)
    service, jobs_store = _series_service(repository)
    items = [
        {
            "id": 60,
            "title": "天降之物",
            "season": 1,
            "installment_kind": "tv",
            "series_key": "series-sora",
            "series_title": "天降之物",
            "local": {"paths": [], "files": []},
        },
        {
            "id": 61,
            "title": "天降之物f",
            "season": 1,
            "installment_kind": "tv",
            "series_key": "series-sora-f",
            "series_title": "天降之物f",
            "local": {"paths": [], "files": []},
        },
    ]

    service.enrich_catalog({"items": [dict(row) for row in items]})
    review_jobs = [job for job in jobs_store.values() if job.get("type") == "series_review"]
    assert review_jobs
    for job in review_jobs:
        if job.get("status") == "waiting_input":
            service.resolve_series_review(job["series_pair"]["key"], True)

    merged = service.enrich_catalog({"items": [dict(row) for row in items]})

    assert len({row["series_key"] for row in merged["items"]}) == 1


def test_zero_episode_duplicate_subject_entry_is_not_counted_as_missing(tmp_path: Path) -> None:
    service, _ = _series_service(repository_for(tmp_path))
    rows = [
        {
            "id": MEDIA_ID_OFFSET + 290,
            "title": "天降之物f",
            "season": 1,
            "installment_kind": "tv",
            "series_key": "series-sora-f",
            "series_title": "天降之物f",
            "summary": {"landed_count": 12, "expected_count": 12},
            "bangumi_tv": {"subject": {"id": 7150}},
        },
        {
            "id": MEDIA_ID_OFFSET + 342,
            "title": "天降之物f",
            "season": 2,
            "installment_kind": "tv",
            "series_key": "series-sora-f",
            "series_title": "天降之物f",
            "summary": {"landed_count": 0, "expected_count": 12},
            "bangumi_tv": {"subject": {"id": 7150}},
        },
    ]

    service._merge_series_groups(rows)

    expected = {MEDIA_ID_OFFSET + 290}
    assert {entry["id"] for entry in rows[0]["series_entries"]} == expected
    assert rows[1]["series_entries"] == rows[0]["series_entries"]


def test_relation_grouped_same_slot_entries_from_distinct_subjects_coexist(tmp_path: Path) -> None:
    """天降之物(f, subject 7150) 与第一季(2617) 在合并系列里同为 (tv, season=1)。

    slot 去重只允许在同一个 subject 内顶掉重复目录; 不同作品共享 season=1
    时必须共存(按钮标签由既有冲突逻辑区分), 否则 f 的 12 集会从系列卡消失。
    """
    service, _ = _series_service(repository_for(tmp_path))
    rows = [
        {
            "id": MEDIA_ID_OFFSET + 289,
            "title": "天降之物",
            "season": 1,
            "installment_kind": "tv",
            "series_key": "series-sora",
            "series_title": "天降之物",
            "summary": {"landed_count": 14, "expected_count": 14},
            "bangumi_tv": {"subject": {"id": 2617}},
        },
        {
            "id": MEDIA_ID_OFFSET + 290,
            "title": "天降之物f",
            "season": 1,
            "installment_kind": "tv",
            "series_key": "series-sora",
            "series_title": "天降之物f",
            "summary": {"landed_count": 12, "expected_count": 12},
            "bangumi_tv": {"subject": {"id": 7150}},
        },
    ]

    service._merge_series_groups(rows)

    entry_ids = {entry["id"] for entry in rows[0]["series_entries"]}
    assert entry_ids == {MEDIA_ID_OFFSET + 289, MEDIA_ID_OFFSET + 290}
    labels = {entry["id"]: entry.get("label") for entry in rows[0]["series_entries"]}
    assert len(set(labels.values())) == len(labels)
    assert rows[1]["series_entries"] == rows[0]["series_entries"]


def test_generic_kind_label_yields_to_distinct_title_on_merged_card(tmp_path: Path) -> None:
    """单一 movie 条目的按钮不该停在泛称「剧场版」。

    唯一 movie 不构成 slot 冲突, label 冲突逻辑不会触发; 当条目真实标题与
    系列基名不同(有区分度)时, 泛称必须让位给真实标题。title==基名的单
    movie 系列保留泛称, 不丢类型信息。
    """
    service, _ = _series_service(repository_for(tmp_path))
    rows = [
        {
            "id": MEDIA_ID_OFFSET + 289,
            "title": "天降之物",
            "season": 1,
            "installment_kind": "tv",
            "series_key": "series-sora",
            "series_title": "天降之物",
            "summary": {"landed_count": 14, "expected_count": 14},
            "bangumi_tv": {"subject": {"id": 2617}},
        },
        {
            "id": MEDIA_ID_OFFSET + 290,
            "title": "天降之物f",
            "season": 1,
            "installment_kind": "tv",
            "series_key": "series-sora",
            "series_title": "天降之物",
            "summary": {"landed_count": 12, "expected_count": 12},
            "bangumi_tv": {"subject": {"id": 7150}},
        },
        {
            "id": MEDIA_ID_OFFSET + 292,
            "title": "天降之物 计时的悲伤女神",
            "season": 1,
            "installment_kind": "movie",
            "installment_label": "剧场版",
            "series_key": "series-sora",
            "series_title": "天降之物",
            "summary": {"landed_count": 1, "expected_count": 1},
            "bangumi_tv": {"subject": {"id": 12576}},
        },
    ]

    service._merge_series_groups(rows)

    labels = {entry["id"]: entry.get("label") for entry in rows[0]["series_entries"]}
    assert labels[MEDIA_ID_OFFSET + 292] == "天降之物 计时的悲伤女神"
    # tv 条目间的具体文案由既有 slot 冲突(suffix/else)逻辑决定, 不在此断言;
    # 本修复的核心=movie 泛称在有区分度标题时让位。
    assert labels[MEDIA_ID_OFFSET + 289] != "剧场版"
    assert labels[MEDIA_ID_OFFSET + 290] != "剧场版"


def test_same_title_without_season_evidence_keeps_distinct_folders(tmp_path: Path) -> None:
    service, _ = _series_service(repository_for(tmp_path))
    rows = [
        {"id": 1, "title": "同名作品", "season": 1, "series_key": "folder-a", "series_title": "同名作品"},
        {"id": 2, "title": "同名作品", "season": 1, "series_key": "folder-b", "series_title": "同名作品"},
    ]

    service._merge_series_groups(rows)

    assert rows[0]["series_key"] != rows[1]["series_key"]


def test_plain_numbered_seasons_merge_across_distinct_folders(tmp_path: Path) -> None:
    service, _ = _series_service(repository_for(tmp_path))
    rows = [
        {"id": 1, "title": "某作品 第二季", "season": 2, "series_key": "folder-season-2", "series_title": "某作品"},
        {"id": 2, "title": "某作品 第三季", "season": 3, "series_key": "folder-season-3", "series_title": "某作品"},
    ]

    service._merge_series_groups(rows)

    assert rows[0]["series_key"] == rows[1]["series_key"]
    assert [entry["season"] for entry in rows[0]["series_entries"]] == [2, 3]


def test_series_review_job_decides_with_llm_when_configured(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    service, jobs_store = _series_service(
        repository,
        ai_available=True,
        ai_reply={"same_series": True, "confidence": 0.95, "explanation": "同一系列的续作剧场版"},
    )
    items = [
        {"id": 40, "title": "青春猪头少年不会梦到怀梦美少女", "season": 1, "installment_kind": "tv", "series_key": "series-a", "series_title": "青春猪头少年不会梦到怀梦美少女", "local": {"paths": [], "files": []}},
        {"id": 41, "title": "青春猪头少年不会梦到娇怜外出妹", "season": 1, "installment_kind": "tv", "series_key": "series-c", "series_title": "青春猪头少年不会梦到娇怜外出妹", "local": {"paths": [], "files": []}},
    ]

    service.enrich_catalog({"items": [dict(row) for row in items]})

    review_jobs = [job for job in jobs_store.values() if job.get("type") == "series_review"]
    assert len(review_jobs) == 1
    assert review_jobs[0]["status"] == "queued"

    service.run_series_review_job(review_jobs[0]["id"])

    assert jobs_store[review_jobs[0]["id"]]["status"] == "succeeded"
    entry = repository.state.get_cache_entry("series_franchise", review_jobs[0]["series_pair"]["key"])
    assert entry and entry["value"]["same_series"] is True
    assert entry["value"]["source"] == "llm"

    merged = service.enrich_catalog({"items": [dict(row) for row in items]})
    assert len({row["series_key"] for row in merged["items"]}) == 1


def test_failed_series_review_requeues_serially_after_cool_down(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    service, jobs_store = _series_service(repository, ai_available=True)
    items = [
        {"id": 40, "title": "青春猪头少年不会梦到怀梦美少女", "season": 1, "installment_kind": "tv", "series_key": "series-a", "series_title": "青春猪头少年不会梦到怀梦美少女", "local": {"paths": [], "files": []}},
        {"id": 41, "title": "青春猪头少年不会梦到圣诞服女郎", "season": 1, "installment_kind": "tv", "series_key": "series-b", "series_title": "青春猪头少年不会梦到圣诞服女郎", "local": {"paths": [], "files": []}},
        {"id": 42, "title": "青春猪头少年不会梦到娇怜外出妹", "season": 1, "installment_kind": "tv", "series_key": "series-c", "series_title": "青春猪头少年不会梦到娇怜外出妹", "local": {"paths": [], "files": []}},
    ]

    service.enrich_catalog({"items": [dict(row) for row in items]})

    # with AI configured only one LLM decision runs at a time (rate limits)
    queued = [job for job in jobs_store.values() if job.get("status") == "queued"]
    assert len(queued) == 1

    job_id = queued[0]["id"]
    first_claim = service.jobs.execution.claim(job_id, "series_review")
    assert first_claim.ok
    service.jobs.execution.fail(job_id, token=first_claim.token, error="ValueError: AI HTTP 429", extra={"retry_not_before": 0})
    service._series_review_synced_at = 0.0
    service.enrich_catalog({"items": [dict(row) for row in items]})
    assert jobs_store[job_id]["status"] == "queued"

    # a job inside its cool-down window is not retried, and other pairs wait
    retry_claim = service.jobs.execution.claim(job_id, "series_review")
    assert retry_claim.ok
    service.jobs.execution.fail(job_id, token=retry_claim.token, error="ValueError: AI HTTP 429", extra={"retry_not_before": time.time() + 600})
    service._series_review_synced_at = 0.0
    service.enrich_catalog({"items": [dict(row) for row in items]})
    assert jobs_store[job_id]["status"] == "failed"
    assert not [job for job in jobs_store.values() if job.get("status") == "queued"]


def test_readable_franchise_title_trims_connective_suffix() -> None:
    from ab_monitor.rules.media_catalog import _readable_franchise_title

    assert _readable_franchise_title("凉宫春日的", ["凉宫春日的忧郁", "凉宫春日的忧郁2009", "凉宫春日的消失"]) == "凉宫春日"
    assert _readable_franchise_title("青春猪头少年不会梦到", ["青春猪头少年不会梦到怀梦美少女"]) == "青春猪头少年不会梦到"
    assert _readable_franchise_title("的的", ["最短标题"]) == "最短标题"


def test_enrich_maps_local_numbered_scan_statuses_onto_global_subscription_episodes(tmp_path: Path) -> None:
    """季内编号的本地文件(S04E12, "21(93)")并入全局编号(73-96)的订阅集时,
    不得作为孤儿集追加(同一集出现两张卡片), 应按序位重映射到对应全局集。"""
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Slime", {"folder_name": "Slime", "title": "Slime", "season": 4})
    repository.apply_item_metadata(
        int(item["id"]),
        {"title": "Slime", "bangumi_subject_id": 515594, "season": 4, "installment_kind": "tv", "metadata": {}},
        state="matched",
        confidence=1,
    )
    files = [
        ("Tensei Slime 4th Season S04E12.mkv", 12.0),
        ("[Group] Tensei Slime 4th Season - 21(93) [1080p].mkv", 21.0),
        ("Tensei Slime S04E73.mkv", 73.0),
        ("[Group] Tensei Slime S04 - 84.mkv", 84.0),
    ]
    for index, (name, episode) in enumerate(files):
        repository.upsert_file(
            int(item["id"]),
            name,
            {
                "filename": name, "size": 100 + index, "mtime_ns": index,
                "fingerprint": f"f{index}", "episode": episode, "season": 4,
                "episode_kind": "tv", "media_info": {"duration": 1440.0},
            },
        )
    service = new_media_test_service()
    service.repository = repository
    ab_item = {
        "id": 6,
        "title": "Slime IV",
        "season": 4,
        "installment_kind": "tv",
        "bangumi_tv": {"subject_id": 515594, "subject": {"id": 515594}},
        "episode_statuses": [{"episode": number, "status": "missing"} for number in range(73, 97)],
        "local": {"paths": [], "files": []},
    }

    merged = service.enrich_catalog({"items": [ab_item]})
    statuses = merged["items"][0]["episode_statuses"]
    numbers = [row["episode"] for row in statuses]

    assert len(numbers) == 24
    assert 12 not in numbers and 21 not in numbers
    by_number = {int(row["episode"]): row for row in statuses}
    assert by_number[84]["status"] == "complete"
    assert by_number[93]["status"] == "complete"
    assert by_number[74]["status"] == "missing"
    merged_item = merged["items"][0]
    mapped_files = {row["name"]: row["episode"] for row in merged_item["local"]["files"]}
    assert mapped_files["Tensei Slime 4th Season S04E12.mkv"] == 84
    assert mapped_files["[Group] Tensei Slime 4th Season - 21(93) [1080p].mkv"] == 93
    assert merged_item["summary"]["landed_count"] == 3

    # An unresolved partial download range is not the start of a season.
    ab_item["numbering"] = {"global": True}
    ab_item["episode_statuses"] = [{"episode": number, "status": "missing"} for number in (78, 80, 83)]
    unresolved = service.enrich_catalog({"items": [ab_item]})["items"][0]
    assert next(row for row in unresolved["episode_statuses"] if row["episode"] == 78)["status"] == "missing"


def test_enrich_latest_episode_at_reflects_newest_local_file(tmp_path: Path) -> None:
    """目录富化为每个条目注入 latest_episode_at(本地最新一集 mtime, 秒):
    继续观看据此把「看完后来了新集」的番剧按更新时间顶前。空条目为 0。"""
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Slime", {"folder_name": "Slime", "title": "Slime", "season": 1})
    for index, (name, episode, mtime_ns) in enumerate([
        ("Slime - 01.mkv", 1.0, 1_000_000_000_000),
        ("Slime - 02.mkv", 2.0, 9_000_000_000_000),
    ]):
        repository.upsert_file(
            int(item["id"]),
            name,
            {
                "filename": name, "size": 100 + index, "mtime_ns": mtime_ns,
                "fingerprint": f"f{index}", "episode": episode, "season": 1,
                "episode_kind": "tv", "media_info": {"duration": 1440.0},
            },
        )
    service = new_media_test_service()
    service.repository = repository
    ab_item = {
        "id": 6,
        "title": "Slime",
        "season": 1,
        "installment_kind": "tv",
        "bangumi_tv": {"subject_id": 515594, "subject": {"id": 515594}},
        "episode_statuses": [{"episode": number, "status": "missing"} for number in (1, 2)],
        "local": {"paths": [], "files": []},
    }
    merged = service.enrich_catalog({"items": [ab_item]})
    rows = {row["title"]: row for row in merged["items"]}
    # 虚拟扫描行经 subject 匹配并入订阅行, 取并入后最新文件 mtime。
    assert rows["Slime"]["latest_episode_at"] == 9000.0
    assert len(rows) == 1
    empty = service.enrich_catalog({"items": [{"id": 9, "title": "空目录", "status": "ok"}]})["items"][0]
    assert empty["latest_episode_at"] == 0.0


def test_enrich_cached_reuses_revision_and_invalidates(tmp_path: Path) -> None:
    repository = repository_for(tmp_path)
    service = new_media_test_service()
    service.repository = repository
    payload = {"items": [], "ts": 1}

    first = service.enrich_cached(payload, ("ts-1", (0, 0, 0)))
    second = service.enrich_cached(payload, ("ts-1", (0, 0, 0)))
    assert second is not first and second == first  # 命中缓存: 深拷贝相等但不同对象

    third = service.enrich_cached({"items": [], "ts": 2}, ("ts-2", (0, 0, 0)))
    assert third["ts"] == 2 and first["ts"] == 1  # 版本变化确实重新富化


def test_state_repository_media_revision_is_monotone(tmp_path: Path) -> None:
    media_repository = repository_for(tmp_path)
    repository = media_repository.state
    before = repository.media_revision()
    root = media_repository.migrate_legacy_root(str(tmp_path / "library"), "/downloads")
    item = media_repository.upsert_item(int(root["id"]), "Show", {"folder_name": "Show", "title": "Show", "season": 1})
    media_repository.upsert_file(
        int(item["id"]),
        "Show S01E01.mkv",
        {"filename": "Show S01E01.mkv", "size": 1, "mtime_ns": 5, "fingerprint": "f1", "episode": 1, "season": 1, "episode_kind": "tv"},
    )
    after = repository.media_revision()
    assert after > before


def test_replace_candidates_dedupes_batch_and_respects_prior_decisions(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Show", {"folder_name": "Show", "title": "Show"})
    item_id = int(item["id"])

    duplicated = [
        {"provider": "bangumi", "provider_id": "3325", "title": "出包王女 OVA", "score": 0.83, "payload": {"id": 3325}},
        {"provider": "bangumi", "provider_id": "3325", "title": "出包王女 OVA", "score": 0.7, "payload": {"id": 3325}},
        {"provider": "tmdb", "provider_id": "99", "title": "Fallback", "score": 0.5, "payload": {}},
    ]
    rows = repository.replace_candidates(item_id, duplicated)
    assert [(row["provider"], row["provider_id"]) for row in rows] == [("bangumi", "3325"), ("tmdb", "99")]

    approved = repository.replace_candidates(item_id, duplicated)[0]
    with repository.state.session() as db, db.begin():
        db.execute(text("update scrape_candidates set state = 'approved' where id = :id"), {"id": approved["id"]})

    refreshed = repository.replace_candidates(item_id, duplicated)
    keys = [(row["provider"], row["provider_id"]) for row in refreshed]
    assert ("bangumi", "3325") not in keys, "an approved decision must not be resurrected as pending"
    assert ("tmdb", "99") in keys
    with repository.state.session() as db:
        states = db.execute(
            text("select provider_id, state from scrape_candidates where item_id = :item_id and provider = 'bangumi'"),
            {"item_id": item_id},
        ).all()
        assert states == [("3325", "approved")]


def test_replace_candidates_tolerates_resolved_history(tmp_path) -> None:
    """Re-scans re-find the same provider candidates; after a user resolves one
    (accepted/rejected), the next replace must not violate the unique
    (item, provider, provider_id) key - it replaces the history row."""
    from ab_monitor.repositories.media import MediaRepository
    from ab_monitor.repositories.state import StateRepository

    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    repo = MediaRepository(state)
    root = repo.create_root({"name": "r", "host_path": "/data/m"})
    item = repo.upsert_item(root["id"], "Show", {"folder_name": "Show", "title": "Show"})

    first = repo.replace_candidates(item["id"], [
        {"provider": "bangumi", "provider_id": "42", "title": "Show", "score": 0.9},
    ])
    assert len(first) == 1
    repo.resolve_review(first[0]["id"])  # admin accepts it -> state=accepted

    # Next scan re-finds the same candidate; it must be skipped silently
    # (prior decision stands, IntegrityError impossible) instead of failing
    # the whole media scan job.
    second = repo.replace_candidates(item["id"], [
        {"provider": "bangumi", "provider_id": "42", "title": "Show", "score": 0.9},
    ])
    assert second == []


def test_franchise_folder_name_normalizes_release_variants() -> None:
    """同一部作品的目录名变体必须归一到同一 franchise: 年份后缀、【】标记、
    ~副标题~、剧场版/电影版本词都会造成一剧多卡(生产实测 11 组)。"""
    from ab_monitor.services.media_library import franchise_folder_name

    assert franchise_folder_name("约会大作战 第二季/Season 1") == "约会大作战"
    assert franchise_folder_name("茉莉花酱的好感度正在崩坏 (2026)/Season 1") == "茉莉花酱的好感度正在崩坏"
    assert franchise_folder_name("无职转生 ~到了异世界就拿出真本事~/Season 3") == "无职转生"
    assert franchise_folder_name("【剧场版】暗杀教室 大家的时间/Season 1") == "暗杀教室 大家的时间"
    assert franchise_folder_name("擅长捉弄的高木同学电影/Season 1") == "擅长捉弄的高木同学"
    assert franchise_folder_name("[SAIO-Raws] Gin no Saji [BD 1920x1080 HEVC-10bit OPUS]") == "Gin no Saji"
    # 无括号年份是作品版本身份(凉宫 2006 vs 2009), 保留不剥。
    assert franchise_folder_name("凉宫春日的忧郁2006【14集】") == "凉宫春日的忧郁2006"
    # 太短的标题不去版本词, 避免误伤(电影少女)。
    assert franchise_folder_name("电影少女/Season 1") == "电影少女"


def test_enrich_gives_franchise_key_to_non_tv_installments(tmp_path: Path) -> None:
    """同目录下的 OVA/剧场版/Specials 与 tv 主系列共享 franchise key,
    不再各自成卡(灰色的果实 Specials、路人女主剧场版曾单独一卡)。"""
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(int(root["id"]), "Grisaia", {"folder_name": "Grisaia", "title": "Grisaia", "season": 1})
    for index, (name, episode, kind) in enumerate([
        ("Grisaia - 01.mkv", 1.0, "tv"),
        ("Grisaia Special 1.mkv", 1.0, "sp"),
    ]):
        repository.upsert_file(
            int(item["id"]), name,
            {"filename": name, "size": 100 + index, "mtime_ns": index, "fingerprint": f"f{index}",
             "episode": episode, "season": 1, "episode_kind": kind, "media_info": {"duration": 1440.0}},
        )
    service = new_media_test_service()
    service.repository = repository
    enriched = service.enrich_catalog({"items": []})
    keys = {row.get("series_key") for row in enriched["items"]}
    assert len(keys) == 1
    assert next(iter(keys)).startswith("series-")


def test_enrich_merges_same_subject_across_folder_variants(tmp_path: Path) -> None:
    """两个目录名完全不同但 bangumi subject 相同的条目是同一部作品
    (银之匙 vs Gin no Saji), subject 亲和是决定性合并证据, 不依赖 LLM。"""
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    first = repository.upsert_item(int(root["id"]), "Gin no Saji", {
        "folder_name": "[SAIO-Raws] Gin no Saji [BD]", "title": "银之匙 Silver Spoon",
        "season": 1, "bangumi_subject_id": 59664,
    })
    second = repository.upsert_item(int(root["id"]), "Silver Spoon", {
        "folder_name": "Silver Spoon (2013)", "title": "银之匙 Silver Spoon",
        "season": 1, "bangumi_subject_id": 59664,
    })
    for item_id, name in ((first["id"], "Gin no Saji - 01.mkv"), (second["id"], "Silver Spoon - 01.mkv")):
        repository.upsert_file(
            int(item_id), name,
            {"filename": name, "size": 100, "mtime_ns": 1, "fingerprint": name,
             "episode": 1.0, "season": 1, "episode_kind": "tv", "media_info": {"duration": 1440.0}},
        )
    service = new_media_test_service()
    service.repository = repository
    enriched = service.enrich_catalog({"items": []})
    keys = {row.get("series_key") for row in enriched["items"]}
    assert len(keys) == 1


def test_enrich_merges_colon_named_sequel_without_llm(tmp_path: Path) -> None:
    """「伪恋:」式冒号结尾续篇与主篇(不同 subject、S1、不同 franchise 目录)
    经同名规则直接合并, 不依赖 LLM 评审。"""
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    first = repository.upsert_item(int(root["id"]), "Nisekoi", {
        "folder_name": "[Kamigami] Nisekoi", "title": "伪恋",
        "season": 1, "bangumi_subject_id": 74628,
    })
    second = repository.upsert_item(int(root["id"]), "Nisekoi Sequel", {
        "folder_name": "quark", "title": "伪恋：",
        "season": 1, "bangumi_subject_id": 114758,
    })
    for item_id, name in ((first["id"], "Nisekoi - 01.mkv"), (second["id"], "Nisekoi Sequel - 01.mkv")):
        repository.upsert_file(
            int(item_id), name,
            {"filename": name, "size": 100, "mtime_ns": 1, "fingerprint": name,
             "episode": 1.0, "season": 1, "episode_kind": "tv", "media_info": {"duration": 1440.0}},
        )
    service = new_media_test_service()
    service.repository = repository
    enriched = service.enrich_catalog({"items": []})
    keys = {row.get("series_key") for row in enriched["items"]}
    assert len(keys) == 1


def test_waiting_input_series_review_retries_after_manual_retry_delay(tmp_path: Path) -> None:
    """AI 瞬时失败转人工(waiting_input)的卡不能永久固化: 冷却过期后由
    maintenance 自动重排 AI 重试(2026-10-13 生产实锤: lovelive 卡 9/29
    因「AI response is empty」挂人工后两周无人再管)。"""
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    service, jobs_store = _series_service(repository, ai_available=True)
    items = [
        {"id": 40, "title": "lovelivesuperstar", "season": 1, "installment_kind": "tv", "series_key": "series-a", "series_title": "lovelivesuperstar", "local": {"paths": [], "files": []}},
        {"id": 41, "title": "lovelivetheschoolidolmovie", "season": 1, "installment_kind": "tv", "series_key": "series-b", "series_title": "lovelivetheschoolidolmovie", "local": {"paths": [], "files": []}},
    ]

    service.enrich_catalog({"items": [dict(row) for row in items]})
    job_id = next(job["id"] for job in jobs_store.values() if job.get("type") == "series_review")

    # AI 瞬时失败 → 转人工(waiting_input)并写 30 分钟重试冷却。
    claim = service.jobs.execution.claim(job_id, "series_review")
    assert claim.ok
    service.jobs.execution.progress(
        job_id, token=claim.token, percent=100,
        message="AI 无法可靠判断，请手动确认这两部作品是否属于同一系列。",
        extra={"status": "waiting_input", "retry_not_before": time.time() - 1},
    )
    assert jobs_store[job_id]["status"] == "waiting_input"

    # 冷却已过期: maintenance 重排 queued 让 AI 再试(此前 waiting_input 永不重排),
    # 且重排递增计数、清除残留 error。
    service._series_review_synced_at = 0.0
    service.enrich_catalog({"items": [dict(row) for row in items]})
    assert jobs_store[job_id]["status"] == "queued"
    assert jobs_store[job_id]["series_review_retry_count"] == 1
    assert jobs_store[job_id]["message"].startswith("重试 AI 系列判断（第 1/3 次）")
    assert not jobs_store[job_id].get("error")

    # 冷却未过期时不重排。
    claim2 = service.jobs.execution.claim(job_id, "series_review")
    assert claim2.ok
    service.jobs.execution.progress(
        job_id, token=claim2.token, percent=100,
        message="AI 无法可靠判断，请手动确认这两部作品是否属于同一系列。",
        extra={"status": "waiting_input", "retry_not_before": time.time() + 1800},
    )
    service._series_review_synced_at = 0.0
    service.enrich_catalog({"items": [dict(row) for row in items]})
    assert jobs_store[job_id]["status"] == "waiting_input"

    # 重试计数达到上限后不再重排(防「重排→占槽→僵尸过期→再重排」无限循环)。
    claim3 = claim2  # 复用上一步的有效 token(waiting_input 不再重新 claim)
    assert claim2.ok
    service.jobs.execution.progress(job_id, token=claim3.token, percent=100,
                                    message="AI 无法可靠判断，请手动确认这两部作品是否属于同一系列。",
                                    extra={"status": "waiting_input", "retry_not_before": time.time() - 1,
                                           "series_review_retry_count": 3})
    service._series_review_synced_at = 0.0
    service.enrich_catalog({"items": [dict(row) for row in items]})
    assert jobs_store[job_id]["status"] == "waiting_input"

    # 转人工分支自身必须写重试冷却(生产实锤: 旧代码不写, 卡片永久固化)。
    service2, jobs_store2 = _series_service(repository_for(tmp_path / "b"), ai_available=True)
    items2 = [
        {"id": 50, "title": "bangdream", "season": 1, "installment_kind": "tv", "series_key": "series-d", "series_title": "bangdream", "local": {"paths": [], "files": []}},
        {"id": 51, "title": "bangdream少女乐团派对5周年纪念动画circlethanksparty", "season": 1, "installment_kind": "tv", "series_key": "series-e", "series_title": "bangdream少女乐团派对5周年纪念动画circlethanksparty", "local": {"paths": [], "files": []}},
    ]
    service2.enrich_catalog({"items": [dict(row) for row in items2]})
    job2_id = next(job["id"] for job in jobs_store2.values() if job.get("type") == "series_review")
    service2.run_series_review_job(job2_id)
    row = jobs_store2[job2_id]
    assert row["status"] == "waiting_input"
    assert float(row.get("retry_not_before") or 0) > time.time(), "转人工必须写重试冷却"


def test_failed_series_review_at_retry_cap_goes_manual_not_reset(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    service, jobs_store = _series_service(repository, ai_available=True)
    items = [
        {"id": 60, "title": "capseriesone", "season": 1, "installment_kind": "tv", "series_key": "series-c1", "series_title": "capseriesone", "local": {"paths": [], "files": []}},
        {"id": 61, "title": "capseriesonetwo", "season": 1, "installment_kind": "tv", "series_key": "series-c2", "series_title": "capseriesonetwo", "local": {"paths": [], "files": []}},
    ]
    service.enrich_catalog({"items": [dict(row) for row in items]})
    job_id = next(job["id"] for job in jobs_store.values() if job.get("type") == "series_review")
    claim = service.jobs.execution.claim(job_id, "series_review")
    assert claim.ok
    service.jobs.execution.fail(
        job_id, token=claim.token, error="AI failed",
        extra={"series_review_retry_count": 3, "retry_not_before": time.time() - 1},
    )
    assert jobs_store[job_id]["status"] == "failed"

    service._series_review_synced_at = 0.0
    service.enrich_catalog({"items": [dict(row) for row in items]})
    row = jobs_store[job_id]
    assert row["status"] == "waiting_input"
    assert row["series_review_retry_count"] == 3
    assert float(row.get("retry_not_before") or 0) > time.time()

    service._series_review_synced_at = 0.0
    service.enrich_catalog({"items": [dict(row) for row in items]})
    assert jobs_store[job_id]["status"] == "waiting_input"
    assert jobs_store[job_id]["series_review_retry_count"] == 3


def test_clean_media_folder_title_strips_single_leading_group_tag() -> None:
    """网盘取回目录常是 "[VCB-Studio] Title" 裸前缀: 此前残留成
    "VCB-Studio] Title"(只 strip 掉了开头的 [), 刮削搜索 0 命中。
    兜底只在前导标签是唯一标签(剩余不含方括号)时剥, 多层标签保持原规则。"""
    from ab_monitor.services.media_library import clean_media_folder_title

    assert clean_media_folder_title("[VCB-Studio] Sora no Otoshimono") == "Sora no Otoshimono"
    assert clean_media_folder_title("[Airota][某番][BDRip 1080p][CHT]") == "某番"
    # 多层标签(组名规则已处理)行为不变: 不会把真标题所在的中间层剥错。
    # 2026-10-16 起括号残渣回退会取 CJK 最多的括号段, 比旧的部分剥层更干净。
    assert clean_media_folder_title("[诸神字幕组][某番][01-12][1080P]") == "某番"
    # 普通标题不受影响。
    assert clean_media_folder_title("约会大作战") == "约会大作战"


def test_movie_platform_subject_corrects_tv_scan_kind() -> None:
    """生产回归(2026-10-24): 你好世界 目录名无剧场版标记, 命中的 subject
    platform=剧场版, 条目必须修正为 movie, 否则片库按 TV 集数要求电影。"""
    class Bgm:
        def subject(self, subject_id, **kwargs):
            return {"id": subject_id, "name": "HELLO WORLD", "name_cn": "你好 世界",
                    "date": "2019-09-20", "platform": "剧场版", "eps": 1}

        def episodes(self, subject_id, **kwargs):
            return []

    service = new_media_test_service()
    service.runtime = inject_media_test_ports(
        SimpleNamespace(monitor=SimpleNamespace(bgm=Bgm(), cache=MemoryCache()))
    )
    item = {"id": 1, "title": "你好世界", "season": 1, "installment_kind": "tv", "root_id": 1}
    metadata = service._metadata_from_candidate(
        {"provider": "bangumi", "provider_id": 269090, "title": "你好 世界", "payload": {}}, item
    )
    assert metadata["installment_kind"] == "movie"
    assert metadata["bangumi_subject_id"] == 269090


def test_folder_sp_marker_corrects_kind_on_scrape() -> None:
    """目录显式 SP 时重刮必须把条目类型纠正为特别篇。"""
    class Bgm:
        def subject(self, subject_id, **kwargs):
            return {"id": subject_id, "name": "異世界でチート能力を手にした俺は", "name_cn": "在异世界获得超强能力的我",
                    "date": "2023-04-06", "platform": "TV", "eps": 13}
        def episodes(self, subject_id, **kwargs):
            return []

    service = new_media_test_service()
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=SimpleNamespace(bgm=Bgm(), cache=MemoryCache())))
    item = {"id": 2, "title": "在异世界获得超强能力的我 SP", "season": 1, "installment_kind": "tv", "root_id": 1}
    metadata = service._metadata_from_candidate(
        {"provider": "bangumi", "provider_id": 397025, "title": "在异世界获得超强能力的我", "payload": {}}, item
    )
    assert metadata["installment_kind"] == "sp"


def test_tv_platform_subject_corrects_stale_movie_kind() -> None:
    """命中 TV 平台条目时, 存量误存的 movie 类型应纠回 tv。"""
    class Bgm:
        def subject(self, subject_id, **kwargs):
            return {"id": subject_id, "name": "チェンソーマン", "name_cn": "链锯人",
                    "date": "2022-10-12", "platform": "TV", "eps": 12}
        def episodes(self, subject_id, **kwargs):
            return []

    service = new_media_test_service()
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=SimpleNamespace(bgm=Bgm(), cache=MemoryCache())))
    item = {"id": 3, "title": "链锯人", "season": 1, "installment_kind": "movie", "root_id": 1}
    metadata = service._metadata_from_candidate(
        {"provider": "bangumi", "provider_id": 321885, "title": "链锯人", "payload": {}}, item
    )
    assert metadata["installment_kind"] == "tv"


def test_single_episode_movie_without_episode_rows_counts_officially_completed() -> None:
    """剧场版 Bangumi 条目通常无分集行: eps=1 + 放送日已过 = 官方完结。

    不能套 TV 的分集行数判定——天降之物 剧场版(12576) 因此永判「放送中」,
    把合并系列卡的 official_completed AND 聚合拖成「等待更新」。
    """
    class Bgm:
        def subject(self, subject_id, **kwargs):
            return {"id": subject_id, "name": "そらのおとしもの劇場版", "name_cn": "天降之物 计时的悲伤女神",
                    "date": "2011-11-25", "platform": "剧场版", "eps": 1}
        def episodes(self, subject_id, **kwargs):
            return []

    service = new_media_test_service()
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=SimpleNamespace(bgm=Bgm(), cache=MemoryCache())))
    item = {"id": 4, "title": "天降之物 计时的悲伤女神", "season": 1, "installment_kind": "movie", "root_id": 1}
    metadata = service._metadata_from_candidate(
        {"provider": "bangumi", "provider_id": 12576, "title": "天降之物 计时的悲伤女神", "payload": {}}, item
    )
    assert metadata["metadata"]["official_completed"] is True


def test_rescrape_all_enqueues_deduped_background_job(tmp_path: Path) -> None:
    """「全部重新刮削」= 后台任务(不做文件扫描), 同根并发请求去重。"""
    from job_domain_test_support import build_job_service

    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    service = new_media_test_service()
    service.repository = repository
    service.runtime = inject_media_test_ports(SimpleNamespace(jobs=build_job_service()))
    first = service.enqueue_scan(
        [int(root["id"])], full=False, owner=None, system_task=True, rescrape_only=True
    )
    assert first["title"] == "全部重新刮削媒体元数据"
    again = service.enqueue_scan(
        [int(root["id"])], full=False, owner=None, system_task=True, rescrape_only=True
    )
    assert again["id"] == first["id"]


def test_post_fetch_scan_queues_followup_when_scan_active(tmp_path: Path) -> None:
    """取回完成时若已有扫描在跑, 必须排一个跟随扫描, 不能直接复用它。"""
    from job_domain_test_support import build_job_service

    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    service = new_media_test_service()
    service.repository = repository
    service.runtime = inject_media_test_ports(SimpleNamespace(jobs=build_job_service()))
    first = service.enqueue_scan([int(root["id"])], full=False, owner=None, system_task=True)
    assert service.jobs.execution.claim(first["id"], "media_scan").ok
    followup = service.enqueue_scan(
        [int(root["id"])], full=False, owner=None, system_task=True, queue_after_active=True)
    assert followup["id"] != first["id"]
    assert followup["status"] == "queued"


def test_rescrape_all_job_forces_every_item_without_file_scan(tmp_path: Path) -> None:
    from job_domain_test_support import build_job_service

    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    item = repository.upsert_item(
        int(root["id"]), "Show", {"folder_name": "Show", "title": "Show", "season": 1, "installment_kind": "tv"}
    )
    service = new_media_test_service()
    service.repository = repository
    service.runtime = inject_media_test_ports(SimpleNamespace(jobs=build_job_service()))
    calls: list[tuple[int, bool]] = []
    service.scrape_item = lambda item_id, force=False: calls.append((int(item_id), bool(force)))
    job = service.enqueue_scan(
        [int(root["id"])], full=False, owner=None, system_task=True, rescrape_only=True
    )
    service.run_scan_job(job["id"])
    assert calls == [(int(item["id"]), True)]


def test_rescrape_keeps_manual_title_year_and_cover() -> None:
    """重刮(含全部重新刮削)必须保留人工改写的标题/原名/年份/封面。"""
    from ab_monitor.services.media_library import MediaLibraryService

    item = {"metadata": {
        "manual": {"title": "手写标题", "original_title": "Manual Original", "year": 2025, "cover": "cover.png"},
        "provider_hints": {"bangumi_subject_id": 42},
    }}
    metadata = MediaLibraryService._apply_manual_overrides({"title": "Provider", "metadata": {"summary": "x"}}, item)
    assert metadata["title"] == "手写标题"
    assert metadata["original_title"] == "Manual Original"
    assert metadata["year"] == 2025
    assert metadata["metadata"]["manual"]["cover"] == "cover.png"
    assert metadata["metadata"]["provider_hints"] == {"bangumi_subject_id": 42}
    assert metadata["metadata"]["summary"] == "x"


def _scan_fixture(tmp_path: Path) -> tuple[Any, MediaRepository, dict[str, Any], Path]:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    service = new_media_test_service()
    service.repository = repository
    service.scan_mounts = lambda: [{"path": str(tmp_path.resolve()), "filesystem": "test", "source": "test"}]
    service.scrape_item = lambda *_args, **_kwargs: None
    service.sync_review_jobs = lambda: None
    return service, repository, root, root_dir


def test_scan_does_not_count_an_unreadable_subtree_as_missing(tmp_path: Path, monkeypatch: Any) -> None:
    service, repository, root, root_dir = _scan_fixture(tmp_path)
    show = root_dir / "Show"
    show.mkdir()
    (show / "Show E01.mkv").write_bytes(b"media")
    service.scan_root(root["id"])
    item = repository.list_items()[0]
    scanner = os.scandir

    def denied(path: Any) -> Any:
        if path == str(show.resolve()):
            raise PermissionError("subtree unavailable")
        return scanner(path)

    monkeypatch.setattr("os.scandir", denied)
    for _ in range(2):
        with pytest.raises(PermissionError, match="subtree unavailable"):
            service.scan_root(root["id"])
    assert repository.files_for_item(item["id"])[0]["missing_scans"] == 0
    assert repository.get_root(root["id"])["status"] == "offline"  # type: ignore[index]


def test_unmounted_managed_smb_does_not_count_existing_items_as_missing(tmp_path: Path) -> None:
    service, repository, root, root_dir = _scan_fixture(tmp_path)
    repository.patch_root(root["id"], {"mount_type": "smb"})
    mounts = [{"path": str(root_dir.resolve()), "filesystem": "cifs", "source": "//nas/library"}]
    service.scan_mounts = lambda: mounts
    (root_dir / "Show E01.mkv").write_bytes(b"media")
    service.scan_root(root["id"])
    item = repository.list_items()[0]
    mounts[:] = [{"path": str(tmp_path.resolve()), "filesystem": "test", "source": "test"}]
    (root_dir / "Show E01.mkv").unlink()
    for _ in range(2):
        with pytest.raises(OSError, match="SMB"):
            service.scan_root(root["id"])
    assert repository.files_for_item(item["id"])[0]["missing_scans"] == 0


def test_root_scan_only_indexes_regular_files_owned_by_the_root(tmp_path: Path) -> None:
    service, repository, root, root_dir = _scan_fixture(tmp_path)
    external = tmp_path / "External.mkv"
    external.write_bytes(b"outside")
    (root_dir / "Show E01.mkv").write_bytes(b"inside")
    (root_dir / "Show E02.mkv").symlink_to(external)
    os.mkfifo(root_dir / "Show E03.mkv")
    result = service.scan_root(root["id"])
    assert result["files"] == 1
    item = repository.list_items()[0]
    assert [file["filename"] for file in repository.files_for_item(item["id"])] == ["Show E01.mkv"]


def test_replaced_root_is_not_reconciled_as_an_empty_scan(tmp_path: Path, monkeypatch: Any) -> None:
    from ab_monitor.catalog.root_scan import discover_videos

    service, repository, root, root_dir = _scan_fixture(tmp_path)
    (root_dir / "Show E01.mkv").write_bytes(b"media")
    service.scan_root(root["id"])
    item = repository.list_items()[0]

    def storage_changes(*args: Any, **kwargs: Any) -> list[Path]:
        found = discover_videos(*args, **kwargs)
        root_dir.rename(tmp_path / "offline-mount")
        root_dir.mkdir()
        return found

    monkeypatch.setattr("ab_monitor.services.media_library.discover_videos", storage_changes)
    with pytest.raises(OSError, match="媒体挂载已变更"):
        service.scan_root(root["id"])
    assert repository.files_for_item(item["id"])[0]["missing_scans"] == 0


def test_successful_empty_root_scan_still_reconciles_removals(tmp_path: Path) -> None:
    service, repository, root, root_dir = _scan_fixture(tmp_path)
    file = root_dir / "Show E01.mkv"
    file.write_bytes(b"media")
    service.scan_root(root["id"])
    item = repository.list_items()[0]
    file.unlink()
    for _ in range(2):
        assert service.scan_root(root["id"])["files"] == 0
    assert repository.files_for_item(item["id"]) == []


def test_scan_does_not_reconcile_rows_after_root_configuration_changes(tmp_path: Path) -> None:
    service, repository, root, root_dir = _scan_fixture(tmp_path)
    (root_dir / "Show E01.mkv").write_bytes(b"media")
    missing = root_dir / "Show E02.mkv"
    missing.write_bytes(b"media")
    service.scan_root(root["id"])
    item = repository.list_items()[0]
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    missing.unlink()

    def repoint(*_args: Any, **_kwargs: Any) -> None:
        repository.patch_root(root["id"], {"host_path": str(replacement)})

    service.scrape_item = repoint
    with pytest.raises(OSError, match="扫描期间媒体目录配置已变更"):
        service.scan_root(root["id"])
    latest_root = repository.get_root(root["id"])
    assert latest_root and latest_root["host_path"] == str(replacement)
    assert latest_root["status"] == "pending"
    rows = repository.files_for_item(item["id"], available_only=False)
    assert len(rows) == 2
    assert all(not row["available"] and row["missing_scans"] == 0 for row in rows)


def test_scan_reprobes_same_path_size_and_mtime_after_repointing_root(tmp_path: Path) -> None:
    service, repository, root, root_dir = _scan_fixture(tmp_path)
    video = root_dir / "Show E01.mkv"
    video.write_bytes(b"old")
    service.runtime.media_catalog = replace(service.capabilities, video_metadata=lambda _path: {"duration": 10})
    service.scan_root(root["id"])
    item = repository.list_items()[0]
    before = repository.files_for_item(item["id"])[0]
    assert before["media_info"] == {"duration": 10}

    repository.patch_root(root["id"], {"name": "renamed"})
    assert repository.files_for_item(item["id"]) == [before]

    replacement_root = tmp_path / "replacement"
    replacement_root.mkdir()
    replacement = replacement_root / video.name
    replacement.write_bytes(b"new")
    stat = video.stat()
    os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    repository.patch_root(root["id"], {"host_path": str(replacement_root)})
    assert repository.files_for_item(item["id"]) == []

    service.runtime.media_catalog = replace(service.capabilities, video_metadata=lambda _path: {"duration": 20})
    service.scan_root(root["id"])
    observed = repository.files_for_item(item["id"])[0]
    assert observed["id"] == before["id"]
    assert observed["media_info"] == {"duration": 20}


def test_delete_primary_reports_previous_role_and_preserves_media(tmp_path: Path) -> None:
    first_dir, second_dir = tmp_path / "first", tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    media = first_dir / "Episode 1.mkv"
    media.write_bytes(b"fixture")
    repository = repository_for(tmp_path)
    first = repository.create_root(root_values(first_dir, name="first", primary=True))
    second = repository.create_root({**root_values(second_dir, name="second"), "downloader_path": "/archive"})

    removed = repository.delete_root(first["id"], second["id"])

    assert media.read_bytes() == b"fixture"
    assert removed["is_primary"] is True
    assert [(root["id"], root["is_primary"]) for root in repository.list_roots()] == [(second["id"], True)]


def test_media_enrichment_preserves_shared_folder_as_an_independent_source(tmp_path: Path) -> None:
    root_dir = tmp_path / "library"
    root_dir.mkdir()
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(root_dir), "/downloads")
    media = repository.upsert_item(
        int(root["id"]), "Shared", {"folder_name": "Shared", "title": "Shared", "season": 1},
    )
    repository.upsert_file(
        int(media["id"]), "Local - 01.mkv",
        {"filename": "Local - 01.mkv", "size": 3_000_000, "mtime_ns": 1, "fingerprint": "local",
         "episode": 1, "season": 1, "episode_kind": "tv"},
    )
    service = new_media_test_service()
    service.repository = repository
    service._sync_series_review_jobs_throttled = lambda _: None

    def provider(identifier, directory="Shared"):
        path = str(root_dir / directory)
        return {
            "id": identifier, "title": f"Provider {identifier}", "season": 1, "installment_kind": "tv",
            "bangumi_tv": {},
            "local": {"paths": [path], "path": path, "files": []},
        }

    result = service.enrich_catalog({"items": [provider(8), provider(9)]})
    items = {item["id"]: item for item in result["items"]}
    assert items[8]["local"]["files"] == items[9]["local"]["files"] == []
    [scanned] = [item for identifier, item in items.items() if identifier not in {8, 9}]
    assert [row["name"] for row in scanned["local"]["files"]] == ["Local - 01.mkv"]

    first = service.enrich_cached({"items": [provider(8), provider(9, "Other")]}, (1000.0, 1))
    assert next(item for item in first["items"] if item["id"] == 8)["local"]["files"]
    cached = service.enrich_cached({"items": [provider(8), provider(9)]}, (1001.0, 1))
    assert cached == result


def _projection_file(identifier: int, name: str, *, episode: float | None, kind: str,
                     relative: str | None = None, duration: float = 1400.0) -> dict[str, Any]:
    return {
        "id": identifier, "filename": name, "relative_path": relative or name, "size": 10,
        "mtime_ns": identifier, "episode": episode, "episode_kind": kind,
        "media_info": {"codec_name": "h264", "duration": duration},
    }


def _projection_item(*, kind: str = "tv", eps: int = 1, season: int = 1) -> dict[str, Any]:
    return {
        "id": 11, "root_id": 1, "library_key": "lib", "relative_path": "Show", "folder_name": "Show",
        "title": "Show", "original_title": "Show", "season": season, "installment_kind": kind,
        "bangumi_subject_id": 3, "year": 2026, "scrape_state": "matched",
        "metadata": {"eps": eps, "episodes": []},
    }


def _projected(item: dict[str, Any], files: list[dict[str, Any]]) -> dict[str, Any]:
    from ab_monitor.catalog.media_projection import MediaCatalogProjection

    projection = MediaCatalogProjection(SimpleNamespace(), lambda value: {}, lambda _pairs: None)
    return projection._virtual_item(item, files=files, root={"host_path": "/library", "name": "本地"})


def _presented_playable_files(virtual: dict[str, Any], number: float, kind: str = "tv") -> list[str]:
    """Playback resolves candidates by (episode, kind) and drops extras."""
    from ab_monitor.rules.folder_identity import is_extra_release

    return [
        row["name"]
        for row in virtual["local"]["files"]
        if row["completed"] and row["episode_kind"] == kind and float(row["episode"] or 0) == number
        and (kind == "sp" or not is_extra_release(str(row["name"])))
    ]


def test_scan_invented_special_stamp_does_not_hide_a_single_feature() -> None:
    """扫描按临时目录身份把无集号正片盖成 sp: 详情页必须按正片呈现并可播放。"""
    files = [
        _projection_file(1, "Some Movie 2026 1080p WEB-DL.mkv", episode=1.0, kind="sp", duration=8500.0),
        _projection_file(2, "Some Movie 2026 [CM01].mkv", episode=1.0, kind="sp", duration=20.0),
    ]
    virtual = _projected(_projection_item(kind="tv", eps=1), files)
    assert [(row["episode"], row["status"]) for row in virtual["episode_statuses"]] == [(1.0, "complete")]
    assert virtual["summary"]["landed_count"] == 1
    # 正片不再挂在特别篇下: 特别篇里只剩真正的特典文件。
    assert [row["name"] for row in virtual["local"]["files"] if row["episode_kind"] == "sp"] == [
        "Some Movie 2026 [CM01].mkv"
    ]
    # 呈现为 tv 的文件必须带 tv, 否则点开报「没有找到已完成落盘的视频文件」。
    assert _presented_playable_files(virtual, 1.0) == ["Some Movie 2026 1080p WEB-DL.mkv"]


def test_feature_named_with_episode_number_is_not_filed_under_specials() -> None:
    """文件名自己声明了本条目范围内的 tv 集号时, 扫描的临时推断不能压成特别篇。"""
    files = [
        _projection_file(1, "[G] Show - 02 [1080p].mkv", episode=2.0, kind="sp"),
        _projection_file(2, "[G] Show - 03 [1080p].mkv", episode=3.0, kind="sp"),
        _projection_file(3, "[G] Show - S01E07 [1080p].mkv", episode=7.0, kind="sp"),
    ]
    virtual = _projected(_projection_item(kind="tv", eps=12), files)
    assert [row["episode"] for row in virtual["episode_statuses"] if row["status"] == "complete"] == [2.0, 3.0, 7.0]
    assert virtual["special_episode_statuses"] == []
    for number in (2.0, 3.0, 7.0):
        assert _presented_playable_files(virtual, number)


def test_out_of_range_episode_number_stays_a_special() -> None:
    """电影被发布方命名成 S01E24 而条目只有 13 集: 越界集号既不冒充正片, 也不凭空造出 SP 24。"""
    files = [_projection_file(1, "Show The Final Act 2024 S01E24.mp4", episode=24.0, kind="sp")]
    virtual = _projected(_projection_item(kind="tv", eps=13), files)
    assert virtual["special_episode_statuses"] == []
    assert virtual["summary"]["landed_count"] == 0
    assert all(row["status"] != "complete" for row in virtual["episode_statuses"])


def test_special_evidence_keeps_specials_out_of_the_episode_grid() -> None:
    """真特别篇(名字/子目录)进 SP 标签, credit 映像不进剧集/SP, 05.5 还原为正片 5.5 且不撑破完成数。"""
    files = [
        _projection_file(1, "[G] Show [01][1080p].mkv", episode=1.0, kind="tv"),
        _projection_file(2, "[G] Show [SP01][1080p].mkv", episode=1.0, kind="sp"),
        _projection_file(3, "[G] Show OVA 02.mkv", episode=2.0, kind="sp"),
        _projection_file(4, "01.mkv", episode=1.0, kind="sp", relative="Specials/01.mkv"),
        _projection_file(5, "[G] Show [NCOP][1080p].mkv", episode=1.0, kind="sp"),
        _projection_file(6, "Show 05.5 [1080p].mp4", episode=1.0, kind="sp"),
    ]
    virtual = _projected(_projection_item(kind="tv", eps=12), files)
    assert [row["episode"] for row in virtual["special_episode_statuses"]] == [1.0, 2.0]
    assert [row["episode"] for row in virtual["episode_statuses"] if row["status"] == "complete"] == [1.0, 5.5]
    assert virtual["summary"]["landed_count"] == 1
    assert virtual["local"]["video_count"] == 6


def test_multi_episode_item_does_not_promote_an_unnumbered_file() -> None:
    """多集条目不补集号: 无集号也无特别篇证据的旧 sp 行既不谎报第 1 集已落盘, 也不凭空造 SP 1。"""
    files = [_projection_file(1, "Show Movie.mp4", episode=1.0, kind="sp")]
    virtual = _projected(_projection_item(kind="tv", eps=12), files)
    assert virtual["special_episode_statuses"] == []
    assert virtual["summary"]["landed_count"] == 0


def test_standalone_item_presents_its_own_files_as_playable_episodes() -> None:
    """剧场版/OVA 条目: 文件全部是本条目内容, 呈现与播放必须同 kind。"""
    files = [
        _projection_file(1, "Show The Movie [BDRip].mkv", episode=1.0, kind="sp", duration=7200.0),
        _projection_file(2, "Show The Movie [Menu].mkv", episode=1.0, kind="sp", duration=30.0),
    ]
    virtual = _projected(_projection_item(kind="movie", eps=1), files)
    assert [(row["episode"], row["status"]) for row in virtual["episode_statuses"]] == [(1.0, "complete")]
    assert virtual["special_episode_statuses"] == []
    assert _presented_playable_files(virtual, 1.0) == ["Show The Movie [BDRip].mkv"]


def test_standalone_item_without_numbered_files_promotes_its_feature() -> None:
    """剧场版条目的文件全无集号: 最长非特典文件补成第 1 集, 不再整页空白。"""
    files = [
        _projection_file(1, "Show The Movie [BDRip].mkv", episode=None, kind="tv", duration=7200.0),
        _projection_file(2, "Show The Movie [PV].mkv", episode=None, kind="tv", duration=90.0),
        _projection_file(3, "Show The Movie [SP].mkv", episode=None, kind="sp", duration=300.0),
    ]
    virtual = _projected(_projection_item(kind="movie", eps=1), files)
    assert [(row["episode"], row["status"]) for row in virtual["episode_statuses"]] == [(1.0, "complete")]
    assert _presented_playable_files(virtual, 1.0) == ["Show The Movie [BDRip].mkv"]


@pytest.mark.parametrize("replacement_mount", [False, True])
def test_external_mount_missing_before_scan_preserves_catalog(tmp_path, replacement_mount):
    service, repository, root, root_dir = _scan_fixture(tmp_path)
    mount = {"path": str(root_dir.resolve()), "filesystem": "nfs", "source": "nas:/media"}
    fallback = {"path": str(tmp_path.resolve()), "filesystem": "test", "source": "system"}
    service.scan_mounts = lambda: [fallback, mount]
    video = root_dir / "Show E01.mkv"
    video.write_bytes(b"video")
    service.scan_root(root["id"])
    item_id = repository.list_items()[0]["id"]

    # The old NAS is offline and leaves an empty mountpoint behind.
    video.rename(tmp_path / "preserved.mkv")
    after_restart = repository_for(tmp_path)
    service.repository = after_restart
    substituted = {**mount, "source": "nas:/other"}
    service.scan_mounts = lambda: [fallback, substituted] if replacement_mount else [fallback]
    for _ in range(2):
        with pytest.raises(OSError, match="媒体挂载"):
            service.scan_root(root["id"])
    assert after_restart.files_for_item(item_id)[0]["missing_scans"] == 0
    assert after_restart.get_root(root["id"])["status"] == "offline"

    # Returning to the same mount identity restores scanning.
    (tmp_path / "preserved.mkv").rename(video)
    service.scan_mounts = lambda: [fallback, mount]
    assert service.scan_root(root["id"])["files"] == 1
    assert after_restart.get_root(root["id"])["status"] == "online"


def test_old_scan_cannot_reconcile_after_a_new_scan_has_completed(tmp_path, monkeypatch):
    from ab_monitor.catalog.root_scan import discover_videos

    service, repository, root, root_dir = _scan_fixture(tmp_path)
    (root_dir / "Show E01.mkv").write_bytes(b"video")
    service.scan_root(root["id"])
    item_id = repository.list_items()[0]["id"]
    older_entered, release = threading.Event(), threading.Event()

    def discover(*args):
        if not older_entered.is_set():
            older_entered.set()
            assert release.wait(5)
            return []
        return discover_videos(*args)

    monkeypatch.setattr("ab_monitor.services.media_library.discover_videos", discover)
    with ThreadPoolExecutor(max_workers=1) as executor:
        stale = executor.submit(service.scan_root, root["id"])
        try:
            assert older_entered.wait(5)
            assert service.scan_root(root["id"])["files"] == 1
        finally:
            release.set()
        with pytest.raises(OSError, match="已有新扫描完成"):
            stale.result(timeout=5)
    assert repository.files_for_item(item_id)[0]["missing_scans"] == 0
    assert repository.get_root(root["id"])["status"] == "online"


def test_missing_reconciliation_ignores_newer_file_observations(tmp_path, monkeypatch):
    service, repository, root, root_dir = _scan_fixture(tmp_path)
    (root_dir / "Show E01.mkv").write_bytes(b"media")
    service.scan_root(root["id"])
    item = repository.list_items()[0]
    entry = repository.files_for_item(item["id"])[0]

    def discover(*_args):
        repository.upsert_item(root["id"], item["relative_path"], dict(item))
        repository.upsert_file(item["id"], entry["relative_path"], dict(entry))
        return []

    monkeypatch.setattr("ab_monitor.services.media_library.discover_videos", discover)
    assert service.scan_root(root["id"])["files"] == 0
    assert repository.get_item(item["id"])["missing_scans"] == 0
    assert repository.files_for_item(item["id"])[0]["missing_scans"] == 0


def test_old_database_learns_mount_identity_without_exposing_it_in_root_payload(tmp_path):
    service, repository, root, root_dir = _scan_fixture(tmp_path)
    with repository.state.engine.begin() as connection:
        connection.execute(text("ALTER TABLE media_roots DROP COLUMN scan_mount_key"))

    reopened = repository_for(tmp_path)
    reopened.state.initialize()
    service.repository = reopened
    assert reopened.root_scan_mount_key(root["id"]) == ""
    (root_dir / "Show E01.mkv").write_bytes(b"media")
    service.scan_root(root["id"])
    key = reopened.root_scan_mount_key(root["id"])
    assert len(key) == 64
    assert "scan_mount_key" not in reopened.get_root(root["id"])
    reopened.patch_root(root["id"], {"ignore_patterns": ["*.tmp"]})
    assert reopened.root_scan_mount_key(root["id"]) == key
    replacement = tmp_path / "new-root"
    replacement.mkdir()
    reopened.patch_root(root["id"], {"host_path": str(replacement)})
    assert reopened.root_scan_mount_key(root["id"]) == ""
    service.scan_root(root["id"])
    assert reopened.root_scan_mount_key(root["id"])
def test_root_scan_and_host_lookup_preserve_trailing_space_in_video_name(tmp_path: Path) -> None:
    from ab_monitor.rules.folder_identity import HARDSUB_VIDEO_MARKER

    service, repository, root, directory = _scan_fixture(tmp_path)
    video = directory / "Show E01.MKV "
    video.write_bytes(b"original media")
    (directory / f"{HARDSUB_VIDEO_MARKER}Show E02.mkv.part.mkv ").write_bytes(b"partial media")
    result = service.scan_root(root["id"])

    assert result["files"] == 1
    item = repository.list_items()[0]
    (row,) = repository.files_for_item(item["id"], include_path=True)
    assert row["filename"] == row["relative_path"] == video.name
    assert service.host_path_from_root_file(item, row) == video
