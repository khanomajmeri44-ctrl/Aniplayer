from __future__ import annotations

from ab_monitor.agents.harness import (
    ToolLoopBudget,
    dedupe_tool_specs,
    missing_required_arguments,
    parse_tool_arguments,
    research_budget,
    research_rounds,
    stage_conclusion,
)


def test_parse_tool_arguments_rejects_invalid_json_and_non_objects() -> None:
    arguments, error = parse_tool_arguments('{"query": "x"}')
    assert arguments == {"query": "x"} and error == ""

    arguments, error = parse_tool_arguments("{")
    assert arguments is None and "拒绝执行" in error

    arguments, error = parse_tool_arguments("[]")
    assert arguments is None and "JSON 对象" in error


def test_tool_loop_budget_caps_rounds_and_wall_clock() -> None:
    rounds = ToolLoopBudget(max_rounds=2, max_wall_seconds=3600)
    assert rounds.final_round(1) == (False, "")
    assert rounds.final_round(2) == (True, "rounds")

    wall = ToolLoopBudget(max_rounds=8, max_wall_seconds=0)
    assert wall.final_round(0) == (True, "wall_clock")


def test_tool_loop_budget_stops_after_two_no_progress_rounds() -> None:
    budget = ToolLoopBudget(max_rounds=8, max_wall_seconds=3600, no_progress_rounds=2)
    assert budget.observe(3) is False
    assert budget.observe(4) is False
    assert budget.observe(4) is False
    assert budget.observe(4) is True


def test_research_depth_maps_to_bounded_round_budget() -> None:
    assert research_rounds({"research_depth": "quick"}) == 3
    assert research_rounds({"research_depth": "standard"}) == 8
    assert research_rounds({"research_depth": "deep"}) == 12
    assert research_rounds({}) == 12
    assert research_rounds({"research_depth": "unknown"}) == 12
    assert research_budget({"research_depth": "quick"}) == (3, 60.0)
    assert research_budget({"research_depth": "standard"}) == (8, 150.0)
    assert research_budget({"research_depth": "deep"}) == (12, 240.0)
    assert research_budget({}) == (12, 240.0)


def test_dedupe_tool_specs_keeps_first_identical_call() -> None:
    specs = [
        {"cache_key": "search:a", "call_id": "1"},
        {"cache_key": "search:b", "call_id": "2"},
        {"cache_key": "search:a", "call_id": "3"},
    ]
    unique, duplicates = dedupe_tool_specs(specs)
    assert [spec["call_id"] for spec in unique] == ["1", "2"]
    assert duplicates == 1


def test_missing_required_arguments_is_checked_before_execution() -> None:
    schema = {"required": ["url", "title", "count"]}
    assert missing_required_arguments(schema, {"url": "https://x", "title": "t", "count": 0}) == []
    assert missing_required_arguments(schema, {"url": "", "title": "t"}) == ["url", "count"]
    assert missing_required_arguments({}, {"anything": 1}) == []


def test_stage_conclusion_prefers_model_text_and_ignores_json() -> None:
    assert stage_conclusion(
        labels=["检索作品资料"], new_items=2, model_text="已确认两部候选，继续核对本地。"
    ) == "已确认两部候选，继续核对本地。"
    recap = stage_conclusion(
        labels=["检索作品资料", "核对本地片库"], new_items=0, errors=1, continuing=False
    )
    assert "检索作品资料" in recap and "没有新增资料" in recap and "1 项返回异常" in recap
    assert recap.endswith("开始整理结论。")
    assert stage_conclusion(
        labels=["检索作品资料"], model_text='{"answer": "不应展示"}'
    ).startswith("已完成检索作品资料")
