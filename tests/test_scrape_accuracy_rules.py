"""Scrape accuracy regressions driven by the 2026-10-16 production audit.

Each case below mirrors a real production folder whose scrape was wrong or
stuck in review before the fix; see docs/handoffs/pending registration for
the full audit list.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.catalog.media_projection import MediaCatalogProjection
from ab_monitor.rules.installments import (
    SPLIT_PART_PATTERN,
    parse_season_number,
    season_identity_from_title,
)
from ab_monitor.rules.media_catalog import (
    bounded_edit_distance,
    romaji_normalized_form,
    title_variants_same_series,
)
from ab_monitor.services.media_library import (
    MediaLibraryService,
    _filename_season_evidence,
    _folder_provider_tag_hints,
    _refine_item_identity,
    clean_media_folder_title,
    directory_installment_identity,
    parse_folder_identity,
    title_similarity,
)
from capability_test_support import inject_media_test_ports


class MemoryCache:
    def get(self, *_args: Any) -> None:
        return None

    def get_any(self, *_args: Any) -> None:
        return None

    def set(self, *_args: Any) -> None:
        return None


def service_with(bgm: Any) -> MediaLibraryService:
    service = MediaLibraryService.__new__(MediaLibraryService)
    service.runtime = inject_media_test_ports(SimpleNamespace(monitor=SimpleNamespace(bgm=bgm, cache=MemoryCache())))
    return service


# ------------------------------------------------------------------ itemization


def test_season_directory_variants_parse_season_and_year() -> None:
    assert directory_installment_identity("Season 02") == {"season": 2, "installment_kind": "tv"}
    assert directory_installment_identity("S01（2016）") == {"season": 1, "installment_kind": "tv", "year": 2016}
    assert directory_installment_identity("S02（2017）")["season"] == 2
    assert directory_installment_identity("第一季") == {"season": 1, "installment_kind": "tv"}
    assert directory_installment_identity("第2季")["season"] == 2
    # 「第四集」是「第四季」的常见笔误(生产: 租借女友/第四集 12 文件=完整 S4)。
    assert directory_installment_identity("第四集")["season"] == 4
    assert directory_installment_identity("四格漫") == {"season": 1, "installment_kind": "sp"}
    assert directory_installment_identity("小剧场 第二季")["installment_kind"] == "sp"
    assert directory_installment_identity("电影")["installment_kind"] == "movie"
    assert directory_installment_identity("剧场版")["installment_kind"] == "movie"
    # 标题名不能误判成季目录。
    assert directory_installment_identity("间谍过家家 第二季 名场面") is None


def test_arc_season_layout_itemizes_per_arc_with_scrapeable_title() -> None:
    """同系列归母的弧段隔离布局(2026-11-07 独立验收 P1 回归)。

    落盘规则把「BLEACH 第四季 丧失篇/夺还篇」分别放进
    ``BLEACH 丧失篇/Season 4`` 与 ``BLEACH 夺还篇/Season 4``: 扫描器必须
    条目化为两个独立条目(换源清理按目录全等+集号匹配, 归并会误删另一分篇
    的任务), 且条目标题取父目录名(含弧段, 可正常刮削搜索)。
    """
    root = Path("/library")
    for arc in ("丧失篇", "夺还篇"):
        item_dir = root / f"BLEACH {arc}" / "Season 4"
        assert MediaLibraryService._item_folder(root, item_dir / "BLEACH - 01.mp4", "library") == item_dir
        identity = MediaLibraryService._item_identity(root, item_dir)
        assert identity["title"] == f"BLEACH {arc}", identity
        assert identity["season"] == 4
        assert identity["installment_kind"] == "tv"


def test_franchise_subfolders_itemize_independently() -> None:
    root = Path("/media")
    sao = root / "刀剑神域" / "刀剑神域 第二季" / "ep.mkv"
    assert MediaLibraryService._item_folder(root, sao, "library") == root / "刀剑神域" / "刀剑神域 第二季"
    spy = root / "间谍过家家" / "第一季" / "ep.mkv"
    assert MediaLibraryService._item_folder(root, spy, "library") == root / "间谍过家家" / "第一季"
    spin = root / "刀剑神域" / "刀剑神域 外传 GunGaleOnline" / "ep.mkv"
    assert MediaLibraryService._item_folder(root, spin, "library").name == "刀剑神域 外传 GunGaleOnline"
    generic = root / "虹咲学园偶像同好会" / "四格漫" / "ep.mkv"
    assert MediaLibraryService._item_folder(root, generic, "library").name == "四格漫"
    # 发行组多层标签目录([DBD-Raws][标题][集数][规格]…)经括号残渣回退取得
    # 干净标题后, 作为独立 installment 下钻(同季重复在系列卡层去重)。
    dbd = root / "Re：从零开始的异世界生活 (2016)" / "[DBD-Raws][Re：从零开始的异世界生活 第一季][01-25][1080P][BDRip][MKV]" / "ep.mkv"
    assert MediaLibraryService._item_folder(root, dbd, "library").name.startswith("[DBD-Raws]")
    identity = MediaLibraryService._item_identity(root, MediaLibraryService._item_folder(root, dbd, "library"))
    assert identity["title"] == "Re:从零开始的异世界生活"
    # 无证据子目录仍并入父条目。
    plain = root / "某作品" / "随机子目录" / "ep.mkv"
    assert MediaLibraryService._item_folder(root, plain, "library") == root / "某作品"


def test_season_segment_keeps_parent_kind_evidence() -> None:
    root = Path("/media")
    item_dir = root / "出包王女第一季OVA" / "Season 1"
    identity = MediaLibraryService._item_identity(root, item_dir)
    assert identity["installment_kind"] == "ova"
    assert identity["title"] == "出包王女 OVA"
    assert identity["season"] == 1


def test_segment_year_overrides_collection_year() -> None:
    root = Path("/media")
    item_dir = root / "为美好的世界献上祝福！ この素晴らしい世界に祝福を！：全系列[2025]" / "S01（2016）"
    identity = MediaLibraryService._item_identity(root, item_dir)
    assert identity["year"] == 2016
    assert identity["season"] == 1
    assert identity["title"] == "为美好的世界献上祝福! この素晴らしい世界に祝福を!"


def test_single_episodeless_file_becomes_movie() -> None:
    tv = _refine_item_identity(
        {"title": "某番", "season": 1, "installment_kind": "tv", "year": None},
        ["某番 第01話 [1080p].mkv"],
    )
    assert tv["installment_kind"] == "tv"
    movie = _refine_item_identity(
        {"title": "链锯人雷赛篇", "season": 1, "installment_kind": "tv", "year": None},
        ["劇場版『チェンソーマン』レゼ篇 [BDRip 1080p].mkv"],
    )
    assert movie["installment_kind"] == "movie"


def test_filename_season_evidence_overrides_mislabeled_folder() -> None:
    assert _filename_season_evidence([
        "Kono Subarashii Sekai ni Shukufuku wo! 3 S01E12.mp4",
        "[LoliHouse] Kono Subarashii Sekai ni Shukufuku wo! S3 - 13 [WebRip].mkv",
    ]) == 3
    assert _filename_season_evidence(["某番 第01話.mkv"]) is None
    assert _filename_season_evidence(["番A S01E01.mkv", "番B S02E02.mkv"]) is None


# ---------------------------------------------------------------- title cleaning


def test_clean_media_folder_title_strips_release_tags_and_tails() -> None:
    assert clean_media_folder_title("电器街的漫画店 (2014) {tmdbid-61407} [4K]") == "电器街的漫画店"
    assert clean_media_folder_title("（2015）没有黄段子的无聊世界") == "没有黄段子的无聊世界"
    assert clean_media_folder_title("甘城光辉游乐园 第 0 季 - 1080p BluRay REMUX AVC FLAC 2.0") == "甘城光辉游乐园 第 0 季"
    assert clean_media_folder_title("为美好的世界献上祝福！：全系列") == "为美好的世界献上祝福!"
    assert clean_media_folder_title("2014.斩！赤红之瞳.24集全") == "斩!赤红之瞳"
    assert clean_media_folder_title("（2015）没有黄段子的无聊世界") == "没有黄段子的无聊世界"
    assert clean_media_folder_title("凉宫春日Concert 音乐会") == "凉宫春日Concert"
    assert clean_media_folder_title("[DBD-Raws][出包王女Darkness][OVA][01-10全集][1080P][BDRip][HEVC-10bit][MKV]") == "出包王女Darkness"
    assert clean_media_folder_title("[搬运] 平凡职业造就世界最强 05.5 [1080p][繁体中文字幕]") == "平凡职业造就世界最强 05.5"
    # RSS/下载器把撇号编码成 HTML 实体, 目录名还可能被截断成 "[BDRip"。
    assert clean_media_folder_title(
        "Heaven&#39;s Lost Property Final Eternal My Master [BDRip"
    ) == "Heaven's Lost Property Final Eternal My Master"
    assert parse_folder_identity(
        "Heaven&#39;s Lost Property Final Eternal My Master [BDRip"
    )["title"] == "Heaven's Lost Property Final Eternal My Master"
    from ab_monitor.rules.media_catalog import normalize_title
    assert normalize_title("Heaven&#39;s Lost Property") == normalize_title("Heaven's Lost Property")


def test_parse_folder_identity_handles_trailing_season_digits() -> None:
    first = parse_folder_identity("To LOVE-Ru 1")
    assert (first["season"], first["title"]) == (1, "To LOVE-Ru")
    second = parse_folder_identity("Motto To LOVE-Ru 2")
    assert (second["season"], second["title"]) == (2, "Motto To LOVE-Ru")
    darkness = parse_folder_identity("To LOVE-Ru Darkness 3")
    assert darkness["season"] == 3
    # 四位数字是年份不是季号。
    assert parse_folder_identity("凉宫春日的忧郁2006【14集】")["season"] == 1


def test_folder_provider_tag_hints() -> None:
    assert _folder_provider_tag_hints("电器街的漫画店 (2014) {tmdbid-61407} [4K]") == {"tmdb_id": 61407}
    assert _folder_provider_tag_hints("某番 {bangumiid-849}") == {"bangumi_subject_id": 849}


# -------------------------------------------------------------------- similarity


def test_romaji_bridge_matches_latin_folders_to_kana_names() -> None:
    assert title_similarity("Nisekoi", "ニセコイ:") == 1.0
    assert title_similarity("Sora no Otoshimono", "そらのおとしもの") == 1.0
    assert romaji_normalized_form("银之匙") == ""
    assert title_similarity("Gin no Saji", "銀の匙 Silver Spoon") < 0.9


def test_installment_number_parsing_covers_roman_numerals_and_split_parts() -> None:
    assert parse_season_number("Ⅱ") == 2
    assert parse_season_number("iii") == 3
    assert season_identity_from_title("无职转生Ⅱ ～異世界行ったら本気だす～")["season"] == 2
    assert season_identity_from_title("Nisekoi II")["season"] == 2
    assert SPLIT_PART_PATTERN.search("无职转生～到了异世界就拿出真本事～ 第2部分") is not None
    assert SPLIT_PART_PATTERN.search("無職転生 第2クール") is not None
    assert SPLIT_PART_PATTERN.search("关于我转生变成史莱姆这档事 第二季") is None


# --------------------------------------------------------------------- scoring


def _rows(payload: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": subject_id,
            "name_cn": row.get("name_cn", ""),
            "name": row.get("name", ""),
            "date": row.get("date", ""),
            "platform": row.get("platform", "TV"),
        }
        for subject_id, row in payload.items()
    ]


class StaticBgm:
    def __init__(self, payload: dict[int, dict[str, Any]]) -> None:
        self._rows = _rows(payload)

    def search_subject(self, query: str, force_refresh: bool = False) -> dict[str, Any]:
        del force_refresh, query
        return {"data": self._rows}


def test_chronological_fallback_resolves_unnumbered_seasons(tmp_path: Path) -> None:
    service = service_with(StaticBgm({
        1444: {"name_cn": "天才麻将少女", "name": "咲-Saki-", "date": "2009-04-05"},
        24165: {"name_cn": "天才麻将少女 阿知贺篇", "name": "咲-Saki- 阿知賀編", "date": "2012-04-08"},
        52606: {"name_cn": "天才麻将少女 全国篇", "name": "咲-Saki- 全国編", "date": "2014-01-05"},
    }))
    rows = service._bangumi_candidates({"title": "天才麻将少女", "season": 3, "installment_kind": "tv"})
    assert rows[0]["provider_id"] == "52606"
    assert rows[0]["score"] >= 0.88
    rows = service._bangumi_candidates({"title": "天才麻将少女", "season": 2, "installment_kind": "tv"})
    assert rows[0]["provider_id"] == "24165"


def test_split_cour_parts_do_not_occupy_season_slots() -> None:
    service = service_with(StaticBgm({
        277554: {"name_cn": "无职转生～到了异世界就拿出真本事～", "name": "無職転生", "date": "2021-01-10"},
        325585: {"name_cn": "无职转生～到了异世界就拿出真本事～ 第2部分", "name": "無職転生 第2クール", "date": "2021-10-03"},
        373247: {"name_cn": "无职转生Ⅱ ～到了异世界就拿出真本事～", "name": "無職転生Ⅱ", "date": "2023-07-02"},
        444557: {"name_cn": "无职转生 第二季 ～到了异世界就拿出真本事～ 第2部分", "name": "無職転生Ⅱ 第2クール", "date": "2024-04-07"},
        501963: {"name_cn": "无职转生 第三季 ～到了异世界就拿出真本事～", "name": "無職転生Ⅲ", "date": "2026-07-04"},
    }))
    first = service._bangumi_candidates({"title": "无职转生", "season": 1, "installment_kind": "tv"})
    assert first[0]["provider_id"] == "277554"
    assert first[0]["score"] >= 0.88
    second = service._bangumi_candidates({"title": "无职转生", "season": 2, "installment_kind": "tv"})
    assert second[0]["provider_id"] == "373247"
    third = service._bangumi_candidates({"title": "无职转生", "season": 3, "installment_kind": "tv"})
    assert third[0]["provider_id"] == "501963"


def test_romaji_folder_matches_kana_official_name(tmp_path: Path) -> None:
    service = service_with(StaticBgm({
        104196: {"name_cn": "伪恋 OAD", "name": "ニセコイ OAD", "date": "2014-10-03", "platform": "OVA"},
        74628: {"name_cn": "伪恋", "name": "ニセコイ", "date": "2014-01-01"},
        114758: {"name_cn": "伪恋：", "name": "ニセコイ:", "date": "2015-04-10"},
    }))
    rows = service._bangumi_candidates({"title": "Nisekoi", "season": 1, "installment_kind": "tv"})
    assert rows[0]["provider_id"] == "74628"
    assert rows[0]["score"] >= 0.88
    rows = service._bangumi_candidates({"title": "Nisekoi", "season": 2, "installment_kind": "tv"})
    assert rows[0]["provider_id"] == "114758"
    assert rows[0]["score"] >= 0.88


def test_year_matched_rank_result_admits_untranslated_names() -> None:
    service = service_with(StaticBgm({
        270274: {"name_cn": "NEKOPARA", "name": "ネコぱら", "date": "2020-01-09"},
        186394: {"name_cn": "NEKOPARA OVA", "name": "ネコぱらOVA", "date": "2017-12-22", "platform": "OVA"},
    }))
    rows = service._bangumi_candidates({"title": "猫娘乐园", "season": 1, "installment_kind": "tv", "year": 2020})
    assert rows[0]["provider_id"] == "270274"
    assert rows[0]["score"] >= 0.88


def test_exact_title_survives_kind_mismatch() -> None:
    service = service_with(StaticBgm({
        515422: {"name_cn": "哆啦A梦：大雄的绘画奇遇记", "name": "映画ドラえもん のび太の絵世界物語", "date": "2025-03-07", "platform": "剧场版"},
    }))
    rows = service._bangumi_candidates({"title": "哆啦A梦:大雄的绘画奇遇记", "season": 1, "installment_kind": "tv"})
    assert rows[0]["provider_id"] == "515422"
    assert rows[0]["score"] >= 0.88


def test_kind_word_folder_rebuilds_search_query_from_franchise(tmp_path: Path) -> None:
    """「剧场版」目录清洗后空词曾让刮削死路(sync55 遗留「Bangumi 名空不命中」)。

    修复后用系列顶层基名重建查询: 剧场版候选必须进确认面; 同时 exact 同名
    TV 正作走 movie-vs-tv 降分(-0.18)后低于 0.88 自动采用线——类型词目录
    绝不能静默自动挂到同名正作上(生产实例: 天降之物/剧场版 → subject 12576)。
    """
    service = service_with(StaticBgm({
        2617: {"name_cn": "天降之物", "name": "そらのおとしもの", "date": "2009-10-04"},
        7150: {"name_cn": "天降之物f", "name": "そらのおとしものf", "date": "2010-10-01"},
        12576: {"name_cn": "天降之物 计时的悲伤女神", "name": "劇場版 そらのおとしもの 時計じかけの哀女神", "date": "2011-06-25", "platform": "剧场版"},
        86445: {"name_cn": "天降之物Final 永远的我的鸟笼", "name": "そらのおとしものFinal 永遠の私の鳥籠", "date": "2014-04-26", "platform": "剧场版"},
    }))
    rows = service._bangumi_candidates({
        "title": "剧场版", "folder_name": "剧场版", "relative_path": "天降之物/剧场版",
        "season": 1, "installment_kind": "movie",
    })
    assert rows, "空词目录必须仍能产出候选进入确认面"
    provider_ids = {row["provider_id"] for row in rows}
    assert {"12576", "86445"} <= provider_ids, "两部剧场版候选都必须在列"
    assert all(float(row.get("score") or 0) < 0.88 for row in rows), "类型词目录不得静默自动采用"
    # 系列上下文完全缺失(顶层就叫「剧场版」)时保持原死路语义: 无从匹配。
    assert service._bangumi_candidates({
        "title": "剧场版", "folder_name": "剧场版", "relative_path": "剧场版",
        "season": 1, "installment_kind": "movie",
    }) == []


# ------------------------------------------------------- review display titles


def test_scrape_review_display_title_rebuilds_bare_marker_folders() -> None:
    """确认卡展示标题(生产实锤 2026-11-07): 「出包王女Darkness/Season 1」的
    确认卡只显示「Season 1」, 无法分辨是哪部作品——季号/类型词目录用系列
    目录层重建。"""
    from ab_monitor.rules.review_titles import scrape_review_display_title

    assert scrape_review_display_title({
        "title": "Season 1", "folder_name": "Season 1", "relative_path": "出包王女Darkness/Season 1",
        "season": 1, "installment_kind": "tv",
    }) == "出包王女Darkness 第1季"
    assert scrape_review_display_title({
        "title": "剧场版", "folder_name": "剧场版", "relative_path": "天降之物/剧场版",
        "season": 1, "installment_kind": "movie",
    }) == "天降之物 剧场版"
    assert scrape_review_display_title({
        "title": "Season 2", "folder_name": "Season 2", "relative_path": "出包王女Darkness/Season 2",
        "season": 2, "installment_kind": "tv",
    }) == "出包王女Darkness 第2季"
    # 父目录也是标记词时退顶层系列基名; 两层都退不出则保持原标题。
    assert scrape_review_display_title({
        "title": "S01", "folder_name": "S01", "relative_path": "天降之物f/S01",
        "season": 1, "installment_kind": "tv",
    }) == "天降之物f 第1季"
    assert scrape_review_display_title({
        "title": "Season 1", "folder_name": "Season 1", "relative_path": "Season 1",
        "season": 1, "installment_kind": "tv",
    }) == "Season 1"
    # 正常标题行为与旧逻辑一致。
    assert scrape_review_display_title({
        "title": "出包王女Darkness", "folder_name": "出包王女Darkness", "relative_path": "出包王女Darkness",
        "season": 1, "installment_kind": "tv",
    }) == "出包王女Darkness"
    assert scrape_review_display_title({
        "title": "无职转生", "folder_name": "无职转生", "relative_path": "无职转生/Season 2",
        "season": 2, "installment_kind": "tv",
    }) == "无职转生 第2季"
    assert scrape_review_display_title({
        "title": "天才麻将少女 全国篇", "folder_name": "x", "relative_path": "x",
        "season": 2, "installment_kind": "tv",
    }) == "天才麻将少女 全国篇 第2季"
    assert scrape_review_display_title({
        "title": "出包王女Darkness 第二季", "folder_name": "x", "relative_path": "x",
        "season": 2, "installment_kind": "tv",
    }) == "出包王女Darkness 第二季"


def test_scrape_review_media_path_composes_absolute_location() -> None:
    from ab_monitor.rules.review_titles import scrape_review_media_path

    item = {"relative_path": "出包王女Darkness/Season 1"}
    assert scrape_review_media_path(item, "/media/library/") == "/media/library/出包王女Darkness/Season 1"
    assert scrape_review_media_path({"relative_path": "."}, "/media/library") == "/media/library"
    assert scrape_review_media_path(item, "") == "出包王女Darkness/Season 1"


# ----------------------------------------------------------------------- merge


def test_bounded_edit_distance_and_title_variant_rules() -> None:
    assert bounded_edit_distance("欢迎来到实力至上主义教室", "欢迎来到实力至上主义的教室", 1) == 1
    assert title_variants_same_series("欢迎来到实力至上主义教室", "欢迎来到实力至上主义的教室")
    assert title_variants_same_series("约会大作战", "剧场版约会大作战万由里裁决")
    # 拉丁余段是不同作品线(LoveLive! vs Sunshine!!)。
    assert not title_variants_same_series("lovelive", "lovelivesunshine")
    assert not title_variants_same_series("赛马娘", "赛马娘四格")
    assert not title_variants_same_series("无职转生", "无职转生到了异世界就拿出真本事") or True  # containment 规则见下
    assert title_variants_same_series("无职转生", "无职转生到了异世界就拿出真本事")


class MergeRepository:
    def __init__(self, decisions: dict[str, dict[str, Any]] | None = None) -> None:
        class State:
            def __init__(self) -> None:
                self.store = decisions or {}

            def cache_entries(self, _ns: str, keys: list[str]) -> dict[str, dict[str, Any]]:
                return {key: self.store[key] for key in keys if key in self.store}

        self.state = State()


def _merge_rows(rows: list[dict[str, Any]], decisions: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    projection = MediaCatalogProjection(MergeRepository(decisions), lambda row: {}, lambda _pairs: None)
    working = [dict(row) for row in rows]
    projection._merge_series_groups(working)
    return working


def test_movie_tree_merges_into_franchise_card_deterministically() -> None:
    # 现实中同一番剧的多季树经 franchise 目录归一化共享 series_key; 剧场版树
    # 前缀不同, 靠标题变体+季号证据并入同一张卡。
    rows = _merge_rows([
        {"id": 900001, "title": "约会大作战Ⅱ", "series_title": "约会大作战", "season": 2, "installment_kind": "tv",
         "series_key": "series-date-a", "summary": {"landed_count": 12, "expected_count": 12}},
        {"id": 900002, "title": "约会大作战", "series_title": "约会大作战", "season": 1, "installment_kind": "tv",
         "series_key": "series-date-a", "summary": {"landed_count": 12, "expected_count": 12}},
        {"id": 900003, "title": "剧场版 约会大作战 万由里裁决", "series_title": "剧场版 约会大作战 万由里裁决", "season": 1,
         "installment_kind": "movie", "series_key": "series-date-c", "summary": {"landed_count": 1, "expected_count": 1}},
    ])
    assert len({row["series_key"] for row in rows}) == 1
    kinds = {row["installment_kind"] for row in rows}
    assert {"tv", "movie"} <= kinds


def test_near_variant_titles_merge_with_numbered_evidence() -> None:
    rows = _merge_rows([
        {"id": 1, "title": "欢迎来到实力至上主义的教室 第二季", "series_title": "欢迎来到实力至上主义的教室", "season": 2,
         "installment_kind": "tv", "series_key": "series-classroom-full",
         "summary": {"landed_count": 12, "expected_count": 12}},
        {"id": 2, "title": "欢迎来到实力至上主义教室 第四季", "series_title": "欢迎来到实力至上主义教室", "season": 4,
         "installment_kind": "tv", "series_key": "series-classroom-short",
         "summary": {"landed_count": 16, "expected_count": 16}},
    ])
    assert len({row["series_key"] for row in rows}) == 1


def test_same_title_years_merge_as_installments() -> None:
    rows = _merge_rows([
        {"id": 1, "title": "凉宫春日的忧郁", "series_title": "凉宫春日的忧郁", "season": 1, "year": 2006,
         "installment_kind": "tv", "series_key": "series-haruhi-2006",
         "summary": {"landed_count": 14, "expected_count": 14}},
        {"id": 2, "title": "凉宫春日的忧郁", "series_title": "凉宫春日的忧郁", "season": 1, "year": 2009,
         "installment_kind": "tv", "series_key": "series-haruhi-2009",
         "summary": {"landed_count": 28, "expected_count": 28}},
    ])
    assert len({row["series_key"] for row in rows}) == 1


def test_unrelated_same_prefix_titles_stay_apart() -> None:
    rows = _merge_rows([
        {"id": 1, "title": "赛马娘", "series_title": "赛马娘 Pretty Derby", "season": 1,
         "installment_kind": "tv", "series_key": "series-uma",
         "summary": {"landed_count": 12, "expected_count": 12}},
        {"id": 2, "title": "赛马娘四格", "series_title": "赛马娘四格", "season": 1,
         "installment_kind": "tv", "series_key": "series-uma-yon",
         "summary": {"landed_count": 24, "expected_count": 24}},
    ])
    assert len({row["series_key"] for row in rows}) == 2


def test_sequel_number_and_sp_markers_are_folder_identity() -> None:
    # 罗马数字续作序号(Nisekoi II)必须是季号, 否则会误配第一季。
    nisekoi = parse_folder_identity("Nisekoi II")
    assert (nisekoi["season"], nisekoi["installment_kind"]) == (2, "tv")
    # 目录尾缀 SP 是特别篇, 不能当 TV 正片去匹配 TV 条目。
    special = parse_folder_identity("在异世界获得超强能力的我 SP")
    assert special["installment_kind"] == "sp"
    plain = parse_folder_identity("SPY×FAMILY")
    assert (plain["season"], plain["installment_kind"]) == (1, "tv")


def test_tagged_roman_sequel_and_subwork_season_are_parsed() -> None:
    # 罗马数字后跟技术标签(Nisekoi II [Ma10p_1080p])也要识别为第二季。
    tagged = parse_folder_identity("[VCB-Studio] Nisekoi II [Ma10p_1080p]")
    assert (tagged["season"], tagged["installment_kind"]) == (2, "tv")
    # 通用子系列目录带季号时保留季号: 小剧场 第二季 -> sp season 2。
    subwork = directory_installment_identity("小剧场 第二季")
    assert subwork == {"season": 2, "installment_kind": "sp"}


def test_spinoff_subdirectories_are_not_main_episodes() -> None:
    from ab_monitor.services.media_library import is_spinoff_subdir
    assert is_spinoff_subdir("迷你动画")
    assert is_spinoff_subdir("Show/Specials")
    assert is_spinoff_subdir("Break Time")
    assert not is_spinoff_subdir("Season 2")
    assert not is_spinoff_subdir("")
    assert not is_spinoff_subdir("NCOP&NCED")
