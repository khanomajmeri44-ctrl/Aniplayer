"""Regression tests for split-cour arc identity in the legacy series grouping.

Root cause being locked down: 「第四季 丧失篇」/「第四季 夺还篇」 once produced
two different series_keys (the arc leaked into the base title), so one season
showed up as several cards all labelled 「第 4 季」 and subscription state could
not be attributed to a visible, distinguishable entry.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _legacy():
    from legacy_test_support import load_legacy_module

    return load_legacy_module(ROOT / "ab_bangumi_monitor.py")


def test_split_cour_arcs_share_one_series_key_with_distinct_labels() -> None:
    legacy = _legacy()
    lost = legacy.installment_identity("Re：从零开始的异世界生活 第四季 丧失篇", 1, "")
    retake = legacy.installment_identity("Re：从零开始的异世界生活 第四季 夺还篇", 1, "")
    third = legacy.installment_identity("Re：从零开始的异世界生活 第三季", 1, "")
    assert lost["series_key"] == retake["series_key"] == third["series_key"]
    assert lost["season"] == retake["season"] == 4
    assert lost["installment_arc"] == "丧失篇"
    assert retake["installment_arc"] == "夺还篇"
    assert lost["installment_label"] == "第 4 季 丧失篇"
    assert retake["installment_label"] == "第 4 季 夺还篇"
    assert third["installment_label"] == "第 3 季"
    assert lost["series_title"] == "Re：从零开始的异世界生活"


def test_arc_patterns_cover_part_and_chapter_suffixes() -> None:
    legacy = _legacy()
    part = legacy.installment_identity("Some Show Season 2 Part 2", 1, "")
    assert part["installment_arc"] == "Part 2"
    assert part["installment_label"] == "第 2 季 Part 2"
    chapter = legacy.installment_identity("某作品 第二章", 2, "")
    # 「第二章」 without an explicit season marker must NOT be treated as an arc:
    # whole seasons are named this way, and no season marker was found to scope it.
    assert chapter["installment_arc"] == ""
    chapter_after_season = legacy.installment_identity("某作品 第二季 第二章", 1, "")
    assert chapter_after_season["installment_arc"] == "第二章"
    assert chapter_after_season["series_title"] == "某作品"


def test_titles_without_arcs_keep_previous_identity() -> None:
    legacy = _legacy()
    for title in (
        "约会大作战 第四季",
        "伪恋",
        "擅长逃跑的殿下 第二季",
        "小书痴的下克上 〜为了成为图书管理员而不择手段〜 领主的养女",
    ):
        identity = legacy.installment_identity(title, 1, "")
        assert identity["installment_arc"] == "", title
    recap = legacy.installment_identity("某作品 第二季 总集篇", 1, "")
    assert recap["installment_kind"] == "recap"
    assert recap["installment_label"] == "总集篇"
    assert recap["installment_arc"] == ""


def test_bare_arc_word_does_not_dissolve_the_title() -> None:
    legacy = _legacy()
    identity = legacy.installment_identity("第四季 夺还篇", 1, "")
    assert identity["series_title"] != ""
    assert identity["installment_arc"] == ""


def _item(item_id: int, title: str, landed: int = 0) -> dict:
    return {
        "id": item_id,
        "title": title,
        "raw_title": title,
        "season": 1,
        "summary": {"landed_count": landed, "missing_count_estimate": 0, "expected_count": 12},
    }


def test_annotate_keeps_same_season_arcs_as_separate_entries() -> None:
    legacy = _legacy()
    items = [
        _item(8, "Re：从零开始的异世界生活 第四季 丧失篇", landed=11),
        _item(53, "Re：从零开始的异世界生活 第四季 夺还篇"),
    ]
    legacy.annotate_series_installments(items)
    assert items[0]["series_key"] == items[1]["series_key"]
    entries = items[0]["series_entries"]
    labels = [entry["label"] for entry in entries]
    assert labels == ["第 4 季 丧失篇", "第 4 季 夺还篇"]
    assert [entry["id"] for entry in entries] == [8, 53]
    assert items[0]["series_entry_count"] == 2


def test_annotate_still_collapses_duplicate_same_season_entries() -> None:
    legacy = _legacy()
    items = [
        _item(1, "约会大作战 第四季", landed=10),
        _item(2, "约会大作战 第四季", landed=4),
    ]
    legacy.annotate_series_installments(items)
    assert items[0]["series_key"] == items[1]["series_key"]
    entries = items[0]["series_entries"]
    assert len(entries) == 1
    # The representative entry must be the one with more landed episodes.
    assert entries[0]["id"] == 1
