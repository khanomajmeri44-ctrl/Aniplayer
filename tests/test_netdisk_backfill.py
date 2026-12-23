"""夸克网盘补齐文件规划与取回回归。"""

from __future__ import annotations

from typing import Any

from ab_monitor.agents.netdisk_backfill import (
    choose_local_item,
    choose_netdisk_folder,
    execute_quark_netdisk_backfill,
    plan_backfill_files,
)


def item(
    *,
    title: str = "天降之物",
    present: list[int] | None = None,
    missing: list[int] | None = None,
    specials: list[int] | None = None,
    item_id: int = 7,
) -> dict[str, Any]:
    statuses: list[dict[str, Any]] = []
    for number in present or []:
        statuses.append({"episode": number, "episode_kind": "tv", "status": "complete", "playable": True})
    for number in missing or []:
        statuses.append({"episode": number, "episode_kind": "tv", "status": "missing"})
    for number in specials or []:
        statuses.append({"episode": number, "episode_kind": "sp", "status": "missing"})
    return {"id": item_id, "title": title, "episode_statuses": statuses}


def video(filename: str, size: float = 1.0, *, attachment: bool = False) -> dict[str, Any]:
    return {"filename": filename, "size_gb": size, "is_attachment": attachment}


def test_folder_exact_match_wins_over_same_prefix_spinoff() -> None:
    folders = [
        {"folder": "天降之物", "path": "/天降之物", "videos": 16},
        {"folder": "天降之物 计时的悲伤女神", "path": "/movie", "videos": 1},
    ]
    chosen, ambiguous = choose_netdisk_folder(folders, "天降之物")
    assert chosen and chosen["path"] == "/天降之物"
    assert ambiguous == []


def test_folder_spinoff_only_is_not_guessed() -> None:
    chosen, ambiguous = choose_netdisk_folder(
        [{"folder": "天降之物 计时的悲伤女神", "path": "/movie", "videos": 1}],
        "天降之物",
    )
    assert chosen is None
    assert ambiguous and ambiguous[0]["path"] == "/movie"


def test_folder_bracket_tags_are_ignored_but_season_must_match() -> None:
    chosen, _ = choose_netdisk_folder(
        [{"folder": "[VCB-Studio] 天降之物 [Ma10p_1080p]", "path": "/vcb", "videos": 14}],
        "天降之物",
    )
    assert chosen and chosen["path"] == "/vcb"
    chosen, ambiguous = choose_netdisk_folder(
        [{"folder": "天降之物 第二季", "path": "/s2", "videos": 12}],
        "天降之物",
    )
    assert chosen is None and ambiguous
    chosen, _ = choose_netdisk_folder(
        [{"folder": "天降之物 第二季", "path": "/s2", "videos": 12}],
        "天降之物 第二季",
    )
    assert chosen and chosen["path"] == "/s2"


def test_local_item_spinoff_is_not_matched_silently() -> None:
    chosen, ambiguous = choose_local_item([item(title="天降之物 计时的悲伤女神")], "天降之物")
    assert chosen is None and ambiguous
    chosen, _ = choose_local_item([item(title="天降之物")], "天降之物")
    assert chosen and chosen["id"] == 7


def test_plan_selects_missing_but_skips_present_extras_and_attachments() -> None:
    local = item(present=[1], missing=[2])
    videos = [
        video("天降之物 - 01 [1080p].mkv", 1.2),
        video("天降之物 - 02 [1080p].mkv", 1.3),
        video("天降之物 - 02 [720p].mkv", 0.6),
        video("天降之物 SP1 [1080p].mkv", 0.2),
        video("天降之物 NCOP.mkv", 0.1, attachment=True),
        video("天降之物 [01-12].mkv", 12.0),
    ]
    plan = plan_backfill_files(local, videos)
    selected = {row["filename"] for row in plan["selected"]}
    assert selected == {"天降之物 - 02 [1080p].mkv"}
    assert plan["selected_tv"] == 1 and plan["selected_sp"] == 0
    assert plan["missing_labels"] == ["第2集"]
    assert plan["missing_unmatched"] == []
    assert plan["extra_labels"] == ["SP1"]
    assert plan["extras_skipped"] == 1
    assert plan["attachments_skipped"] == 1
    assert plan["collections_skipped"] == 1


def test_plan_local_complete_skips_extras_instead_of_fetching_them() -> None:
    local = item(present=[1, 2])
    videos = [
        video("天降之物 - 01.mkv"),
        video("天降之物 - 02.mkv"),
        video("天降之物 SP1.mkv"),
        video("天降之物 CM01.mkv"),
        video("天降之物 Menu.mkv"),
        video("天降之物 NCOP.mkv", attachment=True),
    ]
    plan = plan_backfill_files(local, videos)
    assert plan["selected"] == []
    assert plan["extras_skipped"] == 3
    assert plan["unknown_files"] == 0
    assert plan["attachments_skipped"] == 1


def test_plan_single_feature_movie_promotes_main_video_only() -> None:
    local = {
        "id": 8,
        "title": "天降之物 Final",
        "installment_kind": "movie",
        "summary": {"expected_count": 1},
        "episode_statuses": [{"episode": 1, "episode_kind": "tv", "status": "missing"}],
    }
    videos = [
        video("Heaven's Lost Property Final [Movie].mkv", 3.0),
        video("Heaven's Lost Property Final [CM01].mkv", 0.1),
        video("Heaven's Lost Property Final [SP1].mkv", 0.2),
        video("Heaven's Lost Property Final [NCOP].mkv", 0.1, attachment=True),
    ]
    plan = plan_backfill_files(local, videos)
    assert [row["filename"] for row in plan["selected"]] == ["Heaven's Lost Property Final [Movie].mkv"]
    assert plan["selected_unknown"] == 1
    assert plan["extras_skipped"] == 2


def test_choose_local_item_prefers_installment_with_missing_episodes() -> None:
    season_one = item(title="天降之物", present=list(range(1, 15)))
    season_two = item(title="天降之物f", missing=list(range(1, 13)), item_id=8)

    chosen, ambiguous = choose_local_item([season_one, season_two], "天降之物")

    assert chosen and chosen["id"] == 8
    assert ambiguous == []


def test_choose_local_item_ignores_extras_only_duplicate_subject() -> None:
    season_one = item(title="天降之物", present=list(range(1, 15)), item_id=1)
    main = item(title="天降之物f", present=list(range(1, 13)), item_id=2)
    duplicate = item(title="天降之物f", missing=list(range(1, 13)), item_id=3)
    for row in (main, duplicate):
        row["bangumi_tv"] = {"subject": {"id": 7150}}

    chosen, ambiguous = choose_local_item([season_one, main, duplicate], "天降之物")

    assert chosen and chosen["id"] == 1
    assert ambiguous == []


def test_plan_reports_missing_not_found_on_netdisk() -> None:
    local = item(present=[1], missing=[2, 3])
    plan = plan_backfill_files(local, [video("天降之物 - 01.mkv"), video("天降之物 - 02.mkv")])
    assert [row["filename"] for row in plan["selected"]] == ["天降之物 - 02.mkv"]
    assert plan["missing_unmatched_labels"] == ["第3集"]


def test_plan_local_complete_returns_no_files() -> None:
    local = item(present=[1, 2])
    plan = plan_backfill_files(
        local,
        [video("天降之物 - 01.mkv"), video("天降之物 - 02.mkv"), video("NCOP.mkv", attachment=True)],
    )
    assert plan["selected"] == []
    assert plan["missing_unmatched"] == []
    assert plan["attachments_skipped"] == 1


def test_plan_without_local_statuses_takes_all_non_attachment_videos() -> None:
    plan = plan_backfill_files({"id": 7, "title": "天降之物"}, [
        video("01.mkv"), video("02.mkv"), video("NCOP.mkv", attachment=True)
    ])
    assert [row["filename"] for row in plan["selected"]] == ["01.mkv", "02.mkv"]


def _execute(tool_results: dict[str, Any], *, local: dict[str, Any] | None = None):
    calls: list[tuple[str, dict[str, Any]]] = []

    def exec_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        calls.append((name, arguments))
        return tool_results[name]

    result = execute_quark_netdisk_backfill(
        "天降之物",
        catalog_items=[local or item(present=[1], missing=[2])],
        exec_tool=exec_tool,
    )
    return result, calls


def test_execute_returns_file_plan_for_llm_selection() -> None:
    tool_results = {
        "quark_netdisk_search": {"ok": True, "results": [
            {"folder": "天降之物", "path": "/天降之物", "videos": 4, "size_gb": 3.0}
        ]},
        "quark_netdisk_list": {"ok": True, "results": [
            video("天降之物 - 01 [1080p].mkv"),
            video("天降之物 - 02 [1080p].mkv"),
            video("天降之物 SP1 [1080p].mkv"),
            video("天降之物 NCOP.mkv", attachment=True),
        ]},
    }
    result, calls = _execute(tool_results)
    assert result["state"] == "plan_ready" and result["job_state"] == "succeeded"
    assert result["folder"] == "/天降之物"
    assert result["suggested_files"] == ["天降之物 - 02 [1080p].mkv"]
    by_name = {row["filename"]: row for row in result["files"]}
    assert by_name["天降之物 - 01 [1080p].mkv"]["status"] == "present"
    assert by_name["天降之物 - 02 [1080p].mkv"]["status"] == "missing"
    assert by_name["天降之物 SP1 [1080p].mkv"]["status"] == "extra"
    assert by_name["天降之物 NCOP.mkv"]["status"] == "attachment"
    assert all(name != "quark_netdisk_fetch" for name, _ in calls)
    assert "quark_netdisk_fetch" in result["answer"]


def test_execute_ambiguous_folder_asks_without_fetching() -> None:
    tool_results = {
        "quark_netdisk_search": {"ok": True, "results": [
            {"folder": "天降之物 计时的悲伤女神", "path": "/movie", "videos": 1},
            {"folder": "天降之物 剧场版", "path": "/movie2", "videos": 1},
        ]},
    }
    result, calls = _execute(tool_results)
    assert result["state"] == "needs_input"
    assert result["job_state"] == "failed"
    assert [name for name, _ in calls] == ["quark_netdisk_search"]
    assert "多个可能目录" in result["answer"]


def test_execute_without_local_item_does_not_search_or_fetch() -> None:
    tool_results: dict[str, Any] = {}
    calls: list[tuple[str, dict[str, Any]]] = []

    def exec_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        calls.append((name, arguments))
        return tool_results[name]

    result = execute_quark_netdisk_backfill("天降之物", catalog_items=[], exec_tool=exec_tool)
    assert result["state"] == "failed"
    assert calls == []
    assert "本地片库没有" in result["answer"]


def test_execute_local_complete_does_not_submit_fetch() -> None:
    tool_results = {
        "quark_netdisk_search": {"ok": True, "results": [
            {"folder": "天降之物", "path": "/天降之物", "videos": 5}
        ]},
        "quark_netdisk_list": {"ok": True, "results": [
            video("天降之物 - 01 [1080p].mkv"),
            video("天降之物 - 02 [1080p].mkv"),
            video("天降之物 SP1 [1080p].mkv"),
            video("天降之物 CM01 [1080p].mkv"),
            video("天降之物 Menu [1080p].mkv"),
        ]},
    }
    result, calls = _execute(tool_results, local=item(present=[1, 2]))
    assert result["state"] == "no_action" and result["job_state"] == "succeeded"
    assert "本地已经有 2 个" in result["answer"]
    assert "没有需要补取的缺失正片" in result["answer"]
    assert all(name != "quark_netdisk_fetch" for name, _ in calls)


def test_execute_fetch_permission_error_is_no_longer_part_of_plan() -> None:
    # The plan tool never submits a fetch; permission failures happen in the
    # separate quark_netdisk_fetch tool the model selects next.
    tool_results = {
        "quark_netdisk_search": {"ok": True, "results": [
            {"folder": "天降之物", "path": "/天降之物", "videos": 2}
        ]},
        "quark_netdisk_list": {"ok": True, "results": [
            video("天降之物 - 01 [1080p].mkv"),
            video("天降之物 - 02 [1080p].mkv"),
        ]},
    }
    result, calls = _execute(tool_results)
    assert result["state"] == "plan_ready"
    assert all(name != "quark_netdisk_fetch" for name, _ in calls)
