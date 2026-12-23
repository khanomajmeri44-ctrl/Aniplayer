from __future__ import annotations

from ab_monitor.subscriptions.feed_analysis import TRUSTED_CONFIDENCE, analyse_feed

AB_DATA_KEYS = {
    "official_title", "title_raw", "season", "season_raw", "group_name", "dpi", "source",
    "subtitle", "episode_offset", "season_offset", "rule_name",
}


def item(name: str) -> dict[str, str]:
    return {"name": name, "url": f"https://example.test/{abs(hash(name))}.torrent", "hash": "a" * 40}


def test_majority_title_and_season_are_aggregated() -> None:
    items = [
        item("[ANi] 无职转生 第二季 - 01 [1080P][Baha][WEB-DL][CHS]"),
        item("[ANi] 无职转生 第二季 - 02 [1080P][Baha][WEB-DL][CHS]"),
        item("[ANi] 无职转生 第二季 - 03 [1080P][Baha][WEB-DL][CHS]"),
        item("[ANi] 无职转生 第二季 - 04 [1080P][Baha][WEB-DL][CHS]"),
    ]
    result = analyse_feed({"name": "Mikan title"}, items, group_name="ANi")
    data = result["data"]
    assert set(data) == AB_DATA_KEYS
    assert data["official_title"] == "无职转生"
    assert data["title_raw"] == "无职转生"
    assert data["season"] == 2
    assert data["season_raw"] == "第二季"
    assert data["group_name"] == "ANi"
    assert data["dpi"] == "1080P"
    assert data["source"] == "WEB-DL"
    assert data["subtitle"] == "CHS"
    assert data["episode_offset"] == 0 and data["season_offset"] == 0 and data["rule_name"] is None
    assert result["confidence"] >= TRUSTED_CONFIDENCE
    assert result["warnings"] == []


def test_fullwidth_and_chinese_title_are_preserved() -> None:
    items = [
        item("[喵萌奶茶屋] 迷宫饭 - ０１ [简繁日内封字幕][1080p]"),
        item("[喵萌奶茶屋] 迷宫饭 - ０２ [简繁日内封字幕][1080p]"),
        item("[喵萌奶茶屋] 迷宫饭 - ０３ [简繁日内封字幕][1080p]"),
    ]
    result = analyse_feed({}, items, group_name="喵萌奶茶屋")
    assert result["data"]["official_title"] == "迷宫饭"
    assert result["data"]["subtitle"] == "CHI"
    assert result["data"]["group_name"] == "喵萌奶茶屋"


def test_sample_shortage_lowers_confidence_and_warns() -> None:
    result = analyse_feed({}, [item("[G] Show - 01 [720P][CHT]")], group_name="G")
    assert result["confidence"] <= 0.55
    assert "样本不足" in result["warnings"]
    assert result["data"]["dpi"] == "720P"
    assert result["data"]["subtitle"] == "CHT"


def test_empty_feed_falls_back_and_reports_zero_confidence() -> None:
    result = analyse_feed({"name": "Mikan title"}, [], group_name="G", fallback_title="Mikan title")
    assert result["data"]["official_title"] == "Mikan title"
    assert result["confidence"] == 0.0
    assert "没有可解析的作品标题" in result["warnings"]


def test_title_vote_split_is_reported() -> None:
    items = [
        item("[G] Alpha - 01 [1080p][CHS]"),
        item("[G] Beta - 02 [1080p][CHS]"),
        item("[G] Gamma - 03 [1080p][CHS]"),
    ]
    result = analyse_feed({}, items, group_name="G")
    assert "标题投票分歧" in result["warnings"]
    assert result["confidence"] < TRUSTED_CONFIDENCE
