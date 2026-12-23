from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from ab_monitor.downloads.episode_status import assemble_status, live_episode_tasks, merge_tasks
from ab_monitor.rules.paths import save_path_matches
from ab_monitor.rules.sources import aggregate_qb_progress

HASH = "a" * 40


def _settings(tmp_path: Path) -> tuple[SimpleNamespace, Path, Path]:
    root = tmp_path / "downloads"
    target = root / "中文番剧"
    target.mkdir(parents=True)
    alias_root = root / ".qb-aliases"
    alias_root.mkdir()
    alias = alias_root / "path-test"
    alias.symlink_to(os.path.relpath(target, alias.parent), target_is_directory=True)
    return SimpleNamespace(downloads_host=root, path_aliases={}), target, alias


def _matches(settings: SimpleNamespace):
    def compare(left, right):
        return save_path_matches(settings, left, right)

    return compare


def test_qb_alias_save_path_matches_subscription_path(tmp_path: Path) -> None:
    settings, _target, _alias = _settings(tmp_path)
    task = {
        "hash": HASH,
        "name": "[Group] Show - 05 [1080p]",
        "state": "checkingResumeData",
        "progress": 0,
        "size": 0,
        "completed": 0,
        "dlspeed": 0,
        "save_path": "/downloads/.qb-aliases/path-test",
    }

    matched = live_episode_tasks(
        [task],
        "/downloads/中文番剧",
        5,
        save_path_matches=_matches(settings),
    )

    assert [row["hash"] for row in matched] == [HASH]
    payload = assemble_status({"status": "missing"}, matched, aggregate_qb_progress, has_live=True)
    assert payload["status"] == "downloading"
    assert payload["stage"] == "preparing"
    assert payload["qb_state"] == "checkingResumeData"


def test_episode_status_keeps_trailing_space_in_save_directory(tmp_path: Path) -> None:
    settings, _target, _alias = _settings(tmp_path)
    tasks = [
        {"hash": "a" * 40, "name": "[Group] Show - 05 [1080p]", "save_path": "/downloads/Show /"},
        {"hash": "b" * 40, "name": "[Group] Show - 05 [1080p]", "save_path": "/downloads/Show "},
        {"hash": "c" * 40, "name": "[Group] Show - 05 [1080p]", "save_path": "/downloads/Show"},
    ]
    for compare in (None, _matches(settings)):
        matched = live_episode_tasks(tasks, "/downloads/Show ", 5, save_path_matches=compare)
        assert [task["hash"] for task in matched] == ["a" * 40, "b" * 40]


def test_live_matching_keeps_tv_sp_and_collection_isolation(tmp_path: Path) -> None:
    settings, _target, _alias = _settings(tmp_path)
    base = {
        "state": "downloading",
        "progress": 0.2,
        "size": 100,
        "completed": 20,
        "dlspeed": 10,
        "save_path": "/downloads/.qb-aliases/path-test",
    }
    tasks = [
        {**base, "hash": "a" * 40, "name": "Show - 05 [1080p]"},
        {**base, "hash": "b" * 40, "name": "Show SP05 [1080p]"},
        {**base, "hash": "c" * 40, "name": "Show 01-12 [1080p]"},
    ]

    matched = live_episode_tasks(
        tasks,
        "/downloads/中文番剧",
        5,
        episode_kind="tv",
        save_path_matches=_matches(settings),
    )
    assert [row["hash"] for row in matched] == ["a" * 40]


def test_live_episode_tasks_matches_sp_by_special_number() -> None:
    tasks = [
        {"hash": "a" * 40, "name": "[Group] Show OVA1 [1080p].mkv", "save_path": "/downloads/Show"},
        {"hash": "b" * 40, "name": "[Group] Show - 01 [1080p].mkv", "save_path": "/downloads/Show"},
    ]
    matched = live_episode_tasks(tasks, "/downloads/Show", 1, episode_kind="sp")
    assert [row["hash"] for row in matched] == ["a" * 40]


def test_finished_source_is_not_averaged_with_another_queued_release() -> None:
    task = {"hash": HASH, "name": "Show - 05", "state": "uploading", "progress": 1, "size": 100, "completed": 100}
    queued = {**task, "hash": "b" * 40, "state": "queuedDL", "progress": 0, "completed": 0}
    result = assemble_status({"status": "downloading", "playable": False}, [queued, task], aggregate_qb_progress)
    assert (result["status"], result["stage"], result["progress"]["percent"]) == ("complete", "awaiting_media", 100)
    assert result["playable"] is False
    assert len(result["qb_tasks"]) == 2


def test_a_transfer_at_100_percent_can_still_be_moving_or_checking() -> None:
    for state, stage in [("moving", "moving"), ("checkingUP", "checking"), ("missingFiles", "error")]:
        task = {"hash": HASH, "state": state, "progress": 1, "size": 100, "completed": 100}
        result = assemble_status({"status": "complete", "playable": False}, [task], aggregate_qb_progress)
        assert result["stage"] == stage
        assert result["playable"] is False
        assert result["progress"]["percent"] == 100


def test_percentage_does_not_round_an_incomplete_transfer_to_100() -> None:
    task = {"hash": HASH, "state": "downloading", "progress": 0.9999, "size": 10000, "completed": 9999}
    result = assemble_status({"status": "downloading", "playable": False}, [task], aggregate_qb_progress)
    assert result["stage"] == "downloading"
    assert result["progress"]["percent"] == 99.9
    assert "99.9%" in result["progress"]["label"]
    snapshot = assemble_status({"status": "downloading", "progress": 0.9999}, [], aggregate_qb_progress)
    assert snapshot["progress"]["percent"] == 99.9


def test_merging_parent_and_file_observations_keeps_bytes_for_each_selected_file() -> None:
    parent = {"hash": HASH, "progress": 0.5, "size": 1800}
    file = {"hash": HASH, "file_index": 1, "progress": 1, "size": 671}
    other = {"hash": "b" * 40, "progress": 0, "size": 1000}
    assert merge_tasks([parent, file, file, other]) == [file, other]
    assert merge_tasks([file, other, parent]) == [file, other]
