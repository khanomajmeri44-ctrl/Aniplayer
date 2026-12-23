"""AI-callable Quark backfill tool contract."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.agents.netdisk_backfill_tool import QuarkNetdiskBackfillTool


def _tool() -> QuarkNetdiskBackfillTool:
    return QuarkNetdiskBackfillTool(lambda value, limit=500: str(value or "").strip()[:limit])


def _context(service: Any) -> AgentToolContext:
    return AgentToolContext(
        runtime=SimpleNamespace(),
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner",
        service=service,
        query="从夸克网盘补齐天降之物",
        run_id="run-1",
    )


def test_tool_spec_requires_download_permission_and_is_medium_risk() -> None:
    spec = _tool().spec
    assert spec.name == "quark_netdisk_backfill"
    assert spec.required_permission == "download.retry"
    assert spec.risk == "medium"
    assert spec.parameters["required"] == ["title"]


def test_tool_returns_ai_facing_operation_summary() -> None:
    class Service:
        def request_quark_netdisk_backfill(self, title: str, _context: Any) -> dict[str, Any]:
            assert title == "天降之物"
            return {
                "ok": True,
                "state": "fetch_started",
                "answer": "已从夸克网盘开始补齐《天降之物》。",
                "job_error": "",
                "operation": {
                    "title": "天降之物",
                    "job_id": "q-job-1",
                    "selected": 2,
                    "selected_labels": ["第2集", "SP1"],
                    "missing": ["第2集"],
                },
            }

    result = _tool().execute({"title": "天降之物"}, _context(Service()))
    assert result["ok"] is True
    assert result["state"] == "fetch_started"
    assert result["job_id"] == "q-job-1"
    assert result["selected"] == 2
    assert result["selected_labels"] == ["第2集", "SP1"]
    assert "已从夸克网盘开始补齐" in result["message"]


def test_tool_surfaces_planner_failure_to_the_model() -> None:
    class Service:
        def request_quark_netdisk_backfill(self, _title: str, _context: Any) -> dict[str, Any]:
            return {
                "ok": False,
                "state": "needs_input",
                "answer": "网盘里有多个可能目录，请指定。",
                "job_error": "需要指定目录",
                "operation": {"title": "天降之物"},
            }

    result = _tool().execute({"title": "天降之物"}, _context(Service()))
    assert result["ok"] is False
    assert result["state"] == "needs_input"
    assert "多个可能目录" in result["error"]


def test_tool_rejects_empty_title() -> None:
    result = _tool().execute({}, _context(SimpleNamespace()))
    assert result["ok"] is False
    assert "作品名" in result["error"]
