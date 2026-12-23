
import pytest
from ab_monitor.agents.completion import review_completion
from ab_monitor.agents.harness import ToolLoopBudget, research_budget, research_rounds
from ab_monitor.agents.prompts import build_autonomous_system_prompt, build_scrape_review_system_prompt
from ab_monitor.integrations.model_client import OpenAICompatClient
from ab_monitor.services.agent import AgentService, _strict_bool


def test_completion_requires_successful_tool_for_lookup_and_action() -> None:
    assert review_completion(query="刷新片库", answer="刷好了", requires_tools=True, successful_tools=[], operations=[]).verdict == "needs_tools"
    assert review_completion(query="刷新片库", answer="刷好了", requires_tools=True, successful_tools=[], operations=[{"status": "started"}]).verdict == "needs_tools"
    assert review_completion(query="刷新片库", answer="已提交", requires_tools=True, successful_tools=[], operations=[{"status": "submitted"}]).verdict == "accept"


def test_completion_semantic_review_catches_false_action_and_future_promise() -> None:
    def reviewer(_payload):
        return {"claims_action": True, "promises_future_action": False, "reason": "声称已扫描"}

    result = review_completion(query="刷新片库", answer="已经扫描完成", requires_tools=False, successful_tools=[], operations=[], reviewer=reviewer)
    assert result.verdict == "needs_tools"
    assert result.claims_action is True

    def promise_reviewer(_payload):
        return {"claims_action": False, "promises_future_action": True, "reason": "承诺未安排的任务"}

    assert review_completion(query="翻译全集", answer="扫描好后我会自动翻译", requires_tools=False, successful_tools=[], operations=[], reviewer=promise_reviewer).verdict == "needs_tools"


def test_completion_fail_closed_when_semantic_reviewer_unavailable() -> None:
    def broken(_payload):
        raise TimeoutError("review timeout")

    assert review_completion(query="刷新片库", answer="刷好了", requires_tools=False, successful_tools=[], operations=[], reviewer=broken, fail_closed=True).verdict == "needs_tools"


def test_response_mode_contract_is_consistent_and_strict() -> None:
    service = AgentService.__new__(AgentService)
    action = service._conversation_preferences({"response_mode": "action", "conversation_only": True, "status_query": False}, {}, "刷新片库")
    assert action["response_mode"] == "action"
    assert action["conversation_only"] is False
    status = service._conversation_preferences({"response_mode": "chat", "conversation_only": True, "status_query": True}, {}, "下载好了吗")
    assert status["response_mode"] == "lookup"
    assert status["conversation_only"] is False
    assert _strict_bool("false") is False
    assert _strict_bool("true") is True


def test_status_budget_is_capped_and_progress_extension_is_bounded() -> None:
    assert research_budget({"status_query": True, "research_depth": "deep"}) == research_budget({"research_depth": "standard"})
    assert research_rounds({"status_query": True, "research_depth": "deep"}) == research_rounds({"research_depth": "standard"})
    budget = ToolLoopBudget(max_rounds=8, max_wall_seconds=150)
    assert budget.can_extend() is False
    budget.observe(1)
    assert budget.can_extend() is True
    budget.extend()
    assert budget.max_rounds == 10 and budget.max_wall_seconds == 180
    budget.extend()
    assert budget.max_rounds == 12 and budget.max_wall_seconds == 210
    assert budget.can_extend() is False


def test_prompt_profiles_share_completion_contract_and_scrape_is_compact() -> None:
    autonomous = build_autonomous_system_prompt()
    scrape = build_scrape_review_system_prompt()
    assert "完成语义" in autonomous and "完成语义" in scrape
    assert "list_scrape_reviews" in scrape
    assert "用户片库" not in scrape
    assert "网盘取回" not in scrape
    assert "主题设计" not in scrape


def test_model_transport_receives_explicit_timeout() -> None:
    client = OpenAICompatClient({"ai": {"base_url": "https://example.test/v1", "api_key": "x", "model": "m"}})
    opened = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _size):
            return b'{"choices":[{"message":{"content":"ok"}}]}'

    class Opener:
        def open(self, request, timeout):
            opened.append(timeout)
            return Response()

    client.opener = Opener()
    client._request_chat({"model": "m", "messages": []}, timeout=7)
    assert opened == [7]


def test_stream_fallback_keeps_the_same_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    client = OpenAICompatClient({"ai": {"base_url": "https://example.test/v1", "api_key": "x", "model": "m"}})
    seen = {}

    def fail_stream(*_args, **_kwargs):
        raise TimeoutError("stream failed")

    def fake_tools(_messages, _tools, _max_tokens, *, enable_thinking=False, timeout=None):
        seen["timeout"] = timeout
        return {"content": "ok"}

    monkeypatch.setattr(client, "_chat_tools_stream_impl", fail_stream)
    monkeypatch.setattr(client, "chat_tools", fake_tools)
    assert client.chat_tools_stream([], None, timeout=9) == {"content": "ok"}
    assert seen["timeout"] == 9
