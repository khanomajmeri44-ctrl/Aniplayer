from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from ab_monitor.agents.steering import MAX_INTERJECTION_CHARS, submit_run_interjection
from ab_monitor.agents.token_meter import balance, meter, require_balance, set_limit
from ab_monitor.agents.usage import bind_usage_tracker, reset_usage_tracker
from ab_monitor.api.agent_steering import build_agent_steering_router
from ab_monitor.integrations.model_trace import record_model_usage
from ab_monitor.repositories.models import AgentTokenCharge, CacheEntry
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService
from agent_test_support import FakeLegacy, FakeMonitor, runtime_with_jobs
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select


@pytest.fixture
def repo(tmp_path):
    value = StateRepository(tmp_path / "state.db")
    value.initialize()
    return value


def test_parallel_threads_and_attachment_admission(repo, monkeypatch):
    from ab_monitor.persistence.cache import SqliteCacheAdapter

    monitor = FakeMonitor()
    monitor.cache = SqliteCacheAdapter(repo)
    service = AgentService(runtime_with_jobs(repository=repo, monitor=monitor, legacy=FakeLegacy()))
    monkeypatch.setattr(service, "vision_capability", lambda: {"capable": True})
    owner = {"id": "one"}
    image = "data:image/png;base64,AAAA"
    first = service.enqueue(owner, "a", action_key="x", images=[image])
    second = service.enqueue(owner, "b", action_key="y")
    assert first["thread_id"] != second["thread_id"]
    assert service.enqueue(owner, "a", action_key="x", images=[image])["existing"]
    for thread in (first["thread_id"], second["thread_id"], "missing"):
        with pytest.raises(ValueError):
            service.enqueue(owner, "c", thread_id=thread, images=[image])
    with pytest.raises(ValueError):
        service.enqueue(owner, "d", images=[image, "invalid"])
    set_limit(repo, "one", 0)
    with pytest.raises(ValueError, match="Token"):
        service.enqueue(owner, "e", images=[image])
    assert service.enqueue(owner, "a", action_key="x", images=[image])["existing"]
    with repo.session() as db:
        assert db.scalar(select(func.count()).select_from(CacheEntry).where(CacheEntry.namespace == "agent_image")) == 1


def test_same_thread_admission_and_completion_race(repo, monkeypatch):
    thread = repo.create_agent_thread("a", "chat")["id"]

    def create(n):
        try:
            return repo.create_agent_run(thread, "a", "query", str(n), enforce_idle=True)[0]
        except ValueError:
            return None

    with ThreadPoolExecutor(4) as pool:
        run, = filter(None, pool.map(create, range(4)))
    key = run["id"]

    def steer(n):
        return submit_run_interjection(repo, run_id=key, owner_id="a", content="字" * n)

    assert steer(MAX_INTERJECTION_CHARS + 1)["status_code"] == 400
    assert len(steer(MAX_INTERJECTION_CHARS)["message"]["content"]) == MAX_INTERJECTION_CHARS
    append = repo.append_agent_message

    def finish(*args, **kwargs):
        append(thread, "a", "assistant", "answer", payload={"run_id": key})
        return append(*args, **kwargs)

    monkeypatch.setattr(repo, "append_agent_message", finish)
    assert steer(3)["status_code"] == 409
    repo.update_agent_run(key, status="completed", result={"answer": "answer"})
    repo.update_agent_run(key, status="composing", result={"partial": True})
    append(thread, "a", "assistant", "download", payload={"run_id": key, "kind": "download_status"})
    assert repo.get_agent_run(key)["result"] == {"answer": "answer"}
    assert [m["content"] for m in repo.list_agent_messages(thread, "a")][-2:] == ["answer", "download"]


def test_usage_survives_failed_runs_and_resets_daily(repo):
    set_limit(repo, "a", 13)
    tracker = meter(repo, "a", "run")
    binding = bind_usage_tracker(tracker)
    try:
        tracker.begin_round(1)
        record_model_usage({"input_tokens": 3, "output_tokens": 4}, model="model")
        tracker.finish_round(1, fallback_usage={"total_tokens": 7})
        tracker.begin_round(2)
        tracker.finish_round(2, fallback_usage={"prompt_tokens": 5, "completion_tokens": 1})
    finally:
        reset_usage_tracker(binding)
    assert balance(repo, "a")["input_tokens"] == 8
    assert balance(repo, "a")["output_tokens"] == 5
    with pytest.raises(ValueError):
        tracker.before_request()
    assert balance(repo, "b")["remaining"] is None
    with repo.session() as db, db.begin():
        rows = db.scalars(select(AgentTokenCharge)).all()
        assert len(rows) == 2
        for row in rows:
            row.day = "1999-01-01"
    require_balance(repo, "a")
    assert balance(repo, "a")["remaining"] == 13
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda n: meter(repo, "b", str(n)).record({"total_tokens": 3}), range(12)))
    assert balance(repo, "b")["used"] == 36


def test_admin_and_self_api(repo):
    def manage():
        raise HTTPException(403)

    app = FastAPI()
    app.include_router(build_agent_steering_router(lambda: SimpleNamespace(repository=repo), lambda: {"id": "a"}, manage))
    url = "/api/v1/agent/tokens"
    with TestClient(app) as client:
        assert client.get(url).json()["remaining"] is None
        assert client.get(url + "/b").status_code == 403
        assert client.put(url + "/a", json={"daily_limit": 5}).status_code == 403
        app.dependency_overrides[manage] = lambda: {"id": "admin"}
        for limit in (-1, True, 0.1, "0"):
            assert client.put(url + "/a", json={"daily_limit": limit}).status_code == 422
        for limit in (10, 0, None):
            assert client.put(url + "/a", json={"daily_limit": limit}).status_code == 200
            assert client.get(url).json()["remaining"] == limit


def test_authenticated_daily_limit_replaces_request_counter(tmp_path):
    from ab_monitor.main import create_app
    from agent_test_support import config_for

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        setup = client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"})
        assert setup.status_code == 200
        url = "/api/v1/agent/tokens"
        owner = setup.json()["user"]["id"]
        assert client.get(url).json()["remaining"] is None
        assert client.put(f"{url}/{owner}", json={"daily_limit": 100}).status_code == 200
        for n in range(21):
            response = client.post("/api/v1/discover/ai-search", json={"content": f"request {n}"})
            assert response.status_code == 200
        assert client.get(url).json()["remaining"] == 100
        assert client.put(f"{url}/{owner}", json={"daily_limit": 0}).status_code == 200
        denied = client.post("/api/v1/discover/ai-search", json={"content": "next"})
        assert denied.status_code in (400, 409, 429)
        assert "Token" in denied.text


def test_worker_ledger_and_download_receipt(repo):
    from agent_test_support import ModelMonitor

    class AI:
        def available(self):
            return True

        def chat_tools(self, *args, **kwargs):
            usage = {"prompt_tokens": 12, "completion_tokens": 8}
            record_model_usage(usage, model="local")
            return {"role": "assistant", "content": "不用谢。", "_usage": usage}

        def chat_json(self, *args, **kwargs):
            return {"claims_action": False, "promises_future_action": False}

    monitor = ModelMonitor()
    monitor.model = AI()
    service = AgentService(runtime_with_jobs(repository=repo, monitor=monitor, legacy=FakeLegacy()))
    request = service.enqueue({"id": "owner", "username": "owner"}, "谢谢")
    service.run_job(request["job"]["id"])
    run_id = request["run"]["id"]
    assert repo.get_agent_run(run_id)["status"] == "completed"
    assert balance(repo, "owner")["used"] == 20
    service._report_download_to_thread({"owner_id": "owner", "run_id": run_id}, True, "已提交")
    result = service.thread_payload(request["thread_id"], "owner")
    assert [m["content"] for m in result["messages"]][-2:] == ["不用谢。", "已提交"]
    assert result["latest_run"]["result"]["answer"] == "不用谢。"
