"""Regression tests for visualization bug fixes and agent harness optimizations."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.agents.completion import CompletionReview, completion_correction, completion_review_prompt
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.agents.intent_policy import (
    build_autonomous_history_turns,
    build_autonomous_run_intent,
    enforce_response_mode_guards,
    explicit_action_query,
    parse_autonomous_final_output,
    reconcile_filtered_answer,
)
from ab_monitor.agents.run_scope import scope_denial
from ab_monitor.agents.ui_schema import normalize_ui_document
from ab_monitor.agents.visual_policy import (
    explicit_visual_query,
    format_render_ui_tool_reply,
    normalize_render_ui_arguments,
    synthesize_fallback_ui_documents,
    upsert_ui_document,
)
from ab_monitor.agents.visual_tools import RenderUITool
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService
from agent_test_support import AutonomousMonitor, FakeLegacy, runtime_with_jobs


def _public_url(value: str) -> str:
    if not value.startswith("https://"):
        raise ValueError("private")
    return value


def test_explicit_visual_and_action_queries_never_route_to_conversation_only() -> None:
    assert explicit_visual_query("生成可视化卡片") is True
    assert explicit_visual_query("把刚才推荐的做成评分对比图") is True
    assert explicit_visual_query("用卡片展示这几部作品") is True
    assert explicit_visual_query("为什么显卡驱动卡死了") is False

    guarded_visual = enforce_response_mode_guards(
        {"response_mode": "creative", "conversation_only": True, "needs_clarification": True},
        "生成可视化卡片",
    )
    assert guarded_visual["response_mode"] == "lookup"
    assert guarded_visual["conversation_only"] is False
    assert guarded_visual["needs_clarification"] is False

    guarded_web = enforce_response_mode_guards(
        {"response_mode": "chat", "conversation_only": True},
        "帮我上网查一下2025年口碑最好的校园恋爱番",
    )
    assert guarded_web["response_mode"] == "lookup"
    assert guarded_web["conversation_only"] is False

    assert explicit_action_query("刷新一下片库") is True
    assert explicit_action_query("为什么片库没刷新") is False
    guarded_action = enforce_response_mode_guards(
        {"response_mode": "chat", "conversation_only": True},
        "刷新一下片库",
    )
    assert guarded_action["response_mode"] == "action"
    assert guarded_action["conversation_only"] is False


def test_universal_tool_autonomy_contracts_unblock_general_web_search() -> None:
    from ab_monitor.agents.builtin_tools import ReadWebPageTool, SearchWebTool
    from ab_monitor.agents.prompts import build_autonomous_system_prompt
    from ab_monitor.agents.tool_labels import AGENT_TOOL_LABELS

    assert "通用联网搜索" in SearchWebTool.spec.description
    assert "公开网页" in ReadWebPageTool.spec.description
    assert AGENT_TOOL_LABELS["search_web"] == "联网搜索"
    assert AGENT_TOOL_LABELS["read_web_page"] == "读取公开网页"
    system = build_autonomous_system_prompt()
    assert "自主规划与全工具协作" in system
    assert "update_plan" in system
    assert "「某类任务只能用某几个工具」的限制" in system


def test_render_ui_is_allowed_in_local_only_and_followup_run_scopes() -> None:
    assert scope_denial("render_ui", {}, {"local_only": True}) == ""
    assert scope_denial("render_ui", {}, {"followup": True}) == ""


def test_ui_schema_proxies_state_images_and_allows_templated_external_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ab_monitor.agents.ui_schema.validate_public_url", _public_url)
    doc = {
        "version": 1,
        "title": "恋爱番推荐",
        "state": {
            "items": [
                {
                    "id": 51,
                    "title": "CLANNAD",
                    "cover": "https://lain.bgm.tv/pic/cover/l/28/38/51.jpg",
                    "bad_cover": "http://127.0.0.1/secret.png",
                }
            ]
        },
        "root": {
            "type": "grid",
            "columns": 2,
            "children": [
                {
                    "type": "card",
                    "each": {"items": "{{ state.items }}", "as": "it"},
                    "title": "{{ it.title }}",
                    "children": [
                        {"type": "img", "src": "{{ it.cover }}", "alt": "封面"},
                        {"type": "tag", "label": "8.4 分", "tone": "info"},
                        {
                            "type": "btn",
                            "label": "Bangumi",
                            "action": {"type": "open", "url": "https://bangumi.tv/subject/{{ it.id }}"},
                        },
                    ],
                }
            ],
        },
    }
    normalized = normalize_ui_document(doc)
    state_item = normalized["state"]["items"][0]
    assert state_item["cover"].startswith("/api/v1/agent/ui/image?url=")
    # Unsafe host in interpolated external URL is rejected; safe host is preserved.
    card = normalized["root"]["children"][0]
    assert card["props"]["title"] == "{{ it.title }}"
    assert card["children"][0]["type"] == "image"
    assert card["children"][0]["props"]["src"] == "{{ it.cover }}"
    assert card["children"][1]["type"] == "badge"
    assert card["children"][2]["type"] == "button"
    assert card["children"][2]["action"] == {
        "type": "external",
        "href": "https://bangumi.tv/subject/{{ it.id }}",
    }

    bad_host_doc = {
        "version": 1,
        "root": {
            "type": "button",
            "props": {"label": "evil"},
            "action": {"type": "external", "href": "https://{{ state.host }}/x"},
        },
    }
    assert "action" not in normalize_ui_document(bad_host_doc)["root"]

    private_state_doc = {
        "version": 1,
        "state": {"cover": "http://127.0.0.1/secret.png"},
        "root": {"type": "text", "text": "ok"},
    }
    assert normalize_ui_document(private_state_doc)["state"]["cover"] == ""


def test_render_ui_accepts_unwrapped_document_and_json_string() -> None:
    raw = {"version": 1, "title": "测试卡片", "root": {"type": "text", "text": "你好"}}
    assert normalize_render_ui_arguments(raw) == {"document": raw}
    assert normalize_render_ui_arguments({"document": json.dumps(raw, ensure_ascii=False)}) == {"document": raw}

    tool = RenderUITool(lambda value, limit: str(value or "")[:limit])
    ctx = AgentToolContext(runtime=Any, seen={})  # type: ignore[arg-type]
    res = tool.execute(raw, ctx)
    assert res["ok"] is True
    assert res["ui"]["root"]["props"]["text"] == "你好"


def test_title_normalization_preserves_natural_answer() -> None:
    original = "给你挑了三部高口碑恋爱番，点卡片可以直接看详情或下载～"
    raw_items = [{"title": "CLANNAD -クラナド-", "bangumi_subject_id": 51}]
    items = [{"title": "CLANNAD", "bangumi_subject_id": 51, "reason": "经典催泪"}]
    assert reconcile_filtered_answer(
        answer=original, raw_items=raw_items, items=items, unverified=0, stage_drops=[], has_ui=True,
    ) == original


def test_completion_prompts_avoid_false_positives_and_prevent_draft_reference() -> None:
    from ab_monitor.agents.prompts import AGENT_INTENT_SYSTEM_PROMPT

    prompt = completion_review_prompt()["content"]
    assert "条件式征询" in prompt
    assert "只读查询" in prompt
    assert "既有订阅" in prompt
    assert "为什么这周没更新" in AGENT_INTENT_SYSTEM_PROMPT
    correction = completion_correction(CompletionReview("needs_tools", reason="测试"), wording_only=True)
    assert "并未发送给用户" in correction
    assert "更正一下" in correction


def test_explicit_visual_followup_nudges_model_and_uses_previous_candidates(tmp_path: Path) -> None:
    """Reproduces production bug: user says '生成可视化卡片' after recommendations."""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    seen_prompts: list[str] = []

    class VisualFollowupAI:
        def __init__(self) -> None:
            self.calls = 0

        def available(self) -> bool:
            return True

        def chat_json(self, messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            text = " ".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
            if "条件解析器" in text:
                # Even if the intent model misclassifies it as creative/conversation_only,
                # enforce_response_mode_guards must override to lookup + tool loop!
                return {
                    "search_terms": ["恋爱"], "genres": ["恋爱"], "exclude": [],
                    "response_mode": "creative", "conversation_only": True,
                    "status_query": False, "research_depth": "quick", "needs_clarification": False,
                }
            if "完成校验器" in text:
                return {"claims_action": False, "promises_future_action": False, "reason": "ok"}
            return {"answer": "不该进直接对话模式"}

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            seen_prompts.append(json.dumps(messages, ensure_ascii=False))
            if self.calls == 1:
                # First try: model forgets render_ui and returns plain text.
                return {"role": "assistant", "content": json.dumps({"answer": "卡片文案...", "items": []}, ensure_ascii=False)}
            if self.calls == 2 and tools:
                # After visual nudge, model calls render_ui.
                doc = {
                    "version": 1,
                    "title": "冬日恋爱番推荐",
                    "root": {
                        "type": "grid",
                        "props": {"columns": 2},
                        "children": [{"type": "card", "props": {"title": "CLANNAD"}, "children": [{"type": "text", "props": {"text": "8.4 分经典"}}]}],
                    },
                }
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "ui-call-1", "type": "function",
                        "function": {"name": "render_ui", "arguments": json.dumps({"document": doc}, ensure_ascii=False)},
                    }],
                }
            return {"role": "assistant", "content": json.dumps({"answer": "恋爱番推荐卡片做好啦～", "items": []}, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = AutonomousMonitor({"answer": "ok"})
    monitor.model = VisualFollowupAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    # Seed a completed previous run with verified items in the same thread.
    thread = service.create_thread("owner", "有没有什么好看的恋爱番")
    prev_run, _created = repository.create_agent_run(thread["id"], "owner", "prev-key", "有没有什么好看的恋爱番")
    repository.update_agent_run(
        prev_run["id"],
        status="completed",
        mode="json_plan+autonomous",
        result={
            "answer": "推荐 CLANNAD",
            "items": [{
                "key": "bangumi:51", "title": "CLANNAD", "year": 2007,
                "rating_score": 8.4, "rating_total": 28562,
                "cover": "/api/v1/media/image?purpose=mikan&url=https%3A%2F%2Flain.bgm.tv%2Fpic%2Fcover%2Fl%2F51.jpg",
                "reason": "Key社催泪神作", "bangumi_subject_id": 51, "locally_available": False,
            }],
        },
    )

    queued = service.enqueue({"id": "owner", "username": "owner"}, "生成可视化卡片", thread_id=thread["id"], action_key="vis-1")
    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run is not None and run["status"] == "completed"
    assert run["result"]["ui"] and run["result"]["ui"][0]["title"] == "冬日恋爱番推荐"
    assert "上一轮已核验候选" in seen_prompts[0]
    assert "CLANNAD" in seen_prompts[0]
    msg = repository.list_agent_messages(thread["id"], "owner")[-1]
    assert msg["payload"]["ui"][0]["title"] == "冬日恋爱番推荐"


def test_fallback_ui_synthesis_renders_cards_when_model_skips_render_ui() -> None:
    docs = synthesize_fallback_ui_documents(
        items=[
            {
                "title": "CLANNAD",
                "original_title": "CLANNAD -クラナド-",
                "year": 2007,
                "rating_score": 8.4,
                "rating_total": 28562,
                "cover": "/api/v1/media/image?purpose=mikan&url=https%3A%2F%2Flain.bgm.tv%2F51.jpg",
                "reason": "Key 社催泪经典",
                "bangumi_subject_id": 51,
                "locally_available": False,
            },
            {
                "title": "月色真美",
                "year": 2017,
                "rating_score": 8.1,
                "rating_total": 12000,
                "cover": "/static/monitor-hero.png",
                "reason": "细腻纯爱校园番",
                "bangumi_subject_id": 205917,
                "locally_available": True,
                "local_bangumi_id": 42,
            },
        ],
        query="推荐恋爱番",
    )
    assert len(docs) == 1
    grid = docs[0]["root"]
    assert grid["type"] == "grid"
    assert len(grid["children"]) == 2
    first_buttons = grid["children"][0]["children"][-1]["children"]
    assert first_buttons[0]["action"] == {"type": "send", "message": "帮我下载《CLANNAD》"}
    assert first_buttons[1]["action"] == {"type": "external", "href": "https://bangumi.tv/subject/51"}
    second_buttons = grid["children"][1]["children"][-1]["children"]
    assert second_buttons[0]["action"] == {"type": "navigate", "path": "/library/42"}


def test_final_round_wording_repair_rescues_budget_exhausted_status_query(tmp_path: Path) -> None:
    """Reproduces production crash on '学生会也有洞为什么这周没更新' at quick round limit."""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    class StatusExhaustedAI:
        def __init__(self) -> None:
            self.tool_rounds = 0
            self.final_calls = 0

        def available(self) -> bool:
            return True

        def chat_json(self, messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            text = " ".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
            if "条件解析器" in text:
                return {
                    "search_terms": ["学生会也有洞"], "genres": [], "exclude": [],
                    "response_mode": "lookup", "conversation_only": False,
                    "status_query": True, "research_depth": "quick", "needs_clarification": False,
                }
            if "完成校验器" in text:
                # Reject the first draft, accept the repaired wording.
                flagged = "之后会自动帮你追" in text
                return {"claims_action": False, "promises_future_action": flagged, "reason": "自动承诺" if flagged else "ok"}
            return {"answer": "ok"}

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.tool_rounds += 1
                return {
                    "role": "assistant", "content": "",
                    "tool_calls": [{
                        "id": f"s-{self.tool_rounds}", "type": "function",
                        "function": {"name": "search_local_library", "arguments": json.dumps({"query": f"学生会{self.tool_rounds}"})},
                    }],
                }
            self.final_calls += 1
            if self.final_calls == 1:
                return {"role": "assistant", "content": json.dumps({"answer": "这周官方暂停放送，之后会自动帮你追。", "items": []}, ensure_ascii=False)}
            return {"role": "assistant", "content": json.dumps({"answer": "查了一下，片库已有第 8 集，本周官方暂无新放送。", "items": []}, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = AutonomousMonitor({"answer": "ok"})
    monitor.model = StatusExhaustedAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service._agent_exec_tool = lambda name, args, seen, **_kw: {"ok": True, "results": []}  # type: ignore[method-assign]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "学生会也有洞为什么这周没更新", action_key="status-rescue")
    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run is not None and run["status"] == "completed"
    assert "本周官方暂无新放送" in run["result"]["answer"]
    assert monitor.model.final_calls == 2


def test_autonomous_intent_history_prose_and_streaming_bypass_dead_framework() -> None:
    from ab_monitor.services.agent import _extract_streaming_answer

    intent, mode = build_autonomous_run_intent(query="你好呀")
    assert mode == "autonomous"
    assert intent["conversation_only"] is False
    assert intent["research_depth"] == "autonomous"
    assert intent["response_mode"] == "autonomous"

    action_intent, action_mode = build_autonomous_run_intent(query="帮我刷新一下片库")
    assert action_mode == "autonomous"
    assert action_intent["response_mode"] == "action"

    local_intent, _ = build_autonomous_run_intent(query="只看本地片库里有什么番", local_search=True)
    assert local_intent["local_only"] is True
    assert local_intent["exclude_local"] is False

    open_local_intent, _ = build_autonomous_run_intent(query="我本地片库里有什么番", local_search=True)
    assert open_local_intent["local_only"] is False

    turns = build_autonomous_history_turns(
        [
            {"role": "user", "content": "推荐两部校园恋爱番"},
            {"role": "assistant", "content": "推荐《月色真美》和《堀与宫村》"},
            {"role": "user", "content": "  把它做成  可视化卡片 "},
        ],
        current_query="把它做成 可视化卡片",
    )
    assert turns == [
        {"role": "user", "content": "推荐两部校园恋爱番"},
        {"role": "assistant", "content": "推荐《月色真美》和《堀与宫村》"},
    ]

    class _Parser:
        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    # Natural Markdown prose is accepted directly without JSON parsing crash.
    parsed, attempted_json = parse_autonomous_final_output(_Parser(), "你好！我是小寻，有什么想找的番随时告诉我～")
    assert attempted_json is False
    assert parsed == {"answer": "你好！我是小寻，有什么想找的番随时告诉我～", "items": []}

    # Valid JSON is parsed cleanly.
    parsed_json, attempted_json = parse_autonomous_final_output(_Parser(), '{"answer": "ok", "items": []}')
    assert attempted_json is True
    assert parsed_json == {"answer": "ok", "items": []}

    # Broken JSON envelope signals repair.
    broken, attempted_json = parse_autonomous_final_output(_Parser(), '{"answer": "broken')
    assert attempted_json is True
    assert broken is None

    # Streaming helper emits plain Markdown directly as well as JSON answer strings.
    assert _extract_streaming_answer("先帮你查一下最新消息～") == "先帮你查一下最新消息～"
    assert _extract_streaming_answer('{"answer": "流式输出测试\\n第二行"}') == "流式输出测试\n第二行"


def test_run_job_enters_autonomous_loop_directly_without_intent_prerouter(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    class DirectAutonomousAI:
        def __init__(self) -> None:
            self.chat_json_calls = 0
            self.chat_tools_calls = 0
            self.saw_tools: list[str] = []

        def available(self) -> bool:
            return True

        def chat_json(self, messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            text = " ".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
            if "条件解析器" in text:
                self.chat_json_calls += 1
                raise AssertionError("legacy _intent pre-router must not run in autonomous mode")
            return {"claims_action": False, "promises_future_action": False, "reason": "ok"}

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            self.chat_tools_calls += 1
            if tools:
                self.saw_tools = [str(t["function"]["name"]) for t in tools if isinstance(t, dict)]
            # Model autonomously decides a greeting needs zero tool calls and replies in natural prose.
            return {"role": "assistant", "content": "你好呀！我是小寻，今天想聊点什么或找什么番？"}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = AutonomousMonitor({"answer": "ok"})
    ai = DirectAutonomousAI()
    monitor.model = ai
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "你好呀", action_key="auto-greeting")
    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run is not None and run["status"] == "completed"
    assert run["mode"] == "autonomous"
    assert "你好呀" in run["result"]["answer"]
    assert ai.chat_json_calls == 0
    assert ai.chat_tools_calls == 1
    assert {"update_plan", "search_web", "render_ui", "search_local_library"}.issubset(set(ai.saw_tools))


def test_large_render_ui_returns_compact_reply_and_deduplicates_duplicate_cards(tmp_path: Path) -> None:
    """Reproduces prod run SZgPj4fvG3aZNvrsYTyUQ-NL where >3500-byte render_ui triggered
    _fit_tool_result truncation ('请缩小查询范围后重试'), causing a second duplicate card.
    """
    card_v1 = {
        "version": 1,
        "title": "🌸 恋爱番精选推荐",
        "state": {},
        "root": {
            "type": "grid",
            "id": "g1",
            "props": {"columns": 2},
            "children": [
                {
                    "type": "card",
                    "id": f"c{idx}",
                    "props": {"title": title},
                    "children": [
                        {"type": "text", "id": f"t{idx}", "props": {"text": "超长推荐理由" * 45}},
                        {
                            "type": "button",
                            "id": f"b{idx}",
                            "props": {"label": "去 Bangumi 看看"},
                            "action": {"type": "external", "href": f"https://bangumi.tv/subject/{100 + idx}"},
                        },
                    ],
                }
                for idx, title in enumerate(["辉夜大小姐想让我告白", "堀与宫村", "狼与香辛料", "人形电脑天使心"], start=1)
            ],
        },
    }
    card_v2_same_title = {
        "version": 1,
        "title": "🌸 恋爱番精选推荐",
        "state": {},
        "root": {
            "type": "grid",
            "id": "g2",
            "props": {"columns": 2},
            "children": [
                {"type": "card", "id": "c1", "props": {"title": "辉夜大小姐想让我告白"}, "children": []},
            ],
        },
    }
    card_v3_renamed_same_items = {
        "version": 1,
        "title": "恋爱番推荐清单",
        "state": {},
        "root": {
            "type": "grid",
            "id": "g3",
            "props": {"columns": 2},
            "children": [
                {"type": "card", "id": "c1", "props": {"title": "辉夜大小姐想让我告白"}, "children": []},
                {"type": "card", "id": "c2", "props": {"title": "堀与宫村"}, "children": []},
                {"type": "card", "id": "c3", "props": {"title": "狼与香辛料"}, "children": []},
            ],
        },
    }
    distinct_chart = {
        "version": 1,
        "title": "评分对比图",
        "state": {},
        "root": {"type": "chart", "id": "ch1", "props": {"kind": "bar", "data": [{"label": "A", "y": 8.4}]}},
    }

    # Unit check: compact reply strips giant ui tree and never trips 3500-char truncation.
    compact = format_render_ui_tool_reply({"ok": True, "ui": card_v1, "title": "🌸 恋爱番精选推荐"}, ui_count=1)
    assert "ui" not in compact
    assert compact["rendered"] is True
    assert "无需重复调用 render_ui" in compact["message"]
    assert len(json.dumps(compact, ensure_ascii=False)) < 400

    # Unit check: upsert replaces same-title and >=60% overlapping retitled cards, keeps distinct chart.
    docs = upsert_ui_document([], card_v1)
    docs = upsert_ui_document(docs, card_v2_same_title)
    assert len(docs) == 1 and docs[0]["root"]["id"] == "g2"
    docs = upsert_ui_document([card_v1], card_v3_renamed_same_items)
    assert len(docs) == 1 and docs[0]["title"] == "恋爱番推荐清单"
    docs = upsert_ui_document(docs, distinct_chart)
    assert len(docs) == 2

    # E2E check through run_job: large >3500-byte render_ui returns compact tool message,
    # and even a second same-title render_ui call replaces rather than duplicates.
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    observed_tool_replies: list[str] = []

    class DoubleRenderAI:
        def __init__(self) -> None:
            self.round = 0

        def available(self) -> bool:
            return True

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {"claims_action": False, "promises_future_action": False, "reason": "ok"}

        def chat_tools(self, messages: Any, _tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            for msg in messages:
                if isinstance(msg, dict) and msg.get("role") == "tool":
                    observed_tool_replies.append(str(msg.get("content") or ""))
            self.round += 1
            if self.round == 1:
                assert len(json.dumps(card_v1, ensure_ascii=False)) > 1_000
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "r1",
                        "type": "function",
                        "function": {"name": "render_ui", "arguments": json.dumps({"document": card_v1}, ensure_ascii=False)},
                    }],
                }
            if self.round == 2:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "r2",
                        "type": "function",
                        "function": {"name": "render_ui", "arguments": json.dumps({"document": card_v2_same_title}, ensure_ascii=False)},
                    }],
                }
            return {"role": "assistant", "content": "挑好啦，都在下面这张精选卡片里～"}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = AutonomousMonitor({"answer": "ok"})
    monitor.model = DoubleRenderAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "有没有什么好看的恋爱番", action_key="dedupe-ui")
    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run is not None and run["status"] == "completed"
    assert len(run["result"]["ui"]) == 1
    assert run["result"]["ui"][0]["title"] == "🌸 恋爱番精选推荐"
    assert observed_tool_replies
    assert all("请缩小查询范围后重试" not in reply for reply in observed_tool_replies)
    assert any("无需重复调用 render_ui" in reply for reply in observed_tool_replies)


def test_harness_capability_ceilings_lifted_and_on_demand_completion_review() -> None:
    from ab_monitor.agents.completion import needs_semantic_completion_review, review_completion
    from ab_monitor.agents.harness import HARD_MAX_ROUNDS, research_budget
    from ab_monitor.agents.middleware import trim_oversized_tool_payload
    from ab_monitor.agents.model_calls import AGENT_FINAL_MAX_TOKENS, AGENT_STREAM_MAX_TOKENS
    from ab_monitor.services.agent import AGENT_TOOL_RESULT_CHARS

    # 1. Output token, tool-result, and autonomous loop budgets are lifted.
    assert AGENT_STREAM_MAX_TOKENS >= 8_000
    assert AGENT_FINAL_MAX_TOKENS >= 4_000
    assert AGENT_TOOL_RESULT_CHARS >= 12_000
    assert research_budget({"research_depth": "autonomous"}) == (16, 300.0)
    assert HARD_MAX_ROUNDS >= 24

    # 2. Oversized non-list tool payload (e.g. read_web_page / MCP) keeps real truncated content.
    article = {"ok": True, "url": "https://example.org/news", "title": "停播公告", "text": "官方宣布本周暂停放送。" + ("详情说明" * 2_000)}
    fitted = trim_oversized_tool_payload(article, cap=3_000)
    parsed = json.loads(fitted)
    assert len(fitted) <= 3_000
    assert parsed["ok"] is True
    assert parsed["truncated"] is True
    assert parsed["title"] == "停播公告"
    assert "官方宣布本周暂停放送" in parsed["text"]

    # 3. On-demand completion reviewer skips redundant LLM judge on pure Q&A/chat,
    #    but ALWAYS runs on action claims, future promises, mutations, or fail_closed.
    reviewer_calls = 0

    def counting_reviewer(_payload: str) -> dict[str, Any]:
        nonlocal reviewer_calls
        reviewer_calls += 1
        return {"claims_action": False, "promises_future_action": False, "reason": "ok"}

    assert needs_semantic_completion_review(answer="你好呀，我是小寻，今天想聊什么？", requires_tools=False, operations=[]) is False
    pure_chat = review_completion(
        query="你好",
        answer="你好呀，我是小寻，今天想聊什么？",
        requires_tools=False,
        successful_tools=[],
        operations=[],
        reviewer=counting_reviewer,
    )
    assert pure_chat.verdict == "accept"
    assert reviewer_calls == 0

    assert needs_semantic_completion_review(answer="已经扫描完成了", requires_tools=False, operations=[]) is True
    review_completion(
        query="刷新片库",
        answer="已经扫描完成了",
        requires_tools=False,
        successful_tools=[],
        operations=[],
        reviewer=counting_reviewer,
    )
    assert reviewer_calls == 1

    assert needs_semantic_completion_review(answer="稍后我会自动帮你下载", requires_tools=False, operations=[]) is True
    review_completion(
        query="帮我看下",
        answer="稍后我会自动帮你下载",
        requires_tools=False,
        successful_tools=[],
        operations=[],
        reviewer=counting_reviewer,
    )
    assert reviewer_calls == 2
