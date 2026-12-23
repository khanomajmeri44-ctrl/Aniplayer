"""Autonomous tool rounds, intent repair, streaming and completion."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import (
    AgentService,
)
from agent_test_support import (
    AutonomousMonitor,
    FakeLegacy,
    FakeMonitor,
    RomanceComedyMonitor,
    ScriptedToolsAI,
    _clean_text_for_tools,
    runtime_with_jobs,
)


def test_agent_autonomous_loop_researches_and_filters(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {
        "answer": "推荐《恋爱情结》，符合搞笑且有主线的要求。",
        "items": [
            {"title": "恋爱情结", "original_title": "ラブ★コン", "year": 2007, "rating": 8.0,
             "bangumi_subject_id": 1, "reason": "校园恋爱喜剧"},
            {"title": "辉夜大小姐想让我告白", "original_title": "", "year": 2019, "rating": 7.8,
             "bangumi_subject_id": 999, "reason": "幻觉条目"},
            {"title": "阿U 第一季", "original_title": "", "year": 2012, "rating": 4.9,
             "bangumi_subject_id": 2, "reason": "低于评分下限"},
        ],
    }
    monitor = AutonomousMonitor(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐搞笑的恋爱喜剧，评分 7 分以上", action_key="autonomous-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "completed"
    assert "autonomous" in str(run.get("mode"))
    assert monitor.model.tool_requests, "loop must issue at least one tool round"
    stats = run["result"]["retrieval_stats"]
    assert stats["autonomous"] is True
    assert stats["tool_calls"]["search_bangumi"] >= 1
    metrics = stats["tool_metrics"]["search_bangumi"]
    assert metrics["calls"] >= 1 and metrics["errors"] == 0 and metrics["ms"] >= 0
    titles = [item["title"] for item in run["result"]["items"]]
    assert titles == ["恋爱情结"]
    assert "恋爱情结" in run["result"]["answer"]
    message = repository.list_agent_messages(run["thread_id"], "owner")[-1]
    assert message["payload"]["items"][0]["bangumi_subject_id"] == 1


def test_quark_backfill_tool_returns_planner_files_through_real_registry(tmp_path: Path) -> None:
    """工具边界必须透传 planner 的 files/suggested, 不能投影回旧的 job 字段。"""
    from ab_monitor.agents.netdisk_backfill_tool import QuarkNetdiskBackfillTool

    class BackfillMonitor(FakeMonitor):
        def status_snapshot(self, *_args: Any) -> dict[str, Any]:
            return {
                "items": [{
                    "id": 7,
                    "title": "天降之物",
                    "episode_statuses": [
                        {"episode": 1, "episode_kind": "tv", "status": "complete", "playable": True, "local_files": 1},
                        {"episode": 2, "episode_kind": "tv", "status": "missing"},
                    ],
                    "bangumi_tv": {"subject": {"id": 2617, "name": "そらのおとしもの", "name_cn": "天降之物"}},
                }]
            }

    class FakeQuark:
        @staticmethod
        def settings() -> SimpleNamespace:
            return SimpleNamespace(enabled=True)

        @staticmethod
        def find_netdisk_dirs(query: str) -> list[dict[str, Any]]:
            assert "天降之物" in query
            return [{"folder": "天降之物", "path": "/天降之物", "videos": 2, "size_gb": 2.0}]

        @staticmethod
        def list_netdisk_videos(folder: str) -> list[dict[str, Any]]:
            assert folder == "/天降之物"
            return [
                {"filename": "天降之物 - 01.mkv", "size_gb": 1.0, "is_attachment": False},
                {"filename": "天降之物 - 02.mkv", "size_gb": 1.0, "is_attachment": False},
            ]

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=BackfillMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service.quark = FakeQuark()  # type: ignore[assignment]
    context = AgentToolContext(
        runtime=runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        service=service,
        user_id="owner",
        run_id="run-1",
        permissions=frozenset({"download.retry", "monitor.view"}),
    )

    result = QuarkNetdiskBackfillTool(_clean_text_for_tools).execute({"title": "天降之物"}, context)
    assert result["ok"] is True and result["state"] == "plan_ready"
    assert result["folder"] == "/天降之物"
    assert result["total_files"] == 2
    assert {row["filename"] for row in result["files"]} == {"天降之物 - 01.mkv", "天降之物 - 02.mkv"}
    assert result["suggested_files"] == ["天降之物 - 02.mkv"]
    assert "files" in result["message"]


def test_agent_invalid_tool_arguments_are_rejected_without_execution(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {"answer": "参数错误，已停止检索。", "items": []}

    class InvalidArgsAI(ScriptedToolsAI):
        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if tools:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "bad-args",
                            "type": "function",
                            "function": {"name": "search_bangumi", "arguments": "{"},
                        }
                    ],
                }
            return super().chat_tools(messages, tools, *args, **kwargs)

    monitor = AutonomousMonitor(final)
    monitor.model = InvalidArgsAI(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    calls: list[tuple[str, dict[str, Any]]] = []
    service._agent_exec_tool = lambda name, arguments, *_args, **_kwargs: (  # type: ignore[method-assign]
        calls.append((name, arguments)) or {"ok": True}
    )

    result = service._agentic_research(
        {"search_terms": ["测试"], "genres": [], "exclude": [], "local_only": False,
         "exclude_local": False, "conversation_only": False, "needs_clarification": False},
        "推荐测试作品",
        [],
    )

    assert calls == []
    assert result["answer"] == "参数错误，已停止检索。"


def test_write_tool_transient_error_is_not_retried(tmp_path: Path) -> None:
    final = {"answer": "取回提交失败，未重复提交。", "items": []}

    class WriteAI(ScriptedToolsAI):
        def __init__(self, payload: dict[str, Any]) -> None:
            super().__init__(payload)
            self.rounds = 0

        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if tools:
                self.rounds += 1
                if self.rounds == 1:
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "fetch", "type": "function",
                            "function": {
                                "name": "quark_netdisk_fetch",
                                "arguments": json.dumps({"folder": "/Show", "title": "Show", "files": ["01.mkv"]}),
                            },
                        }],
                    }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor(final)
    monitor.model = WriteAI(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    calls: list[str] = []
    service._agent_exec_tool = lambda name, *_args, **_kwargs: calls.append(name) or {  # type: ignore[method-assign]
        "ok": False, "error": "TimeoutError: timed out"
    }

    service._agentic_research(
        {"search_terms": ["Show"], "local_only": False, "exclude_local": False,
         "conversation_only": False, "needs_clarification": False, "research_depth": "quick"},
        "提交取回",
        [],
    )

    assert calls == ["quark_netdisk_fetch"]


def test_agent_validation_error_gets_a_correction_round(tmp_path: Path) -> None:
    final = {"answer": "已修正工具参数并完成检索。", "items": []}

    class CorrectingAI(ScriptedToolsAI):
        def __init__(self, payload: dict[str, Any]) -> None:
            super().__init__(payload)
            self.rounds = 0

        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if tools:
                self.rounds += 1
                if self.rounds == 1:
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "bad", "type": "function",
                            "function": {"name": "search_bangumi", "arguments": "{"},
                        }],
                    }
                if self.rounds == 2:
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "good", "type": "function",
                            "function": {"name": "search_bangumi", "arguments": json.dumps({"query": "测试"})},
                        }],
                    }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor(final)
    monitor.model = CorrectingAI(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    calls: list[str] = []
    service._agent_exec_tool = lambda name, *_args, **_kwargs: calls.append(name) or {"ok": True, "results": []}  # type: ignore[method-assign]

    result = service._agentic_research(
        {"search_terms": ["测试"], "local_only": False, "exclude_local": False,
         "conversation_only": False, "needs_clarification": False, "research_depth": "quick"},
        "推荐测试",
        [],
    )

    assert calls == ["search_bangumi"]
    assert result["retrieval_stats"]["tool_calls"]["search_bangumi"] == 1


def test_agent_missing_required_tool_arguments_are_rejected_without_execution(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {"answer": "参数不完整，已停止。", "items": []}

    class MissingArgsAI(ScriptedToolsAI):
        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if tools:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "missing-args",
                            "type": "function",
                            "function": {"name": "quark_fetch_download", "arguments": "{}"},
                        }
                    ],
                }
            return super().chat_tools(messages, tools, *args, **kwargs)

    monitor = AutonomousMonitor(final)
    monitor.model = MissingArgsAI(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    calls: list[tuple[str, dict[str, Any]]] = []
    service._agent_exec_tool = lambda name, arguments, *_args, **_kwargs: (  # type: ignore[method-assign]
        calls.append((name, arguments)) or {"ok": True}
    )

    result = service._agentic_research(
        {"search_terms": ["测试"], "genres": [], "exclude": [], "local_only": False,
         "exclude_local": False, "conversation_only": False, "needs_clarification": False},
        "取回测试资源",
        [],
    )

    assert calls == []
    assert result["answer"] == "参数不完整，已停止。"


def test_agent_repairs_empty_final_answer_once(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {"answer": "天降之物各季度已核对，缺少第二季第 3 集。", "items": []}

    class EmptyThenRepairAI:
        def __init__(self) -> None:
            self.tool_rounds = 0
            self.final_calls = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools and self.tool_rounds == 0:
                self.tool_rounds += 1
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "status-1",
                            "type": "function",
                            "function": {
                                "name": "search_bangumi",
                                "arguments": json.dumps({"query": "天降之物"}),
                            },
                        }
                    ],
                }
            self.final_calls += 1
            if self.final_calls == 1:
                return {"role": "assistant", "content": ""}
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = AutonomousMonitor(final)
    monitor.model = EmptyThenRepairAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    def fake_exec(name: str, arguments: dict[str, Any], seen: dict[str, set[int]], **_kwargs: Any) -> dict[str, Any]:
        seen["local"].add(1)
        return {"ok": True, "results": [{"title": "天降之物"}]}

    service._agent_exec_tool = fake_exec  # type: ignore[method-assign]

    result = service._agentic_research(
        {"search_terms": ["天降之物"], "genres": [], "exclude": [], "local_only": False,
         "exclude_local": False, "conversation_only": False, "needs_clarification": False},
        "天降之物几个季度都齐了吗",
        [],
    )

    assert result["answer"] == final["answer"]
    assert monitor.model.final_calls == 2


def test_agent_emits_stage_conclusions_between_tool_rounds(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {"answer": "推荐《恋爱情结》。", "items": []}
    monitor = AutonomousMonitor(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    events: list[tuple[str, str]] = []

    result = service._agentic_research(
        {"search_terms": ["恋爱喜剧"], "genres": [], "exclude": [], "local_only": False,
         "exclude_local": False, "conversation_only": False, "needs_clarification": False},
        "推荐搞笑的恋爱喜剧",
        [],
        on_event=lambda kind, text: events.append((kind, text)),
    )

    stage_events = [text for kind, text in events if kind == "stage"]
    assert stage_events[0].startswith("阶段 1 · 已确认需求")
    assert any(text.startswith("阶段 2 ·") for text in stage_events)
    assert result["stages"][0]["text"].startswith("已确认需求")
    payload = service._message_payload(result, "run")
    assert payload["stages"][0]["text"].startswith("已确认需求")


def test_agent_deduplicates_identical_tool_calls_within_a_round(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {"answer": "重复调用只执行一次。", "items": []}

    class DuplicateCallsAI:
        def __init__(self) -> None:
            self.rounds = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools and self.rounds == 0:
                self.rounds += 1
                call = {
                    "type": "function",
                    "function": {"name": "search_bangumi", "arguments": json.dumps({"query": "测试"})},
                }
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"id": "dup-1", **call}, {"id": "dup-2", **call}],
                }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = AutonomousMonitor(final)
    monitor.model = DuplicateCallsAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    calls: list[tuple[str, dict[str, Any]]] = []
    service._agent_exec_tool = lambda name, arguments, *_args, **_kwargs: (  # type: ignore[method-assign]
        calls.append((name, arguments)) or {"ok": True}
    )

    result = service._agentic_research(
        {"search_terms": ["测试"], "genres": [], "exclude": [], "local_only": False,
         "exclude_local": False, "conversation_only": False, "needs_clarification": False},
        "推荐测试作品",
        [],
    )

    stats = result["retrieval_stats"]
    assert [name for name, _arguments in calls] == ["search_bangumi"]
    assert stats["tool_calls"]["search_bangumi"] == 1
    assert stats["deduped_tool_calls"] == 1
    assert stats["stop_reason"] == "answered"
    assert stats["model_calls"] >= 2


def test_agent_llm_call_honors_deadline_before_request(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    class NeverCalledAI:
        def available(self) -> bool:
            return True

        def chat_tools(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise AssertionError("expired deadline must not issue a model request")

    monitor = AutonomousMonitor({"answer": "不应调用", "items": []})
    monitor.model = NeverCalledAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        service._agent_llm_call([], None, deadline=started - 1)
    assert time.monotonic() - started < 1


class EmptyAutonomousAI:
    """Returns a valid final JSON with no candidates and no tool calls."""

    def available(self) -> bool:
        return True

    def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "search_terms": ["测试番剧"],
            "genres": [],
            "exclude": [],
            "min_rating": None,
            "local_only": False,
            "exclude_local": False,
            "conversation_only": False,
            "needs_clarification": False,
        }

    def chat_tools(self, _messages: Any, _tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "role": "assistant",
            "content": json.dumps(
                {"answer": "没有找到这一集的可用资源。", "items": []}, ensure_ascii=False
            ),
        }

    def parse_json_content(self, content: str) -> dict[str, Any]:
        return json.loads(content)


class EmptyAutonomousMonitor(FakeMonitor):
    def __init__(self) -> None:
        super().__init__()
        self.model = EmptyAutonomousAI()

    def ai_client(self) -> EmptyAutonomousAI:
        return self.model


def test_backfill_agent_zero_candidates_marks_job_failed_not_completed(tmp_path: Path) -> None:
    """生产事故: 补全 run 0 候选却显示绿色「已完成」; 必须转为失败/待处理并保留重试语义。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = EmptyAutonomousMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    detail = {
        "bangumi_id": 7,
        "title": "测试番剧",
        "episode": "2",
        "episode_label": "2",
        "reason": "no_source",
        "reason_text": "当前订阅和 Mikan 其他字幕组都没有找到这一集",
        "stages": [
            {"key": "detect", "label": "检测缺失", "status": "success", "detail": "检测到缺失"},
            {"key": "source", "label": "订阅源", "status": "failed", "detail": "没有该集"},
            {"key": "agent", "label": "小寻检索", "status": "running", "detail": "正在检索"},
        ],
    }
    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "自动补全：片库 id=7《测试番剧》第 2 集缺失，当前订阅和 Mikan 其他字幕组都没有找到这一集。",
        action_key="backfill:7:2:1",
        hidden=True,
        job_title="缺集自动补全：《测试番剧》第 2 集",
        job_message="订阅源没有这一集，已交给小寻在后台检索。",
        job_extra={"backfill": detail, "mikan_bangumi_id": 7},
    )

    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    job = monitor.jobs[queued["job"]["id"]]
    assert job["status"] == "failed"
    assert "没有找到这一集" in job["message"]
    stages = {stage["key"]: stage for stage in job["backfill"]["stages"]}
    assert stages["agent"]["status"] == "failed"
    assert stages["manual"]["status"] == "pending"
    assert job["backfill"]["agent_outcome"]["resources"] == 0


def test_autonomous_progress_events_are_granular_and_persisted_live(tmp_path: Path) -> None:
    """当前进展: 轮次/参数粒度的事件必须进日志, 且每条事件即时落库。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    persist_calls: list[dict[str, Any]] = []
    real_update = repository.update_agent_run

    def counting_update(run_id: str, **values: Any) -> Any:
        result = values.get("result")
        if isinstance(result, dict) and result.get("partial"):
            persist_calls.append(result)
        return real_update(run_id, **values)

    repository.update_agent_run = counting_update  # type: ignore[method-assign]
    final = {
        "answer": "推荐《恋爱情结》，符合搞笑且有主线的要求。",
        "items": [
            {"title": "恋爱情结", "original_title": "ラブ★コン", "year": 2007, "rating": 8.0,
             "bangumi_subject_id": 1, "reason": "校园恋爱喜剧"},
        ],
    }
    runtime = runtime_with_jobs(repository=repository, monitor=AutonomousMonitor(final), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐搞笑的恋爱喜剧，评分 7 分以上", action_key="live-events")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    texts = [str(entry.get("text") or "") for entry in run["result"]["log"]]
    assert any("第 1 轮 · 正在结合已有资料思考下一步" in text for text in texts)
    assert any("第 1 轮 · 检索作品资料：恋爱喜剧" in text for text in texts)
    assert any("检索作品资料已返回" in text for text in texts)
    # 每条事件即时落库: 轮次开始/工具发出/工具返回各至少一次 partial 持久化。
    assert len(persist_calls) >= 3


def test_autonomous_streams_answer_prefix_into_run_record(tmp_path: Path) -> None:
    """流式输出: 最终回答以增量形式进入 run 记录的 stream_answer, 结果不受影响。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    persist_stream: list[str] = []
    real_update = repository.update_agent_run

    def counting_update(run_id: str, **values: Any) -> Any:
        result = values.get("result")
        if isinstance(result, dict) and result.get("partial") and result.get("stream_answer"):
            persist_stream.append(str(result["stream_answer"]))
        return real_update(run_id, **values)

    repository.update_agent_run = counting_update  # type: ignore[method-assign]

    full_json = json.dumps({
        "answer": "推荐《恋爱情结》，符合搞笑且有主线的要求。",
        "items": [
            {"title": "恋爱情结", "original_title": "ラブ★コン", "year": 2007, "rating": 8.0,
             "bangumi_subject_id": 1, "reason": "校园恋爱喜剧"},
        ],
    }, ensure_ascii=False)

    class StreamingAI(ScriptedToolsAI):
        def __init__(self) -> None:
            super().__init__({})
            self.delta_calls = 0

        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if tools:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "call-1", "type": "function",
                         "function": {"name": "search_bangumi", "arguments": json.dumps({"query": "恋爱喜剧"})}},
                    ],
                }
            return {"role": "assistant", "content": full_json}

        def chat_tools_stream(
            self, messages: Any, tools: Any, *args: Any,
            max_tokens: int = 1_400, enable_thinking: bool = False, on_delta: Any = None,
        ) -> dict[str, Any]:
            if tools:
                return self.chat_tools(messages, tools)
            accumulated = ""
            for size in (12, 40, len(full_json)):
                accumulated = full_json[:size]
                if on_delta:
                    self.delta_calls += 1
                    on_delta(accumulated)
                time.sleep(0.6)  # 真实 token 流跨秒到达; 让 0.5s 节流窗口放行每次落库。
            return {"role": "assistant", "content": accumulated}

    class StreamingMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = StreamingAI()

        def ai_client(self) -> StreamingAI:
            return self.model

    runtime = runtime_with_jobs(repository=repository, monitor=StreamingMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐搞笑的恋爱喜剧，评分 7 分以上", action_key="streaming")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    assert "恋爱情结" in str(run["result"]["answer"])
    titles = [item["title"] for item in run["result"]["items"]]
    assert titles == ["恋爱情结"]
    assert service.runtime.monitor.model.delta_calls >= 3
    # 流式前缀经节流落库: 至少一次持久化里已能看到可读的 answer 片段。
    assert any("恋爱情结" in text for text in persist_stream)


def test_agent_autonomous_loop_failure_returns_error_code(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    class NoToolsAI(ScriptedToolsAI):
        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise ValueError("AI HTTP 400 unsupported_parameter=tools")

    class NoToolsMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = NoToolsAI({})

        def ai_client(self) -> NoToolsAI:
            return self.model

    monitor = NoToolsMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐搞笑的恋爱喜剧，评分 7 分以上", action_key="autonomous-fallback")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "failed"
    assert run["error_code"] == "AGENT_AI_FAILED"
    assert "错误码 AGENT_AI_FAILED" in run["error"]
    assert not run["result"].get("items")
    assert monitor.jobs[queued["job"]["id"]]["status"] == "failed"


def test_autonomous_creative_request_repairs_empty_answer_instead_of_not_found(tmp_path: Path, monkeypatch: Any) -> None:
    """创意/主题类请求被模型答成空壳时: 追问一次直接作答, 不落「没找到作品」兜底。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    class CreativeAI(ScriptedToolsAI):
        def __init__(self) -> None:
            super().__init__({"answer": "", "items": []})
            self.repair_rounds = 0

        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if tools:
                # 主循环: 模型直接交空壳(不调用任何工具)。
                return {"role": "assistant", "content": json.dumps({"answer": "", "items": []}, ensure_ascii=False)}
            # 空回答修复轮(tools=None): 模型补交完整回复。
            self.repair_rounds += 1
            return {
                "role": "assistant",
                "content": json.dumps({
                    "answer": "帮你设计了一套可爱的樱粉主题：主色 #FFD7E2，背景 #FFF5F8……\n启动图：pink",
                    "items": [],
                }, ensure_ascii=False),
            }

    class CreativeMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = CreativeAI()

        def ai_client(self) -> CreativeAI:
            return self.model

    monitor = CreativeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        service,
        "_intent",
        lambda *_args, **_kwargs: ({"response_mode": "creative", "conversation_only": False, "needs_clarification": False, "research_depth": "quick"}, "json_plan", ""),
    )

    queued = service.enqueue({"id": "owner", "username": "owner"}, "给我制作一个可爱的主题", action_key="creative-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "completed"
    answer = str(run["result"]["answer"])
    assert "启动图" in answer and "樱粉" in answer
    assert "没有找到" not in answer
    assert monitor.model.repair_rounds == 1  # 空壳后恰好追问一次


def test_autonomous_empty_answer_with_no_tools_uses_honest_fallback(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    class AlwaysEmptyNoToolsAI(ScriptedToolsAI):
        def __init__(self) -> None:
            super().__init__({"answer": "", "items": []})

        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            # 主循环与修复轮都交空壳, 模拟修复仍失败。
            return {"role": "assistant", "content": json.dumps({"answer": "", "items": []}, ensure_ascii=False)}

    class AlwaysEmptyMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = AlwaysEmptyNoToolsAI()

        def ai_client(self) -> AlwaysEmptyNoToolsAI:
            return self.model

    runtime = runtime_with_jobs(repository=repository, monitor=AlwaysEmptyMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        service,
        "_intent",
        lambda *_args, **_kwargs: ({"response_mode": "creative", "conversation_only": False, "needs_clarification": False, "research_depth": "quick"}, "json_plan", ""),
    )

    queued = service.enqueue({"id": "owner", "username": "owner"}, "给我制作一个可爱的主题", action_key="creative-empty")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "failed"
    assert run["error_code"] == "AGENT_AI_INVALID_RESPONSE"
    assert "错误码 AGENT_AI_INVALID_RESPONSE" in run["error"]


def test_autonomous_searched_but_empty_keeps_not_found_fallback(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    runtime = runtime_with_jobs(
        repository=repository,
        monitor=AutonomousMonitor({"answer": "", "items": []}),
        legacy=FakeLegacy(),
    )
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐搞笑的恋爱喜剧，评分 7 分以上", action_key="searched-empty")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "failed"
    assert run["error_code"] == "AGENT_AI_INVALID_RESPONSE"
    assert "错误码 AGENT_AI_INVALID_RESPONSE" in run["error"]


def test_autonomous_system_prompt_contract(tmp_path: Path) -> None:
    """自主循环系统提示词契约: 硬性规则编号唯一, 宽泛请求只问一个问题, 下载报信不念服务器路径。"""
    import re

    captured: dict[str, str] = {}

    class PromptCaptureAI(ScriptedToolsAI):
        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if tools and "system" not in captured:
                captured["system"] = str(messages[0].get("content") or "")
            return super().chat_tools(messages, tools, *args, **kwargs)

    class PromptCaptureMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = PromptCaptureAI({"answer": "先帮你收窄一下范围。", "items": []})

        def ai_client(self) -> PromptCaptureAI:
            return self.model

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=PromptCaptureMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐恋爱番", action_key="prompt-contract")
    service.run_job(queued["job"]["id"])

    system = captured["system"]
    assert "【硬性规则】" in system
    numbers = re.findall(r"(?m)^(\d+)\.", system.split("【硬性规则】", 1)[1])
    # 无 auth 的系统循环带非管理员规则: 编号必须连续唯一(此前非管理员规则是重复的 6)。
    assert numbers == [str(index) for index in range(1, len(numbers) + 1)]
    assert len(numbers) >= 8
    # 宽泛请求: 只问一个收窄问题; 已有范围/参照/对象时不反问。
    assert "只问一个收窄问题" in system and "不要反问" in system
    # 下载报信: 不引导复述服务器路径(非管理员答案里的路径会被服务端脱敏成占位符)。
    assert "不得出现服务器本地路径" in system


def test_agent_loop_emits_model_owned_plan_stage(tmp_path: Path) -> None:
    final = {"answer": "计划已执行完。", "items": []}

    class PlanAI(ScriptedToolsAI):
        def __init__(self, payload: dict[str, Any]) -> None:
            super().__init__(payload)
            self.rounds = 0

        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if tools:
                self.rounds += 1
                if self.rounds == 1:
                    return {
                        "role": "assistant",
                        "content": "先把步骤列清楚。",
                        "tool_calls": [
                            {
                                "id": "plan-1",
                                "type": "function",
                                "function": {
                                    "name": "update_plan",
                                    "arguments": json.dumps(
                                        {"steps": [
                                            {"step": "确认缺集", "status": "completed"},
                                            {"step": "取回缺失集", "status": "in_progress"},
                                        ]},
                                        ensure_ascii=False,
                                    ),
                                },
                            }
                        ],
                    }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor(final)
    monitor.model = PlanAI(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "核对天降之物缺集并补齐", action_key="plan-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    stats = run["result"]["retrieval_stats"]
    assert stats["tool_calls"]["update_plan"] == 1
    stages = [str(stage.get("text") or "") for stage in run["result"]["stages"]]
    assert any("执行计划" in text and "确认缺集" in text for text in stages)


def test_agent_watch_request_survives_unlinked_mikan_entry(tmp_path: Path) -> None:
    """端到端复现生产会话 KWDP1aKzVr: "我想看再见,拉拉"——Bangumi 命中 495291,
    Mikan 4015 无 bangumi 关联, 模型合并双 id。修复后必须给出可确认的推荐。"""

    class LalaAI(ScriptedToolsAI):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__(final_payload)
            self.rounds = 0

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": ["再见，拉拉"], "genres": [], "exclude": [],
                "min_rating": None, "local_only": False, "exclude_local": True,
                "conversation_only": False, "needs_clarification": False,
            }

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.rounds += 1
                if self.rounds == 1:
                    call = {"name": "search_bangumi", "arguments": json.dumps({"query": "再见，拉拉"})}
                elif self.rounds == 2:
                    call = {"name": "get_bangumi_subject", "arguments": json.dumps({"subject_id": 495291})}
                else:
                    call = {"name": "search_mikan", "arguments": json.dumps({"query": "再见，拉拉"})}
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"call-{self.rounds}", "type": "function", "function": call},
                ]}
            return {"role": "assistant", "content": json.dumps(self.final_payload, ensure_ascii=False)}

    class LalaMonitor(RomanceComedyMonitor):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__()
            self.model = LalaAI(final_payload)
            self.bgm = SimpleNamespace(
                search_subject=lambda _term: {"data": [
                    {"id": 495291, "name": "さよならララ", "name_cn": "再见菈菈",
                     "rating": {"score": 7.5, "total": 800}, "date": "2026-07-05",
                     "summary": "人鱼公主菈菈的故事。", "images": {}},
                ]},
                subject=lambda subject_id: {
                    "id": 495291, "name": "さよならララ", "name_cn": "再见菈菈",
                    "rating": {"score": 7.5, "total": 800}, "date": "2026-07-05",
                    "eps": 12, "summary": "人鱼公主菈菈的故事。", "images": {},
                    "tags": [{"name": "人鱼", "count": 50}],
                },
                related_subjects=lambda _subject_id: [],
            )
            self.mikan = SimpleNamespace(
                search=lambda _term: {"items": [
                    {"id": 4015, "title": "再见，拉拉", "bangumi": None, "cover": ""},
                ]},
                cached_cover_url=lambda remote, fetch_missing=False: remote,
            )

        def ai_client(self) -> LalaAI:
            return self.model

        def status_snapshot(self, *_args: Any) -> dict[str, Any]:
            return {"items": []}

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {
        "answer": "你想看的是《再见菈菈》(2026年7月新番，Bangumi 7.5)，已找到条目与资源入口。",
        "items": [
            {"title": "再见菈菈", "original_title": "さよならララ", "year": 2026,
             "rating": 7.5, "bangumi_subject_id": 495291, "mikan_id": 4015,
             "reason": "与用户所指完全一致"},
        ],
    }
    monitor = LalaMonitor(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "我想看再见，拉拉", action_key="lala-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    items = run["result"]["items"]
    assert len(items) == 1, "the verified work must survive the unlinked mikan association"
    item = items[0]
    assert item["bangumi_subject_id"] == 495291
    assert item["title"] == "再见菈菈"
    assert item["mikan_id"] is None
    # 未证实来源不挂 mikan 订阅提案, 回落到通用选源追踪。
    assert item["action"]["type"] == "agent_source_discovery"
    assert "暂时没有" not in str(run["result"]["answer"])


def test_transient_tool_error_classification() -> None:
    from ab_monitor.services.agent import _transient_tool_error

    assert _transient_tool_error("TimeoutError: bangumi request timed out") is True
    assert _transient_tool_error("ConnectionError: connection reset by peer") is True
    assert _transient_tool_error("OSError: remote end closed connection without response") is True
    assert _transient_tool_error("ValueError: 找不到对应 AB 番剧") is False
    assert _transient_tool_error("KeyError: missing parameter") is False
    assert _transient_tool_error("") is False
    assert _transient_tool_error(None) is False


def test_autonomous_loop_retries_transient_tool_failure(tmp_path: Path) -> None:
    class FlakySearchAI(ScriptedToolsAI):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__(final_payload)

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": ["恋爱喜剧"], "genres": [], "exclude": [],
                "min_rating": None, "local_only": False, "exclude_local": False,
                "conversation_only": False, "needs_clarification": False,
            }

    class FlakyMonitor(RomanceComedyMonitor):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__()
            self.model = FlakySearchAI(final_payload)
            self.search_calls = 0
            outer = self

            def flaky_search(term: str) -> dict[str, Any]:
                outer.search_calls += 1
                if outer.search_calls == 1:
                    raise TimeoutError("bangumi request timed out")
                return {
                    "data": [
                        {"id": 1, "name": "恋爱情结", "name_cn": "恋爱情结",
                         "summary": "校园恋爱喜剧。", "rating": {"score": 8.0, "total": 5000}, "images": {}},
                    ]
                }

            self.bgm = SimpleNamespace(search_subject=flaky_search)
            self.mikan = SimpleNamespace(
                search=lambda _term: {"items": []},
                cached_cover_url=lambda remote, fetch_missing=False: remote,
            )

        def ai_client(self) -> FlakySearchAI:
            return self.model

        def status_snapshot(self, *_args: Any) -> dict[str, Any]:
            return {"items": []}

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {
        "answer": "推荐《恋爱情结》。",
        "items": [{"title": "恋爱情结", "year": 2007, "rating": 8.0, "bangumi_subject_id": 1, "reason": "检索恢复后命中"}],
    }
    monitor = FlakyMonitor(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐搞笑的恋爱喜剧，评分 7 分以上", action_key="flaky-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    # 第一次超时被瞬时重试救回: 底层搜索执行了两次, 最终推荐保留。
    assert monitor.search_calls == 2
    titles = [item["title"] for item in run["result"]["items"]]
    assert titles == ["恋爱情结"]
    stats = run["result"]["retrieval_stats"]
    assert stats["tool_calls"]["search_bangumi"] == 2


def test_empty_result_answer_reports_why_candidates_were_dropped(tmp_path: Path) -> None:
    class AllDroppedAI(ScriptedToolsAI):
        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": ["恋爱喜剧"], "genres": [], "exclude": [],
                "min_rating": 7.0, "local_only": False, "exclude_local": False,
                "conversation_only": False, "needs_clarification": False,
            }

    class LowRatedMonitor(RomanceComedyMonitor):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__()
            self.model = AllDroppedAI(final_payload)
            self.bgm = SimpleNamespace(
                search_subject=lambda _term: {"data": [
                    {"id": 2, "name": "阿U 第一季", "name_cn": "阿U 第一季",
                     "summary": "国产儿童动画。", "rating": {"score": 4.9, "total": 36}, "images": {}},
                ]},
            )

        def ai_client(self) -> AllDroppedAI:
            return self.model

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {
        "answer": "推荐阿U。",
        "items": [
            {"title": "阿U 第一季", "year": 2012, "rating": 4.9, "bangumi_subject_id": 2, "reason": "检索命中"},
            {"title": "幻觉条目", "bangumi_subject_id": 999, "reason": "编造"},
        ],
    }
    monitor = LowRatedMonitor(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐7分以上的恋爱喜剧", action_key="dropped-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    assert run["result"]["items"] == []
    answer = str(run["result"]["answer"])
    # 空结果必须说明候选去向: 核验失败与评分下限都要点名, 而不是笼统的"没有"。
    assert "未能通过资料核验" in answer
    assert "评分下限筛除 1 部" in answer
    assert "2 个候选" in answer


def test_contract_retry_rescues_recommendations_left_out_of_items(tmp_path: Path) -> None:
    """生产实测(exclude 场景): 模型把 4 部推荐写进回答文本, items 却为空,
    推荐没有可确认卡片。契约重试必须把它们救回 items(证据核验仍兜底)。"""
    from ab_monitor.agents.builtin_tools import collect_download_issues  # noqa: F401

    class ProseOnlyAI(ScriptedToolsAI):
        def __init__(self, final_payload: dict[str, Any], rescued_payload: dict[str, Any]) -> None:
            super().__init__(final_payload)
            self.rescued_payload = rescued_payload
            self.final_calls = 0

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": ["热血"], "genres": [], "exclude": [], "min_rating": None,
                "local_only": False, "exclude_local": False,
                "conversation_only": False, "needs_clarification": False,
            }

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                return {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "call-search", "type": "function",
                    "function": {"name": "search_bangumi", "arguments": json.dumps({"query": "热血"})},
                }]}
            self.final_calls += 1
            if self.final_calls == 1:
                # 第一版: 回答文本列了作品(带 markdown 列表), items 却是空的。
                return {"role": "assistant", "content": json.dumps({
                    "answer": "给你挑了 1 部热血作品：\n\n- **天元突破**：标签「热血」，评分 8.5。",
                    "items": [],
                }, ensure_ascii=False)}
            assert any("items 是空的" in str(message.get("content") or "") for message in messages[-2:]), \
                "contract retry must nudge with the items contract"
            return {"role": "assistant", "content": json.dumps(self.rescued_payload, ensure_ascii=False)}

    class GurrenMonitor(RomanceComedyMonitor):
        def __init__(self, rescued: dict[str, Any]) -> None:
            super().__init__()
            self.model = ProseOnlyAI({}, rescued)
            self.bgm = SimpleNamespace(
                search_subject=lambda _term: {"data": [
                    {"id": 2007, "name": "Tengen Toppa Gurren Lagann", "name_cn": "天元突破",
                     "summary": "热血机战。", "rating": {"score": 8.5, "total": 9000}, "images": {}},
                ]},
            )

        def ai_client(self) -> ProseOnlyAI:
            return self.model

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    rescued = {
        "answer": "给你挑了 1 部热血作品：天元突破。",
        "items": [{"title": "天元突破", "year": 2007, "rating": 8.5, "bangumi_subject_id": 2007, "reason": "标签「热血」"}],
    }
    monitor = GurrenMonitor(rescued)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐热血番，不要日常系的", action_key="contract-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    titles = [item["title"] for item in run["result"]["items"]]
    assert titles == ["天元突破"]
    assert monitor.model.final_calls == 2


def test_parallel_tool_round_executes_independently(tmp_path: Path) -> None:
    """同一轮的多个独立检索并行执行: 墙钟时间取决于最慢一路而非全部之和。"""
    import time as _time

    class TwoCallAI(ScriptedToolsAI):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__(final_payload)

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": ["恋爱喜剧"], "genres": [], "exclude": [], "min_rating": None,
                "local_only": False, "exclude_local": False,
                "conversation_only": False, "needs_clarification": False,
            }

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.tool_requests.append({"messages": len(messages), "tools": len(tools)})
                calls = [
                    {"id": "c1", "type": "function", "function": {"name": "search_bangumi", "arguments": json.dumps({"query": "恋爱喜剧"})}},
                    {"id": "c2", "type": "function", "function": {"name": "browse_airing_calendar", "arguments": "{}"}},
                ]
                return {"role": "assistant", "content": "", "tool_calls": calls}
            return {"role": "assistant", "content": json.dumps(self.final_payload, ensure_ascii=False)}

    class SlowToolsMonitor(RomanceComedyMonitor):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__()
            self.model = TwoCallAI(final_payload)

            def slow_search(_term: str) -> dict[str, Any]:
                _time.sleep(0.6)
                return {"data": [{"id": 1, "name": "恋爱情结", "name_cn": "恋爱情结", "summary": "s", "rating": {"score": 8.0, "total": 100}, "images": {}}]}

            def slow_calendar() -> list[dict[str, Any]]:
                _time.sleep(0.6)
                return [{"weekday": {"cn": "星期三"}, "items": [{"id": 9, "name": "Cal", "name_cn": "放送中", "rating": {"score": 7.0}, "air_date": "2026-10-01", "images": {}}]}]

            self.bgm = SimpleNamespace(search_subject=slow_search, calendar=slow_calendar)

        def ai_client(self) -> TwoCallAI:
            return self.model

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {
        "answer": "周三有放送中的作品。",
        "items": [{"title": "恋爱情结", "year": 2007, "rating": 8.0, "bangumi_subject_id": 1, "reason": "命中"}],
    }
    monitor = SlowToolsMonitor(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    started = _time.monotonic()
    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐搞笑的恋爱喜剧，评分 7 分以上", action_key="parallel-1")
    service.run_job(queued["job"]["id"])
    elapsed = _time.monotonic() - started

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    assert monitor.model.tool_requests and monitor.model.tool_requests[0]["tools"] >= 2
    # 串行执行两个 0.6s 的工具至少 1.2s; 并行后显著更短。
    assert elapsed < 1.1, elapsed


def test_compact_conversation_archives_old_tool_results() -> None:
    from ab_monitor.services.agent import _compact_conversation

    conversation: list[dict[str, Any]] = [{"role": "system", "content": "sys"}]
    for index in range(10):
        conversation.append({"role": "assistant", "content": ""})
        conversation.append({"role": "tool", "tool_call_id": f"c{index}", "content": "x" * 2000})
    saved = _compact_conversation(conversation, budget_chars=5_000, keep_recent=6)
    assert saved > 0
    tool_messages = [m for m in conversation if m.get("role") == "tool"]
    archived = [m for m in tool_messages if str(m.get("content")).startswith("[已归档]")]
    fresh = [m for m in tool_messages if not str(m.get("content")).startswith("[已归档]")]
    assert len(archived) == 4 and len(fresh) == 6
    assert _compact_conversation(conversation, budget_chars=5_000, keep_recent=6) == 0


def test_malformed_final_json_gets_one_repair_round(tmp_path: Path) -> None:
    class BrokenJsonAI(ScriptedToolsAI):
        def __init__(self, rescued_payload: dict[str, Any]) -> None:
            super().__init__({})
            self.rescued = rescued_payload
            self.final_calls = 0

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": [], "genres": [], "exclude": [], "min_rating": None,
                "local_only": False, "exclude_local": False,
                "conversation_only": False, "needs_clarification": False,
            }

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                return {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "c1", "type": "function",
                    "function": {"name": "search_bangumi", "arguments": json.dumps({"query": "恋爱喜剧"})},
                }]}
            self.final_calls += 1
            if self.final_calls == 1:
                return {"role": "assistant", "content": "好的，这是我的推荐：{{ 恋爱情结很棒"}
            return {"role": "assistant", "content": json.dumps(self.rescued, ensure_ascii=False)}

    class RepairMonitor(RomanceComedyMonitor):
        def __init__(self, rescued: dict[str, Any]) -> None:
            super().__init__()
            self.model = BrokenJsonAI(rescued)

        def ai_client(self) -> BrokenJsonAI:
            return self.model

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    rescued = {
        "answer": "推荐《恋爱情结》。",
        "items": [{"title": "恋爱情结", "year": 2007, "rating": 8.0, "bangumi_subject_id": 1, "reason": "命中"}],
    }
    monitor = RepairMonitor(rescued)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐搞笑的恋爱喜剧，评分 7 分以上", action_key="repair-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    # 新契约: 修复一次仅针对「显式 JSON 尝试」; 前缀散文+残破模板按自然语言
    # 直出(流式已呈现), 不再为它额外消耗一轮修复。
    assert [item["title"] for item in run["result"]["items"]] == []
    assert "推荐" in str(run["result"].get("answer") or "")
    assert monitor.model.final_calls == 1
