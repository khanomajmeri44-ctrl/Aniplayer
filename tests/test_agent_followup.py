from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.agents.builtin_tools import QuarkNetdiskFetchTool
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService, _fit_tool_result
from ab_monitor.worker import Worker
from agent_test_support import AutonomousMonitor, FakeLegacy, FakeMonitor, runtime_with_jobs


def test_quark_netdisk_fetch_tool_passes_agent_followup() -> None:
    captured: dict[str, Any] = {}

    class Quark:
        def settings(self) -> Any:
            return SimpleNamespace(enabled=True)

        def submit_netdisk_fetch_job(self, **kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {"id": "job-1"}

    service = SimpleNamespace(
        quark=Quark(),
        repository=SimpleNamespace(get_agent_run=lambda _run_id: {"thread_id": "thread-1"}),
    )
    context = SimpleNamespace(service=service, user_id="owner", run_id="run-1")
    tool = QuarkNetdiskFetchTool(lambda value, limit: str(value or "")[:limit])

    result = tool.execute({"folder": "/天降之物", "title": "天降之物", "files": ["01.mkv"]}, context)  # type: ignore[arg-type]

    assert result["ok"] is True
    assert captured["agent_followup"] == {
        "owner_id": "owner",
        "thread_id": "thread-1",
        "run_id": "run-1",
    }


def test_worker_enqueues_agent_followup_after_successful_netdisk_fetch() -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    class Queries:
        def get(self, job_id: str) -> dict[str, Any]:
            assert job_id == "job-1"
            return {
                "status": "succeeded",
                "payload": {
                    "title": "天降之物",
                    "folder": "/天降之物",
                    "files": ["01.mkv", "02.mkv"],
                    "agent_followup": {
                        "owner_id": "owner",
                        "thread_id": "thread-1",
                        "run_id": "run-1",
                    },
                },
                "result": {"files_downloaded": 2, "total_videos": 2, "output_dir": "/downloads/天降之物"},
            }

    worker = object.__new__(Worker)
    worker.quark = SimpleNamespace(jobs=SimpleNamespace(queries=Queries()))
    worker.agent = SimpleNamespace(
        enqueue_followup=lambda *args, **kwargs: calls.append((args, kwargs))
    )

    worker._enqueue_agent_fetch_followup("job-1", None)

    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == "owner" and args[1] == "thread-1"
    assert "系统回调" in args[2] and "天降之物" in args[2]
    assert args[3]["files_downloaded"] == 2
    assert "output_dir" not in args[3]
    assert kwargs["job_title"].startswith("后台取回完成核对")


def test_worker_defers_agent_followup_while_media_scan_is_running() -> None:
    calls: list[Any] = []

    class Queries:
        @staticmethod
        def get(_job_id: str) -> dict[str, Any]:
            return {
                "status": "succeeded",
                "payload": {
                    "title": "天降之物",
                    "folder": "/天降之物",
                    "agent_followup": {"owner_id": "owner", "thread_id": "thread-1"},
                },
                "result": {"files_downloaded": 1, "total_videos": 1},
            }

    worker = object.__new__(Worker)
    worker.quark = SimpleNamespace(jobs=SimpleNamespace(queries=Queries()))
    worker.agent = SimpleNamespace(enqueue_followup=lambda *args, **kwargs: calls.append(args))
    worker.runtime = SimpleNamespace(
        media_library=SimpleNamespace(
            repository=SimpleNamespace(list_roots=lambda enabled_only=True: [{"status": "scanning"}])
        )
    )

    worker._enqueue_agent_fetch_followup("job-1", None)

    assert calls == []


def test_enqueue_followup_hides_prompt_and_keeps_same_thread(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    thread = service.create_thread("owner")

    result = service.enqueue_followup(
        "owner",
        str(thread["id"]),
        "（系统回调）后台取回任务已完成，请核对。",
        {"job_id": "job-1", "title": "天降之物"},
    )

    assert result["ok"] is True
    assert result["thread_id"] == thread["id"]
    messages = repository.list_agent_messages(str(thread["id"]), "owner")
    assert messages[-1]["role"] == "user"
    assert messages[-1]["payload"]["followup"] is True
    assert messages[-1]["payload"]["hidden"] is True
    job = service.jobs.queries.get(str(result["job"]["id"]))
    assert job and job["payload"]["followup"] is True
    assert job["payload"]["followup_context"] == {"job_id": "job-1", "title": "天降之物"}


def test_followup_scope_blocks_writes_and_resubmission(tmp_path: Path) -> None:
    """后台回调只核对, 脚本模型重新提交取回也必须在执行入口被拦截。"""
    final = {"answer": "已核对本地文件，无需重新提交。", "items": []}

    class WriteAttemptAI:
        def __init__(self) -> None:
            self.rounds = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.rounds += 1
                if self.rounds == 1:
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "resubmit",
                                "type": "function",
                                "function": {
                                    "name": "quark_netdisk_fetch",
                                    "arguments": json.dumps({"folder": "/天降之物", "title": "天降之物", "files": ["01.mkv"]}),
                                },
                            }
                        ],
                    }
                if self.rounds == 2:
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "verify",
                                "type": "function",
                                "function": {
                                    "name": "search_local_library",
                                    "arguments": json.dumps({"query": "天降之物"}),
                                },
                            }
                        ],
                    }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor(final)
    monitor.model = WriteAttemptAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    executed: list[str] = []
    service._agent_exec_tool = lambda name, *_args, **_kwargs: executed.append(name) or {"ok": True}  # type: ignore[method-assign]
    thread = service.create_thread("owner")
    queued = service.enqueue_followup(
        "owner",
        str(thread["id"]),
        "（系统回调）后台取回任务已完成，请核对。",
        {"job_id": "job-1", "title": "天降之物"},
    )

    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run and run["status"] == "completed"
    assert executed == ["search_local_library"]


def test_followup_job_runs_without_intent_planning(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {"answer": "取回文件已核对：本地已入库，可以播放。", "items": []}
    monitor = AutonomousMonitor(final)

    class VerifyAI:
        def __init__(self) -> None:
            self.rounds = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools and self.rounds == 0:
                self.rounds += 1
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "verify-local",
                        "type": "function",
                        "function": {"name": "search_local_library", "arguments": json.dumps({"query": "天降之物"})},
                    }],
                }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor.model = VerifyAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service._agent_exec_tool = lambda *_args, **_kwargs: {"ok": True}  # type: ignore[method-assign]
    thread = service.create_thread("owner")
    queued = service.enqueue_followup(
        "owner",
        str(thread["id"]),
        "（系统回调）后台取回任务已完成，请核对。",
        {"job_id": "job-1", "title": "天降之物", "files_downloaded": 1, "total_videos": 1},
    )

    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run and run["status"] == "completed"
    assert run["mode"] == "followup+autonomous"
    messages = repository.list_agent_messages(str(thread["id"]), "owner")
    assistant = [message for message in messages if message["role"] == "assistant"]
    assert assistant and assistant[-1]["content"] == final["answer"]


def test_tool_result_files_list_is_truncated_as_valid_json() -> None:
    result = {
        "ok": True,
        "files": [{"filename": f"episode-{index:04d}-" + "x" * 120} for index in range(500)],
        "total_files": 500,
        "returned_files": 500,
        "_result_budget": 24_000,
    }

    text = _fit_tool_result(result)
    value = json.loads(text)

    assert value["ok"] is True
    assert value["truncated"] is True
    assert value["total_files"] == 500
    assert value["returned_files"] == len(value["files"])
    assert 0 < len(value["files"]) < 500


def test_fit_tool_result_preserves_total_after_an_earlier_projection() -> None:
    result = {
        "ok": True,
        "files": [{"filename": f"episode-{index:04d}-" + "x" * 120} for index in range(200)],
        "total_files": 500,
        "returned_files": 200,
        "_result_budget": 24_000,
    }

    value = json.loads(_fit_tool_result(result))

    assert value["total_files"] == 500
    assert value["returned_files"] == len(value["files"]) < 200
