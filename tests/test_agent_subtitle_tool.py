from types import SimpleNamespace

from ab_monitor.agents.contracts import AgentToolContext, AgentToolRegistry
from ab_monitor.agents.subtitle_tools import StartSubtitleTranslationTool
from ab_monitor.aisubs.service import SubmissionRejected
from ab_monitor.services.agent import AgentService


def _context(*, service=None, user_id="u1", run_id="r1", permissions=frozenset({"subtitle.ai_generate"}), is_admin=False):
    return AgentToolContext(runtime=SimpleNamespace(), seen={}, user_id=user_id, service=service,
                            run_id=run_id, permissions=permissions, is_admin=is_admin)


def test_tool_contract_is_visible_and_permission_scoped() -> None:
    tool = StartSubtitleTranslationTool(lambda value, limit: str(value or "")[:limit])
    assert tool.spec.name == "start_subtitle_translation"
    assert tool.spec.required_permission == "subtitle.ai_generate"
    assert tool.spec.risk == "medium"
    assert tool.spec.parameters["required"] == ["bangumi_id"]
    registry = AgentToolRegistry([tool])
    assert registry.definitions_for(frozenset(), False) == []
    assert registry.definitions_for(frozenset({"subtitle.ai_generate"}), False)[0]["function"]["name"] == tool.spec.name


def test_tool_rejects_empty_and_invalid_arguments_without_side_effects() -> None:
    calls = []
    service = SimpleNamespace(request_subtitle_translation=lambda *args: calls.append(args))
    tool = StartSubtitleTranslationTool(lambda value, limit: str(value or "")[:limit])
    context = _context(service=service)
    for arguments in ({}, {"bangumi_id": "bad"}, {"bangumi_id": 1, "episode": -2}, {"bangumi_id": 1, "file": -1}):
        result = tool.execute(arguments, context)
        assert result["ok"] is False
        assert result["correction_hint"] is True
    assert calls == []


def test_tool_delegates_episode_and_series_scope() -> None:
    calls = []
    service = SimpleNamespace(request_subtitle_translation=lambda context, body: calls.append(body) or {"ok": True, "job_id": "j1"})
    tool = StartSubtitleTranslationTool(lambda value, limit: str(value or "")[:limit])
    context = _context(service=service)
    assert tool.execute({"bangumi_id": 1000000289, "episode": 8}, context)["job_id"] == "j1"
    assert tool.execute({"bangumi_id": 1000000289}, context)["job_id"] == "j1"
    assert calls[0]["episode"] == 8.0
    assert calls[1]["episode"] is None


def test_agent_service_builds_callback_and_enforces_permission() -> None:
    submitted = []

    class FakeSubtitles:
        def submit_translation(self, actor, body, *, agent_callback=None):
            submitted.append((actor, body, agent_callback))
            return {"ok": True, "job": {"id": "j1", "title": "AI 字幕", "message": "已提交"}, "total_episodes": 2}

    service = AgentService.__new__(AgentService)
    service.runtime = SimpleNamespace(ai_subtitles=FakeSubtitles())
    service.repository = SimpleNamespace(get_agent_run=lambda run_id: {"thread_id": "thread-1"})
    denied = service.request_subtitle_translation(_context(permissions=frozenset()), {"bangumi_id": 1})
    assert denied["ok"] is False and submitted == []
    allowed = service.request_subtitle_translation(_context(), {"bangumi_id": 1})
    assert allowed["ok"] is True and allowed["job_id"] == "j1"
    assert submitted[0][2] == {"owner_id": "u1", "thread_id": "thread-1", "run_id": "r1"}


def test_agent_service_returns_correctable_submission_error() -> None:
    class FakeSubtitles:
        def submit_translation(self, actor, body, *, agent_callback=None):
            raise SubmissionRejected("请选择音轨", code="track_required")

    service = AgentService.__new__(AgentService)
    service.runtime = SimpleNamespace(ai_subtitles=FakeSubtitles())
    service.repository = SimpleNamespace(get_agent_run=lambda run_id: {"thread_id": "thread-1"})
    result = service.request_subtitle_translation(_context(), {"bangumi_id": 1, "episode": 1})
    assert result["ok"] is False
    assert result["code"] == "track_required"
    assert result["correction_hint"] is True
