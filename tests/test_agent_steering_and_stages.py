"""Regression tests for mid-run user steering, stage milestone streaming, and on-demand visual interactivity."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ab_monitor.agents.harness import ToolLoopBudget
from ab_monitor.agents.intent_policy import looks_like_json_envelope, parse_autonomous_final_output
from ab_monitor.agents.prompts import build_autonomous_system_prompt
from ab_monitor.agents.steering import (
    RunSteeringInbox,
    build_requirement_stage,
    build_stage_outcome,
    extract_interim_stage_text,
    extract_round_highlights,
    format_plan_stage,
    submit_run_interjection,
)
from ab_monitor.agents.visual_tools import RenderUITool
from ab_monitor.repositories.state import StateRepository


def _repo(tmp_path: Path) -> StateRepository:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    return repo


def test_submit_run_interjection_validates_owner_state_and_persists_message(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    thread = repo.create_agent_thread("u1", "找恋爱番")
    run, _ = repo.create_agent_run(thread["id"], "u1", "act-1", "推荐几部恋爱喜剧")
    repo.update_agent_run(run["id"], status="researching", mode="autonomous")

    ok = submit_run_interjection(repo, run_id=run["id"], owner_id="u1", content="只要近三年且已完结的")
    assert ok["ok"] is True
    assert ok["message"]["role"] == "user"
    assert ok["message"]["content"] == "只要近三年且已完结的"
    assert ok["message"]["payload"]["interject_run_id"] == run["id"]
    assert ok["message"]["payload"]["steering"] is True
    assert any(entry.get("kind") == "steering" for entry in (ok["run"]["result"].get("log") or []))

    # Other owner cannot steer.
    forbidden = submit_run_interjection(repo, run_id=run["id"], owner_id="u2", content="改方向")
    assert forbidden["ok"] is False
    assert forbidden["status_code"] == 404

    # Empty text rejected.
    empty = submit_run_interjection(repo, run_id=run["id"], owner_id="u1", content="   ")
    assert empty["ok"] is False
    assert empty["status_code"] == 400

    # Completed run cannot be steered.
    repo.update_agent_run(run["id"], status="completed")
    finished = submit_run_interjection(repo, run_id=run["id"], owner_id="u1", content="再加一部")
    assert finished["ok"] is False
    assert finished["status_code"] == 409


def test_steering_inbox_drains_once_injects_conversation_and_relieves_budget(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    thread = repo.create_agent_thread("u1", "下载老番")
    run, _ = repo.create_agent_run(thread["id"], "u1", "act-2", "下载某部番剧")
    repo.update_agent_run(run["id"], status="researching", mode="autonomous")
    submit_run_interjection(repo, run_id=run["id"], owner_id="u1", content="只要简中合集，不要生肉")

    inbox = RunSteeringInbox(repository=repo, thread_id=thread["id"], owner_id="u1", run_id=run["id"])
    conversation: list[dict[str, Any]] = [{"role": "user", "content": "下载某部番剧"}]
    budget = ToolLoopBudget(max_rounds=6, no_progress=1, last_progress=1)
    events: list[tuple[str, str]] = []
    stages: list[tuple[str, int]] = []

    count = inbox.apply_to_conversation(
        conversation,
        round_no=2,
        budget=budget,
        on_event=lambda k, t: events.append((k, t)),
        emit_stage=lambda t, r: stages.append((t, r)),
    )
    assert count == 1
    assert "只要简中合集，不要生肉" in conversation[-1]["content"]
    assert budget.no_progress == 0
    assert any(kind == "steering" for kind, _ in events)
    assert stages and "已调整方向" in stages[0][0]

    # Second poll without new interjections is a no-op.
    assert inbox.apply_to_conversation(conversation, round_no=3) == 0


def test_stage_outcome_and_round_highlights_produce_concrete_milestones() -> None:
    highlights = extract_round_highlights(
        [{"name": "search_bangumi", "label": "检索 Bangumi"}, {"name": "render_ui", "label": "生成卡片"}],
        [
            {"ok": True, "results": [{"name_cn": "跃动青春"}, {"name_cn": "堀与宫村"}]},
            {"ok": True, "title": "恋爱喜剧精选"},
        ],
    )
    assert any("《跃动青春》" in item and "《堀与宫村》" in item for item in highlights)
    assert any("恋爱喜剧精选" in item for item in highlights)

    # Model's own natural prose wins and strips code fences.
    prose = build_stage_outcome(
        labels=["检索 Bangumi"],
        model_text="已筛出《跃动青春》和《堀与宫村》，接下来核对本地片库是否已收藏。",
        highlights=highlights,
        continuing=True,
    )
    assert prose.startswith("已筛出《跃动青春》")

    # Raw JSON draft never leaks into stage outcome; falls back to concrete highlights.
    fallback = build_stage_outcome(
        labels=["检索 Bangumi"],
        model_text='{"answer":"draft"}',
        highlights=highlights,
        continuing=True,
    )
    assert "{" not in fallback
    assert "《跃动青春》" in fallback

    req = build_requirement_stage({"search_terms": ["恋爱喜剧"], "exclude_local": True, "min_rating": 7.5})
    assert "恋爱喜剧" in req and "排除片库已有" in req and "7.5" in req

    sig, steps, plan_text = format_plan_stage(
        [{"step": "搜索候选", "status": "completed"}, {"step": "核对本地片库", "status": "in_progress"}],
        None,
    )
    assert sig and steps and "✓搜索候选" in plan_text and "…核对本地片库" in plan_text


def test_prompts_and_render_ui_guide_stage_reporting_steering_and_ondemand_interactivity() -> None:
    prompt = build_autonomous_system_prompt()
    assert "阶段性成果汇报" in prompt
    assert "用户执行中插话调整方向" in prompt
    assert "按需交互原则" in prompt
    assert "不要强行塞入无实际用途的按钮" in prompt
    assert "交互按需添加" in RenderUITool.spec.description


def test_parse_autonomous_final_output_preserves_domain_json_and_fenced_json_with_prose() -> None:
    import json as _json

    class _Client:
        @staticmethod
        def parse_json_content(text: str) -> dict[str, Any]:
            cleaned = text.strip()
            if cleaned.startswith("```"):
                lines = cleaned.splitlines()
                cleaned = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
            parsed = _json.loads(cleaned)
            if not isinstance(parsed, dict):
                raise ValueError("not dict")
            return parsed

    client = _Client()

    # 1. Standalone user-facing JSON (e.g. custom theme JSON) must NOT be mistaken for an empty envelope.
    theme_only = '{"name":"谷歌蓝","mode":"light","primary":"#1A73E8","bg":"#FFFFFF"}'
    val1, att1 = parse_autonomous_final_output(client, theme_only)
    assert att1 is False
    assert val1 == {"answer": theme_only, "items": []}

    # 2. Leading user-facing JSON followed by trailing contract lines (exact production failure shape).
    theme_plus_prose = '{"name":"谷歌蓝","primary":"#1A73E8","cardRadius":12}\n\n启动图：blue\n字体：rounded'
    val2, att2 = parse_autonomous_final_output(client, theme_plus_prose)
    assert att2 is False
    assert val2 == {"answer": theme_plus_prose, "items": []}

    # 3. Fenced JSON block followed by prose.
    fenced_plus_prose = '```json\n{"name":"谷歌蓝","primary":"#1A73E8"}\n```\n\n启动图：blue\n字体：rounded'
    assert looks_like_json_envelope(fenced_plus_prose) is False
    val3, att3 = parse_autonomous_final_output(client, fenced_plus_prose)
    assert att3 is False
    assert val3 == {"answer": fenced_plus_prose, "items": []}

    # 4. Real agent protocol envelope still parses normally as structured JSON.
    envelope = '{"answer":"给你配好了谷歌风格主题","items":[]}'
    val4, att4 = parse_autonomous_final_output(client, envelope)
    assert att4 is True
    assert val4 == {"answer": "给你配好了谷歌风格主题", "items": []}

    # 5. Truncated/broken agent envelope still returns (None, True) so repair runs.
    val5, att5 = parse_autonomous_final_output(client, '{"answer":"unterminated')
    assert att5 is True
    assert val5 is None


def test_extract_interim_stage_text_promotes_prose_and_skips_json_or_fences() -> None:
    assert extract_interim_stage_text("先查一下 Bangumi 和本地片库，看看有哪些近五年已完结的高分恋爱喜剧。") == (
        "先查一下 Bangumi 和本地片库，看看有哪些近五年已完结的高分恋爱喜剧。"
    )
    assert extract_interim_stage_text("好的，我先试试这条全季合集种子。\n```json\n{\"a\":1}\n```") == (
        "好的，我先试试这条全季合集种子。"
    )
    assert extract_interim_stage_text('{"answer":"draft"}') == ""
    assert extract_interim_stage_text("```json\n{\"name\":\"test\"}\n```") == ""
    assert extract_interim_stage_text("嗯") == ""
