from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.agents import (
    AgentActionContext,
    AgentActionRegistry,
    AgentRunContext,
    AgentToolContext,
    AgentToolRegistry,
    AgentToolSpec,
)
from ab_monitor.services.agent import AgentService
from ab_monitor.services.job_dispatch import JobHandlerRegistry, ThreadedJobDispatcher
from ab_monitor.worker import Worker
from job_domain_test_support import build_job_service, inject_agent_tool_ports, inject_netdisk_test_ports


@dataclass(slots=True)
class EchoTool:
    spec = AgentToolSpec(
        name="echo_lookup",
        description="Return the requested value for registry contract tests.",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        context.seen["local"].add(42)
        return {"ok": True, "query": arguments.get("query")}


@dataclass(slots=True)
class EchoAction:
    action_types = ("echo_action",)

    def confirm(self, context: AgentActionContext) -> dict[str, Any]:
        return {"job": {"id": context.proposal["id"]}}


def test_tool_registry_is_ordered_duplicate_safe_and_returns_defensive_schemas() -> None:
    registry = AgentToolRegistry([EchoTool()])

    assert registry.names == ("echo_lookup",)
    definitions = registry.definitions()
    assert definitions[0]["function"]["name"] == "echo_lookup"
    definitions[0]["function"]["parameters"]["required"].clear()
    assert registry.definitions()[0]["function"]["parameters"]["required"] == ["query"]

    with pytest.raises(ValueError, match="duplicate agent tool"):
        registry.register(EchoTool())


def test_agent_service_accepts_an_injected_tool_registry_and_preserves_provenance() -> None:
    runtime = SimpleNamespace(repository=object(), monitor=object())
    service = AgentService(inject_agent_tool_ports(inject_netdisk_test_ports(runtime)), tool_registry=AgentToolRegistry([EchoTool()]))  # type: ignore[arg-type]
    seen: dict[str, set[int]] = {"bangumi": set(), "mikan": set(), "local": set()}

    assert [row["function"]["name"] for row in service._agent_tool_definitions()] == ["echo_lookup"]
    assert service._agent_exec_tool("echo_lookup", {"query": "K-On"}, seen) == {
        "ok": True,
        "query": "K-On",
    }
    assert seen["local"] == {42}
    assert service._agent_exec_tool("missing_tool", {}, seen) == {
        "ok": False,
        "error": "unknown tool missing_tool",
    }


def test_agent_run_context_bounds_activity_and_owns_lease_and_cancel_capabilities() -> None:
    leases: list[tuple[str, str, float]] = []
    repository = SimpleNamespace(
        acquire_lease=lambda key, owner, seconds: leases.append((key, owner, seconds)) or True
    )
    jobs_service = build_job_service(seed={
        "job-1": {"id": "job-1", "type": "agent_search", "status": "queued", "owner_id": "owner"},
    })
    claim = jobs_service.claim("job-1")
    context = AgentRunContext(
        runtime=SimpleNamespace(jobs=jobs_service.capabilities()),
        repository=repository,
        run_id="run-1",
        job_id="job-1",
        lease_owner="worker-1",
        steps=[{"id": "understand", "status": "running"}],
        activity_limit=2,
        token=claim.token,
    )

    context.emit("think", "one")
    context.emit("tool", "two")
    context.emit("filter", "three")

    assert context.activity == [
        {"kind": "tool", "text": "two"},
        {"kind": "filter", "text": "three"},
    ]
    assert context.renew_lease(90) is True
    assert leases == [("agent-run:run-1", "worker-1", 90)]
    from ab_monitor.jobs import JobActor
    jobs_service.job_action({"job_id": "job-1", "action": "cancel"}, JobActor(user_id="owner"))
    assert context.cancel_requested() is True
    assert context.partial_result(mode="model", warning="")["log"] is context.activity


def test_action_registry_is_default_deny_and_duplicate_safe() -> None:
    registry = AgentActionRegistry([EchoAction()])
    base = {
        "runtime": object(),
        "repository": object(),
        "user": {"id": "owner"},
        "queue_external_download": lambda _proposal, _user: {},
    }

    confirmed = registry.confirm(
        AgentActionContext(proposal={"id": "proposal-1", "type": "echo_action"}, **base)
    )
    assert confirmed == {"job": {"id": "proposal-1"}}
    with pytest.raises(ValueError, match="提案类型不受支持"):
        registry.confirm(AgentActionContext(proposal={"id": "bad", "type": "unknown"}, **base))
    with pytest.raises(ValueError, match="duplicate agent action handler"):
        registry.register(EchoAction())


def test_job_handler_registry_rejects_duplicates_and_dispatches_by_type() -> None:
    calls: list[tuple[str, str]] = []
    registry = JobHandlerRegistry()
    registry.register("agent_search", lambda job_id, job: calls.append((job_id, str(job["type"]))))

    assert registry.supports({"type": "agent_search"}) is True
    assert registry.dispatch({"id": "job-1", "type": "agent_search"}) is True
    assert registry.dispatch({"id": "job-2", "type": "unknown"}) is False
    assert calls == [("job-1", "agent_search")]
    with pytest.raises(ValueError, match="duplicate job handler"):
        registry.register("agent_search", lambda _job_id, _job: None)


def test_worker_unknown_job_does_not_starve_registered_job() -> None:
    calls: list[str] = []
    handlers = JobHandlerRegistry()
    handlers.register("agent_search", lambda job_id, _job: calls.append(job_id))
    from datetime import datetime, timedelta

    recent = (datetime.now().astimezone() - timedelta(minutes=5)).isoformat(timespec="seconds")
    jobs = {
        "unknown": {
            "id": "unknown",
            "type": "retired_job_type",
            "status": "queued",
            "created_at": recent,
        },
        "known": {
            "id": "known",
            "type": "agent_search",
            "status": "queued",
            "created_at": recent,
        },
    }
    from ab_monitor.jobs import ExecutionSpec, JobExecutionRegistry

    specs = JobExecutionRegistry()
    specs.register(ExecutionSpec("agent_search", lambda job_id, _job: None, "threaded", "interactive"))
    worker = Worker.__new__(Worker)
    worker.config = SimpleNamespace(worker_concurrency=1)
    worker.stop_event = threading.Event()
    worker.media_scan_thread = None
    worker.execution_specs = specs
    worker.job_handlers = handlers
    worker.job_dispatcher = ThreadedJobDispatcher(None, "test-worker")
    worker.runtime = SimpleNamespace(
        repository=SimpleNamespace(acquire_lease=lambda _key, _owner, _seconds: True),
        jobs=build_job_service(seed=jobs).capabilities(),
    )
    worker.owner = "test-worker"

    worker.process_jobs()
    worker.job_dispatcher.join_idle(timeout=5)

    assert calls == ["known"]
