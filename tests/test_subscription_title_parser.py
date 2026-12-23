from __future__ import annotations

import pytest
from ab_monitor.rules.episodes import (
    extract_rss_episode_number,
    extract_rss_episode_span,
    is_collection_title,
)
from ab_monitor.subscriptions.title_parser import parse_release_title


@pytest.mark.parametrize(
    ("title", "group", "series", "season", "episode", "kind", "version", "span", "collection", "extra"),
    [
        ("[Lilith-Raws] 葬送的芙莉莲 - 01 [1080p][CHS]", "Lilith-Raws", "葬送的芙莉莲", None, 1, "tv", 1, None, False, False),
        ("[ANi] 药屋少女的呢喃 - 24v2 [1080P][Baha][WEB-DL][AAC AVC][CHT]", "ANi", "药屋少女的呢喃", None, 24, "tv", 2, None, False, False),
        ("[喵萌奶茶屋&LoliHouse] 迷宫饭 - 01-02 [WebRip 1080p HEVC-10bit AAC][简繁日内封字幕]", "喵萌奶茶屋&LoliHouse", "迷宫饭", None, None, "collection", 1, (1, 2), True, False),
        ("【幻樱字幕组】★7月新番【无职转生 第二季】【01】【1080P】【简日双语】", "幻樱字幕组", "无职转生", 2, 1, "tv", 1, None, False, False),
        ("[桜都字幕组] 无职转生 Ⅱ ～異世界行ったら本気だす～ - 01 [1080p][简体内嵌]", "桜都字幕组", "无职转生 II ~異世界行ったら本気だす", 2, 1, "tv", 1, None, False, False),
        ("[SubsPlease] Sousou no Frieren - 12 (1080p) [ABCD1234].mkv", "SubsPlease", "Sousou no Frieren", None, 12, "tv", 1, None, False, False),
        ("[Group] 中文标题 第03话 [1080p]", "Group", "中文标题", None, 3, "tv", 1, None, False, False),
        ("[Group] Title S02E05v3 [1080p]", "Group", "Title", 2, 5, "tv", 3, None, False, False),
        ("[Group] Title SP1 [1080p]", "Group", "Title", None, 1, "sp", 1, None, False, False),
        ("[Group] Title OVA 2 [1080p]", "Group", "Title", None, 2, "sp", 1, None, False, False),
        ("[Group] Title S00E02 [1080p]", "Group", "Title", None, 2, "sp", 1, None, False, False),
        ("[Group] Title NCED [1080p]", "Group", "Title", None, None, "extra", 1, None, False, True),
        ("[Group] Title NCOP2 [1080p]", "Group", "Title", None, None, "extra", 1, None, False, True),
        ("[Group] Title 全12话 [1080p]", "Group", "Title", None, None, "collection", 1, None, True, False),
        ("[Group] Title 第１話 [1080p]", "Group", "Title", None, 1, "tv", 1, None, False, False),
        ("[Group] Title - 特别篇 [1080p]", "Group", "Title", None, None, "extra", 1, None, False, True),
        ("[Group] Title - 10.5 [1080p]", "Group", "Title", None, 10.5, "tv", 1, None, False, False),
        ("[Group] とある科学の超電磁砲T - 15 [1080p]", "Group", "とある科学の超電磁砲T", None, 15, "tv", 1, None, False, False),
        ("[Group] Title - 01 (1080p) [CHS]", "Group", "Title", None, 1, "tv", 1, None, False, False),
        ("[Group] Title 第01-02话 [1080p]", "Group", "Title", None, None, "collection", 1, (1, 2), True, False),
        ("[Group] Title - 12 END [1080p]", "Group", "Title", None, 12, "tv", 1, None, False, False),
        ("[Group] 某科学的超电磁炮", "Group", "某科学的超电磁炮", None, None, "tv", 1, None, False, False),
        ("[Group] Title 第二季 - 05 [1080p]", "Group", "Title", 2, 5, "tv", 1, None, False, False),
        ("[Group] Title Season 3 - 07 [1080p]", "Group", "Title", 3, 7, "tv", 1, None, False, False),
        ("[Group] Title - ０１ [1080P]", "Group", "Title", None, 1, "tv", 1, None, False, False),
        ("[Group] Title - 01v2 [1080p]", "Group", "Title", None, 1, "tv", 2, None, False, False),
        ("[Group] Title 第3.5话 [1080p]", "Group", "Title", None, 3.5, "tv", 1, None, False, False),
    ],
)
def test_release_title_variants(
    title: str, group: str, series: str, season: int | None, episode: int | float | None,
    kind: str, version: int, span: tuple[int, int] | None, collection: bool, extra: bool,
) -> None:
    parsed = parse_release_title(title)
    assert parsed.group == group
    assert parsed.series_title == series
    assert parsed.season == season
    assert parsed.episode == episode
    assert parsed.episode_kind == kind
    assert parsed.version == version
    assert parsed.episode_span == span
    assert parsed.is_collection is collection
    assert parsed.is_extra is extra


def test_release_title_keeps_metadata_tags_out_of_episode_tokens() -> None:
    parsed = parse_release_title("[ANi] 药屋少女的呢喃 - 24v2 [1080P][Baha][WEB-DL][AAC AVC][CHT]")
    assert "1080P" in parsed.tags
    assert "CHT" in parsed.tags
    assert "24v2" not in parsed.tags


def test_live_feed_release_forms_still_yield_episodes() -> None:
    absolute = parse_release_title(
        "[晚街与灯][Re：从零开始的异世界生活 第四季 / Re:Zero kara Hajimeru Isekai Seikatsu 4th Season]"
        "[19 - 总第85][WebRip][1080P_AVC_AAC][简日双语内嵌]"
    )
    assert (absolute.group, absolute.season, absolute.episode, absolute.episode_kind) == ("晚街与灯", 4, 19, "tv")
    assert absolute.series_title == "Re:从零开始的异世界生活 / Re:Zero kara Hajimeru Isekai Seikatsu 4th Season"

    versioned = parse_release_title(
        "[百冬练习组&LoliHouse]  Re:从零开始的异世界生活 / Re:Zero kara Hajimeru Isekai Seikatsu - 81 v2 "
        "[WebRip 1080p HEVC-10bit AAC][简繁内封字幕]"
    )
    assert (versioned.episode, versioned.version, versioned.episode_kind) == (81, 2, "tv")

    bundled = parse_release_title(
        "[雪飘工作室][名探侦プリキュア！/Star Detective Precure！/名侦探光之美少女！]"
        "[1080p][37+NCOPED2][简繁日外挂](检索:Q娃)"
    )
    assert (bundled.episode, bundled.episode_kind, bundled.is_extra) == (37, "tv", False)

    decimal = parse_release_title("[搬运] 平凡职业造就世界最强 05.5 [1080p][繁体中文字幕]")
    assert (decimal.episode, decimal.series_title) == (5.5, "平凡职业造就世界最强")


@pytest.mark.parametrize(
    ("title", "span"),
    [
        ("[DBD-Raws][葬送的芙莉莲/Sousou no Frieren/葬送のフリーレン][13-16TV][BOX4][1080P][BDRip][HEVC-10bit][FLAC][MKV]", (13, 16)),
        ("【悠哈璃羽字幕社】[租借女友_Kanojo, Okarishimasu][01-12_FIN][x264 1080p][CHT]", (1, 12)),
        ("[B站沸羊羊都得叫我师傅][葬送的芙莉莲1-14][2160P][Crunchyroll][4K收藏级画质]", (1, 14)),
        ("[LinRip] Kamiina Botan, Yoeru Sugata wa Yuri no Hana [Vol.2][BDRemux 1080p AVC FLAC]", None),
        ("[H-Enc] 平凡职业造就世界最强 第二季 / Arifureta Shokugyou de Sekai Saikyou 2nd Season (BDRip 1080p HEVC FLAC)", None),
    ],
)
def test_live_feed_packs_are_collections(title: str, span: tuple[int, int] | None) -> None:
    parsed = parse_release_title(title)
    assert parsed.is_collection is True
    assert parsed.episode is None and parsed.episode_kind == "collection"
    assert parsed.episode_span == span


def test_existing_episode_assets_are_reused_unchanged() -> None:
    assert extract_rss_episode_number("[Group] Title - 01v2 [1080p]") == 1
    assert extract_rss_episode_number("[Group] Title 第３話 [1080p]") == 3
    assert is_collection_title("[Group] Title [01_12] [1080p]") is True
    assert extract_rss_episode_span("[Group] Title [01_12] [1080p]") == (1, 12)


@pytest.mark.parametrize(("title", "number"), [
    ("[Group][Demo S2][07][1080p]", 7),
    ("[Group] Demo S02 [03v2] [720p]", 3),
    ("【Group】【短篇 S2】【09】【繁中】", 9),
    ("Demo S2 EP04 [BDRip]", 4),
    ("Demo S2 第五话", 5),
])
def test_explicit_episode_after_season_is_not_a_pack(title, number):
    assert not is_collection_title(title)
    assert extract_rss_episode_number(title) == number
    parsed = parse_release_title(title)
    assert (parsed.season, parsed.episode_kind, parsed.episode, parsed.is_collection) == (2, "tv", number, False)


@pytest.mark.parametrize("title", [
    "Demo S2 [BDRip 1080p]", "Demo S02 [01_13]", "Demo S2 全集 [01]",
    "Demo S2 720", "Demo S2 - 2026", "Demo S2 [720]", "Demo S2 [2024]", "Demo S2 [Vol.02]", "Demo S2 [01-04]",
])
def test_season_releases_with_only_format_date_volume_or_range_are_packs(title):
    assert is_collection_title(title)
    assert extract_rss_episode_number(title) is None
