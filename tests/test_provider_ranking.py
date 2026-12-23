"""Exercise provider scoring through the search adapter and persistent review queue."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from ab_monitor.services.media_library import parse_folder_identity
from capability_test_support import inject_media_test_ports, new_media_test_service
from test_media_library import MemoryCache, repository_for


def test_bangumi_candidates_clean_folder_noise_filter_unrelated_and_rank_chinese_season(tmp_path: Path) -> None:
    class Bgm:
        def __init__(self) -> None:
            self.queries: list[str] = []

        def search_subject(self, query: str, force_refresh: bool = False) -> dict[str, Any]:
            del force_refresh
            self.queries.append(query)
            if query.startswith("小凉宫春日的忧郁"):
                return {"data": [
                    {"id": 1372, "name_cn": "小凉宫春日的忧郁", "name": "涼宮ハルヒちゃんの憂鬱", "date": "2009-02-14", "platform": "WEB"},
                    {"id": 2682, "name_cn": "EVA爆笑学园", "name": "ぷちえう゛ぁ", "date": "2007-03-20", "platform": "WEB"},
                ]}
            if query.startswith("关于我转生变成史莱姆这档事"):
                return {"data": [
                    {"id": 515594, "name_cn": "关于我转生变成史莱姆这档事 第四季", "name": "転生したらスライムだった件 第4期", "date": "2026-04-01", "platform": "TV"},
                    {"id": 407573, "name_cn": "关于我转生变成史莱姆这档事 第三季", "name": "転生したらスライムだった件 第3期", "date": "2024-04-01", "platform": "TV"},
                    {"id": 278031, "name_cn": "关于我转生变成史莱姆这档事 第二季", "name": "転生したらスライムだった件 第2期", "date": "2021-01-01", "platform": "TV"},
                ]}
            return {"data": []}

    bgm = Bgm()
    service = new_media_test_service()
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=SimpleNamespace(bgm=bgm, cache=MemoryCache())))

    ona = parse_folder_identity("【ONA】小凉宫春日的忧郁 全25话")
    ona_rows = service._bangumi_candidates(ona)
    assert [row["provider_id"] for row in ona_rows] == ["1372"]
    assert bgm.queries[0] == "小凉宫春日的忧郁"

    season_rows = service._bangumi_candidates({
        **parse_folder_identity("关于我转生变成史莱姆这档事"),
        "season": 4,
    })
    assert season_rows[0]["provider_id"] == "515594"
    assert season_rows[0]["score"] > season_rows[1]["score"]


def test_bangumi_candidates_keep_only_top_cross_script_romanized_result_for_review() -> None:
    class Bgm:
        @staticmethod
        def search_subject(_query: str, force_refresh: bool = False) -> dict[str, Any]:
            del force_refresh
            return {"data": [
                {"id": 23625, "name_cn": "银之匙", "name": "銀の匙 Silver Spoon", "date": "2013-07-12", "platform": "TV"},
                {"id": 99999, "name_cn": "完全无关", "name": "別作品", "date": "2013-01-01", "platform": "TV"},
            ]}

    service = new_media_test_service()
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=SimpleNamespace(bgm=Bgm(), cache=MemoryCache())))

    rows = service._bangumi_candidates({**parse_folder_identity("Gin no Saji"), "root_id": 1})

    assert [row["provider_id"] for row in rows] == ["23625"]
    # 无目录年份时保留有罗马音线索的跨文字搜索首位。
    assert rows[0]["score"] >= 0.88


@pytest.mark.parametrize(
    ("source", "year", "candidate", "platform"),
    [
        ("River Parade", 2025, "北极星", "WEB"),
        ("Ocean Waves", 2018, "Violet Garden", "TV"),
        ("North Express", None, "七月的星河", "TV"),
        ("Starlight", None, "", "WEB"),
        ("Go Xyz", None, "冬のDragon", "TV"),
    ],
)
def test_single_search_hit_needs_evidence_before_binding(
    tmp_path: Path, source: str, year: int | None, candidate: str, platform: str,
) -> None:
    repository = repository_for(tmp_path)
    library = tmp_path / "library"
    library.mkdir()
    root = repository.migrate_legacy_root(str(library), "/downloads")
    item = repository.upsert_item(int(root["id"]), source, {"folder_name": source, "title": source, "year": year})

    class Bgm:
        @staticmethod
        def search_subject(_query: str, **kwargs: Any) -> dict[str, Any]:
            return {"data": [
                {"id": 76, "name": candidate, "date": "2022-03-04", "platform": platform},
                {"id": 91, "name": "森林", "date": "2013-08-31", "platform": "OVA"},
            ]}

    monitor = SimpleNamespace(bgm=Bgm(), cache=MemoryCache())
    service = new_media_test_service()
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=monitor))
    service.repository = repository
    service.tmdb = cast(Any, SimpleNamespace(enabled=lambda: False))
    service._metadata_from_candidate = lambda *_: pytest.fail("unverified search result was accepted")  # type: ignore[method-assign]

    result = service.scrape_item(int(item["id"]))
    assert (result["title"], result["year"], result["scrape_state"]) == (source, year, "review")
    assert not result.get("bangumi_subject_id")
    assert result["match_confidence"] < 0.88
    assert repository.list_reviews()[0]["candidates"][0]["provider_id"] == "76"


def test_air_date_disagreement_preserves_strong_evidence_and_existing_bindings() -> None:
    class Bgm:
        @staticmethod
        def search_subject(query: str, **kwargs: Any) -> dict[str, Any]:
            return {"data": [{"id": 76, "name": "雪之歌", "date": "2022-03-04", "platform": "TV"}]}

    service = new_media_test_service()
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=SimpleNamespace(bgm=Bgm(), cache=MemoryCache())))
    for identity in ({"title": "雪之歌"}, {"title": "Chant", "bangumi_subject_id": 76}):
        rows = service._bangumi_candidates({**identity, "year": 2018, "season": 1, "installment_kind": "tv"})
        assert rows[0]["provider_id"] == "76"
        assert rows[0]["score"] >= 0.88


def test_bangumi_candidates_infer_unnumbered_sequel_order_and_exclude_oad() -> None:
    class Bgm:
        @staticmethod
        def search_subject(_query: str, force_refresh: bool = False) -> dict[str, Any]:
            del force_refresh
            return {"data": [
                {"id": 1, "name_cn": "恶魔高校 D×D", "name": "High School DxD", "date": "2012-01-01", "platform": "TV"},
                {"id": 2, "name_cn": "恶魔高校 D×D NEW", "name": "High School DxD NEW", "date": "2013-01-01", "platform": "TV"},
                {"id": 20, "name_cn": "恶魔高校 D×D OAD", "name": "High School DxD OAD", "date": "2014-01-01", "platform": "OVA"},
                {"id": 3, "name_cn": "恶魔高校 D×D BorN", "name": "High School DxD BorN", "date": "2015-01-01", "platform": "TV"},
                {"id": 4, "name_cn": "恶魔高校 D×D HERO", "name": "High School DxD HERO", "date": "2018-01-01", "platform": "TV"},
            ]}

    service = new_media_test_service()
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=SimpleNamespace(bgm=Bgm(), cache=MemoryCache())))

    rows = service._bangumi_candidates({**parse_folder_identity("恶魔高校"), "season": 3, "root_id": 1})

    assert rows[0]["provider_id"] == "3"
    assert next(row for row in rows if row["provider_id"] == "20")["score"] < rows[0]["score"]


def test_bangumi_candidates_keep_sequel_number_from_parent_folder(tmp_path: Path) -> None:
    """生产回归(2026-10-24): 赛博朋克:边缘行者 2/Season 1 被以 1.0 置信度自动
    匹配成 2022 第一季——扫描身份剥掉了尾部序号, 搜索又只查基名。父目录带裸
    序号时必须用完整名称搜索, 并让序号匹配的续作条目胜出。"""
    class Bgm:
        def __init__(self) -> None:
            self.queries: list[str] = []

        def search_subject(self, query: str, force_refresh: bool = False) -> dict[str, Any]:
            del force_refresh
            self.queries.append(query)
            if query.startswith("赛博朋克:边缘行者"):
                return {"data": [
                    {"id": 309311, "name_cn": "赛博朋克：边缘行者", "name": "Cyberpunk: Edgerunners", "date": "2022-09-13", "platform": "WEB"},
                    {"id": 513878, "name_cn": "赛博朋克：边缘行者 2", "name": "Cyberpunk: Edgerunners 2", "date": "2026-10-20", "platform": "WEB"},
                ]}
            return {"data": []}

    bgm = Bgm()
    service = new_media_test_service()
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=SimpleNamespace(bgm=bgm, cache=MemoryCache())))
    rows = service._bangumi_candidates({
        **parse_folder_identity("赛博朋克：边缘行者 2"),
        "relative_path": "赛博朋克：边缘行者 2/Season 1",
        "season": 2,
        "installment_kind": "tv",
    })
    assert "赛博朋克:边缘行者 2" in bgm.queries
    assert rows[0]["provider_id"] == "513878"


def test_arc_subtitle_folder_never_auto_accepts_base_series() -> None:
    """生产回归(2026-10-24): 「链锯人雷赛篇」曾以 0.9 自动匹配 TV《链锯人》。
    候选名只是目录名的前缀且后缀不是季号时必须压到自动线(0.88)以下交人工。"""
    class Bgm:
        def search_subject(self, query, force_refresh=False):
            return {"data": [
                {"id": 321885, "name_cn": "链锯人", "name": "チェンソーマン", "date": "2022-10-12", "platform": "TV"},
            ]}

    service = new_media_test_service()
    service.runtime = inject_media_test_ports(
        SimpleNamespace(monitor=SimpleNamespace(bgm=Bgm(), cache=MemoryCache()))
    )
    rows = service._bangumi_candidates({
        "title": "链锯人雷赛篇", "season": 1, "installment_kind": "tv", "relative_path": "链锯人雷赛篇",
    })
    assert rows and rows[0]["score"] < 0.88


def test_multi_season_collection_folder_is_never_auto_accepted() -> None:
    """合集目录(全系列/1-2季)不能自动挂到某一季 subject。"""
    class Bgm:
        def search_subject(self, query, force_refresh=False):
            return {"data": [
                {"id": 135275, "name_cn": "为美好的世界献上祝福！", "name": "この素晴らしい世界に祝福を！", "date": "2016-01-14", "platform": "TV"},
            ]}

    service = new_media_test_service()
    service.runtime = inject_media_test_ports(
        SimpleNamespace(monitor=SimpleNamespace(bgm=Bgm(), cache=MemoryCache()))
    )
    rows = service._bangumi_candidates({
        "title": "为美好的世界献上祝福! この素晴らしい世界に祝福を!:全系列",
        "season": 1, "installment_kind": "tv",
        "relative_path": "为美好的世界献上祝福！ この素晴らしい世界に祝福を！：全系列[2025]",
    })
    assert rows and rows[0]["score"] < 0.88
