from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.agents.contracts import AgentToolRegistry, AgentToolSpec
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService
from agent_test_support import FakeLegacy, FakeMonitor, runtime_with_jobs


class GateAI:
    def __init__(self, *, intent_mode: str = "chat", call_tool: bool = True) -> None:
        self.intent_mode = intent_mode
        self.call_tool = call_tool
        self.did_tool = False

    def available(self) -> bool:
        return True

    def chat_json(self, messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        system = " ".join(str(message.get("content") or "") for message in messages if isinstance(message, dict))
        if "条件解析器" in system:
            return {
                "search_terms": [], "genres": [], "exclude": [],
                "response_mode": self.intent_mode,
                "conversation_only": self.intent_mode == "chat",
                "status_query": False, "research_depth": "quick", "needs_clarification": False,
            }
        if "完成校验器" in system:
            claims = "刷新好啦" in system
            return {"claims_action": claims, "promises_future_action": False, "reason": "合成校验"}
        return {"answer": "刷新好啦，片库已经重新扫了一遍。"}

    def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        if tools and self.call_tool and not self.did_tool:
            self.did_tool = True
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "scan-1",
                    "type": "function",
                    "function": {"name": "scan_media_library", "arguments": "{}"},
                }],
            }
        return {"role": "assistant", "content": json.dumps({"answer": "已提交媒体库扫描，请在任务页查看进度。", "items": []}, ensure_ascii=False)}

    def parse_json_content(self, content: str) -> dict[str, Any]:
        return json.loads(content)


class GateMonitor(FakeMonitor):
    def __init__(self, model: GateAI) -> None:
        super().__init__()
        self.model = model

    def ai_client(self) -> GateAI:
        return self.model


def scan_registry() -> AgentToolRegistry:
    tool = SimpleNamespace(
        spec=AgentToolSpec(
            name="scan_media_library",
            description="扫描媒体目录",
            parameters={"type": "object", "properties": {}},
            required_permission="",
            risk="medium",
            effect="submit",
        ),
        execute=lambda _arguments, _context: {"ok": True, "job_id": "scan-job-1", "title": "天降之物", "message": "扫描已提交"},
    )
    return AgentToolRegistry([tool])


def test_false_chat_completion_is_rerouted_to_real_tool_execution(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    model = GateAI()
    runtime = runtime_with_jobs(repository=repository, monitor=GateMonitor(model), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service.tool_registry = scan_registry()

    queued = service.enqueue({"id": "owner", "username": "owner"}, "刷新一下片库", action_key="gate-refresh")
    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run and run["status"] == "completed"
    assert model.did_tool is True
    assert run["result"]["answer"] == "已提交媒体库扫描，请在任务页查看进度。"
    operations = run["result"]["operations"]
    assert operations and operations[0]["tool"] == "scan_media_library"
    assert operations[0]["effect"] == "submit"
    assert operations[0]["status"] == "submitted"
    assert operations[0]["job_id"] == "scan-job-1"
    assert run["result"]["execution"]["completion"]["verdict"] == "accept"


def test_action_without_any_successful_tool_fails_closed(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    model = GateAI(intent_mode="action", call_tool=False)
    runtime = runtime_with_jobs(repository=repository, monitor=GateMonitor(model), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service.tool_registry = scan_registry()

    queued = service.enqueue({"id": "owner", "username": "owner"}, "刷新一下片库", action_key="gate-action-empty")
    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run and run["status"] == "failed"
    assert run["error_code"] == "AGENT_COMPLETION_UNVERIFIED"


def test_started_mutating_operation_is_not_replayed_after_interruption(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    model = GateAI(intent_mode="action")
    runtime = runtime_with_jobs(repository=repository, monitor=GateMonitor(model), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service.tool_registry = scan_registry()

    queued = service.enqueue({"id": "owner", "username": "owner"}, "刷新一下片库", action_key="gate-interrupted")
    service.repository.update_agent_run(
        str(queued["run"]["id"]),
        result={"execution": {"operations": [{"tool": "scan_media_library", "status": "started"}]}},
    )
    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run and run["status"] == "failed"
    assert run["error_code"] == "AGENT_INTERRUPTED"
    assert model.did_tool is False


def test_honest_failure_with_failed_operations_passes_semantic_review() -> None:
    """P2-2 修复: 零成功但有 failed 终态时, 如实承认失败的回答经语义复核放行;
    谎报成功的回答仍被拦截; 审查器不可用时维持 fail-closed。"""
    from ab_monitor.agents.completion import review_completion

    failed_ops = [{"tool": "scan_media_library", "effect": "submit", "status": "failed",
                   "message": "扫描服务不可用"}]
    honest = "抱歉，扫描服务暂时不可用，这次没能启动扫描；请稍后再试。"

    def honest_reviewer(_payload: str) -> dict[str, Any]:
        return {"claims_action": False, "promises_future_action": False, "reason": "如实承认失败"}

    review = review_completion(
        query="刷新一下片库", answer=honest, requires_tools=True,
        successful_tools=[], operations=failed_ops, reviewer=honest_reviewer,
    )
    assert review.verdict == "accept"
    assert "如实" in review.reason

    def liar_reviewer(_payload: str) -> dict[str, Any]:
        return {"claims_action": True, "promises_future_action": False, "reason": "声称已扫描"}

    review = review_completion(
        query="刷新一下片库", answer="已经重新扫好啦！", requires_tools=True,
        successful_tools=[], operations=failed_ops, reviewer=liar_reviewer,
    )
    assert review.verdict == "needs_tools"

    review = review_completion(
        query="刷新一下片库", answer=honest, requires_tools=True,
        successful_tools=[], operations=failed_ops, reviewer=None,
    )
    assert review.verdict == "needs_tools"


def test_service_level_honest_failure_completes_without_unverified(tmp_path: Path) -> None:
    """服务级: 工具全部失败后模型如实汇报失败 → run 正常完成而非 UNVERIFIED。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    class HonestFailureAI(GateAI):
        def __init__(self) -> None:
            super().__init__(intent_mode="action", call_tool=True)

        def chat_json(self, messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            system = " ".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
            if "条件解析器" in system:
                return {"search_terms": [], "genres": [], "exclude": [], "response_mode": "action",
                        "conversation_only": False, "status_query": False,
                        "research_depth": "quick", "needs_clarification": False}
            if "完成校验器" in system:
                # payload 的 answer 含「没能启动」时判定如实失败
                claims = "已经重新扫" in system
                return {"claims_action": claims, "promises_future_action": False, "reason": "合成校验"}
            return {"answer": "扫描服务不可用，这次没能启动扫描，请稍后再试。"}

    failing_registry_tool = SimpleNamespace(
        spec=AgentToolSpec(
            name="scan_media_library", description="扫描媒体目录",
            parameters={"type": "object", "properties": {}},
            required_permission="", risk="medium", effect="submit",
        ),
        execute=lambda _arguments, _context: {"ok": False, "error": "扫描服务不可用"},
    )
    model = HonestFailureAI()
    runtime = runtime_with_jobs(repository=repository, monitor=GateMonitor(model), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service.tool_registry = AgentToolRegistry([failing_registry_tool])

    queued = service.enqueue({"id": "owner", "username": "owner"}, "刷新一下片库", action_key="gate-honest-fail")
    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run and run["status"] == "completed"
    operations = run["result"]["execution"]["operations"]
    assert operations and operations[0]["status"] == "failed"
