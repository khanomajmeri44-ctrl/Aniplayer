"""Regression tests for special episode numbers (10.5话 / OVA第1话 / SP02).

Decimal specials used to be dropped by the episode extractor (10.5 parsed as
nothing) and truncated by safe_episode_int elsewhere (10.5 -> 10, colliding
with the real episode 10). These tests lock the float-preserving pipeline.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _legacy():
    from legacy_test_support import load_legacy_module

    return load_legacy_module(ROOT / "ab_bangumi_monitor.py")


def test_extract_episode_number_keeps_decimal_specials() -> None:
    legacy = _legacy()
    assert legacy.extract_episode_number("[Group] Show S01E10.5 [1080p]") == 10.5
    assert legacy.extract_episode_number("[Group] Show - 10.5 [WebRip]") == 10.5
    assert legacy.extract_episode_number("Show 第10.5话") == 10.5
    assert legacy.extract_episode_number("[Group][Show][10.5v2][1080p]") == 10.5
    # Integers stay integers (no float leakage into existing contracts).
    assert legacy.extract_episode_number("[Group] Show - 10 [1080p]") == 10
    assert legacy.extract_episode_number("Show 第12话 END") == 12
    # Quality/size tokens must not become episodes.
    assert legacy.extract_episode_number("[Group] Show - 10 [1080p]") in (10,)
    assert legacy.extract_episode_number("1080p HEVC-10bit AAC") is None


def test_extract_special_episode_number_supports_ova_di_yi_hua() -> None:
    legacy = _legacy()
    assert legacy.extract_special_episode_number("[Group] Show OVA第1话 [DVD]") == 1
    assert legacy.extract_special_episode_number("[Group] Show OVA第一话 [DVD]") == 1
    assert legacy.extract_special_episode_number("[Group] Show SP02 [WebRip]") == 2
    assert legacy.extract_special_episode_number("Show 特别篇 3") == 3
    assert legacy.extract_special_episode_number("[Group] Show OVA [1080p]") is None


def test_safe_episode_number_and_epsilon_matching() -> None:
    legacy = _legacy()
    assert legacy.safe_episode_number("10.5") == 10.5
    assert legacy.safe_episode_number(10) == 10
    assert legacy.safe_episode_number(None) is None
    assert legacy.safe_episode_number("abc") is None
    assert legacy.same_episode_number("10.50", 10.5)
    assert legacy.same_episode_number(10, "10.0")
    assert not legacy.same_episode_number(10, 10.5)
    assert not legacy.same_episode_number(None, 10)


def test_matching_episode_source_separates_decimal_from_mainline() -> None:
    legacy = _legacy()
    sources = [
        {"episode": 10, "url": "https://example.test/10.torrent"},
        {"episode": 10.5, "url": "https://example.test/10.5.torrent"},
    ]
    picked = legacy.matching_episode_source(sources, 10.5)
    assert picked["url"].endswith("10.5.torrent")
    picked = legacy.matching_episode_source(sources, 10)
    assert picked["url"].endswith("10.torrent")
    assert legacy.matching_episode_source(sources, 11) is None


def test_build_statuses_rows_decimal_special_complete() -> None:
    legacy = _legacy()
    main_episodes = [
        {"sort": 10, "airdate": "2026-09-01", "name": "十"},
        {"sort": 10.5, "airdate": "2026-09-08", "name": "番外"},
        {"sort": 11, "airdate": "2026-09-15", "name": "十一"},
    ]
    local = {
        "path_exists": True,
        "files": [
            {
                "kind": "video",
                "name": "[Group] Show - 10.5 [1080p].mkv",
                "relative": "[Group] Show - 10.5 [1080p].mkv",
                "path_relative": "[Group] Show - 10.5 [1080p].mkv",
                "size": 500_000_000,
                "episode": 10.5,
                "completed": True,
                "manual_upload": False,
            }
        ],
    }
    statuses, _numbering = legacy.build_episode_statuses(11, main_episodes, local, [], [], [], [])
    by_number = {row["episode"]: row for row in statuses}
    assert 10.5 in by_number, f"decimal row missing: {sorted(by_number)}"
    assert by_number[10.5]["status"] == "complete"
    assert by_number[10]["status"] != "complete"
    assert by_number[11]["status"] in {"missing", "upcoming"}


def test_build_special_statuses_matches_ova_di_er_hua_task() -> None:
    legacy = _legacy()
    special_episodes = [
        {"sort": 1, "airdate": "2026-01-01", "name": "OVA一"},
        {"sort": 2, "airdate": "2026-02-01", "name": "OVA二"},
    ]
    qb_rows = [
        {
            "name": "[Group] Show OVA第2话 [1080p]",
            "content_path": "/downloads/Show OVA/[Group] Show OVA第2话 [1080p]",
            "progress": 1.0,
            "state": "pausedUP",
        }
    ]
    statuses = legacy.build_special_episode_statuses(special_episodes, {"files": []}, qb_rows, [], [])
    by_number = {row["episode"]: row for row in statuses}
    assert 2 in by_number
    assert by_number[2]["status"] == "complete"
    assert by_number[2]["episode_key"] == "sp:2"
