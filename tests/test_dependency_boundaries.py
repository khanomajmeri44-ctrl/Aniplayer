"""Adversarial fixtures for architectural gates and public job projection."""
from __future__ import annotations

import runpy
from pathlib import Path

import pytest
from ab_monitor.jobs import BackgroundJobService, JobActor

ROOT = Path(__file__).resolve().parents[1]
CHECKER = runpy.run_path(str(ROOT / "tools/check_job_domain_boundaries.py"))


@pytest.mark.parametrize("source", [
    "runtime.jobs._store.replace_all({})",
    "runtime.jobs.agent.execution._service.recover_stale()",
    "port = runtime.jobs.media.queries\nname = '_service'\ngetattr(port, name).get('id')",
    "service = runtime.jobs.quark.submission._service\nservice.claim('id')",
    "runtime.jobs._guarded_update('id', None, {})",
    "runtime.monitor._background_job_store.read()",
    "name = '_store'\ngetattr(runtime.jobs, name).read()",
])
def test_job_gate_rejects_private_storage_escape(tmp_path: Path, source: str) -> None:
    target = tmp_path / "backend/ab_monitor/services/escape.py"
    target.parent.mkdir(parents=True)
    target.write_text(source)
    assert CHECKER["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize("relative,source", [
    ("jobs/accidental.py", "runtime.monitor._set_background_job('id')"),
    ("jobs/legacy_execution.py", "runtime.monitor._set_background_job('id')"),
    ("integrations/legacy.py", "runtime.monitor.jobs_payload(user)"),
    ("services/new.py", "name = '_set_background_job'\ngetattr(runtime.monitor, name)('id')"),
    ("services/new.py", "name = '_set_' + 'background_job'\ngetattr(runtime.monitor, name)('id')"),
    ("services/new.py", "core = runtime.monitor\ngetattr(core, requested_method)('id')"),
])
def test_job_gate_rejects_package_and_dynamic_access(tmp_path: Path, relative: str, source: str) -> None:
    target = tmp_path / "backend/ab_monitor" / relative
    target.parent.mkdir(parents=True)
    target.write_text(source)
    assert CHECKER["main"](["--root", str(tmp_path)]) == 1


def test_job_gate_rejects_retired_modern_monitor_lock_wiring(tmp_path: Path) -> None:
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text("class ModernMonitor:\n    def __init__(self):\n        self.job_lock = jobs_store.lock\n")
    assert CHECKER["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize("relative,method,accepted", [
    ("jobs/store.py", "read", True),
    ("jobs/store.py", "export_store", False),
    ("services/escape.py", "read", False),
])
def test_lifetime_store_private_access_has_exact_owner_and_method(
    tmp_path: Path, relative: str, method: str, accepted: bool,
) -> None:
    target = tmp_path / "backend/ab_monitor" / relative
    target.parent.mkdir(parents=True)
    target.write_text(f"class LifetimeJobStore:\n    def {method}(self):\n        return self._store.read()\n")
    assert CHECKER["main"](["--root", str(tmp_path)]) == (0 if accepted else 1)


@pytest.mark.parametrize("relative,owner,method,call,accepted", [
    ("jobs/ports.py", "DomainJobExecution", "defer", "return self._service.defer_execution('id')", True),
    ("jobs/ports.py", "DomainJobExecution", "defer", "return self._service.claim('id')", False),
    ("jobs/ports.py", "DomainJobSubmission", "defer", "return self._service.defer_execution('id')", False),
    ("services/escape.py", "DomainJobExecution", "defer", "return self._service.defer_execution('id')", False),
    ("jobs/ports.py", "DomainJobExecution", "export", "return self._service.defer_execution('id')", False),
    ("jobs/ports.py", "DomainJobExecution", "defer", "engine = self._service", False),
])
def test_job_deferral_gate_has_only_the_exact_capability_facade(
    tmp_path: Path, relative: str, owner: str, method: str, call: str, accepted: bool,
) -> None:
    target = tmp_path / "backend/ab_monitor" / relative
    target.parent.mkdir(parents=True)
    target.write_text(f"class {owner}:\n    def {method}(self):\n        {call}\n")
    assert CHECKER["main"](["--root", str(tmp_path)]) == (0 if accepted else 1)


def test_job_public_projection_redacts_text_and_whitelists_nested_fields() -> None:
    row = {"id": "job", "type": "quark_fetch", "status": "failed", "title": "fetch",
           "message": "saved to /mnt/nas/private/file.mp4 at 10.220.110.30 password=never-public",
           "error": r"failed C:\Users\owner\secret.mp4 token=opaque-token",
           "ai_error_summary": "Authorization: Bearer opaque-bearer",
           "result": {"message": "https://user:pass@example.invalid/?access_token=opaque-query", "payload": "private"},
           "series_pair": {"key": "pair", "left_title": "A", "right_title": "B", "password": "nested-secret"},
           "payload": {"secret": "private"}, "exec_token": "claim-secret", "action_key": "private"}
    public = BackgroundJobService.public_projection(row)
    serialized = str(public)
    for secret in ("/mnt/nas", "10.220.110.30", "never-public", "opaque-token", "opaque-bearer", "opaque-query", "user:pass", "nested-secret", "claim-secret", r"C:\Users"):
        assert secret not in serialized
    assert public["series_pair"] == {"key": "pair", "left_title": "A", "right_title": "B"}
    assert row["exec_token"] == "claim-secret"


def test_admin_projection_keeps_diagnostic_paths_but_masks_credentials() -> None:
    row = {"id": "job", "type": "upload_finalize", "status": "failed", "message": "/mnt/nas/movie.mp4 password=secret"}
    public = BackgroundJobService.public_projection(row, actor=JobActor(user_id="admin", is_admin=True))
    assert "/mnt/nas/movie.mp4" in public["message"]
    assert "secret" not in public["message"]


def test_sse_actual_iterator_uses_job_service_and_releases_connection(tmp_path: Path) -> None:
    import asyncio
    import json
    from types import SimpleNamespace

    import ab_monitor.main as main
    from ab_monitor.config import AppConfig
    from ab_monitor.jobs import JobSubmission, SqliteJobStore
    from ab_monitor.repositories.state import StateRepository
    from starlette.requests import Request

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    owner = JobActor(user_id="sse-owner")
    own = jobs.submit(JobSubmission(job_type="quark_fetch", title="own", actor=owner,
                                    message="/mnt/nas/private password=hidden")).job
    jobs.submit(JobSubmission(job_type="quark_fetch", title="other", actor=JobActor(user_id="other")))
    config = AppConfig(root_dir=tmp_path, legacy_module=ROOT / "ab_bangumi_monitor.py", state_db=tmp_path / "state.db",
                       frontend_dist=tmp_path / "frontend", upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "releases",
                       host="127.0.0.1", port=0, worker_poll_seconds=1, worker_concurrency=2, public_https=False)
    app = main.create_app(config)
    endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", "") == "/api/v1/events")

    class PoisonMonitor:
        def __getattribute__(self, name: str) -> object:
            raise AssertionError(f"SSE must not access the old Monitor: {name}")

    async def stream() -> None:
        async def receive() -> dict[str, object]:
            return {"type": "http.request", "body": b"", "more_body": False}
        request = Request({"type": "http", "method": "GET", "path": "/api/v1/events", "headers": [], "app": app}, receive)
        rt = SimpleNamespace(jobs=jobs.capabilities(), monitor=PoisonMonitor())
        response = await endpoint(request, rt, {"id": owner.user_id, "is_admin": False})
        try:
            event = await anext(response.body_iterator)
            assert event.startswith(b"event: jobs\ndata: ")
            rows = json.loads(event.decode().split("data: ", 1)[1])
            assert [row["id"] for row in rows] == [own["id"]]
            assert "/mnt/nas" not in str(rows) and "hidden" not in str(rows)
            assert main._SSE_CONNECTIONS[owner.user_id] == 1
        finally:
            await response.body_iterator.aclose()
        assert owner.user_id not in main._SSE_CONNECTIONS
    asyncio.run(stream())


@pytest.mark.parametrize("source", [
    "def bad():\n    field = '_set_background_job'\n    getattr(runtime.monitor, field)('id')\ndef good():\n    field = 'status_snapshot'\n",
    "def bad():\n    target = runtime.monitor\n    getattr(target, requested)('id')\ndef good():\n    target = object()\n",
    "field = '_set_background_job'\ngetattr(runtime.monitor, field)('id')\nfield = 'status_snapshot'\n",
])
def test_job_gate_does_not_lose_bindings_across_scopes(tmp_path: Path, source: str) -> None:
    target = tmp_path / "backend/ab_monitor/services/new.py"
    target.parent.mkdir(parents=True)
    target.write_text(source)
    assert CHECKER["main"](["--root", str(tmp_path)]) == 1


def test_job_resolver_requires_explicit_service_injection(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ab_monitor.jobs import SqliteJobStore, resolve_job_capabilities
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    implicit = SimpleNamespace(monitor=SimpleNamespace(background_jobs=jobs))
    with pytest.raises(TypeError):
        resolve_job_capabilities(implicit)
    ports = jobs.capabilities()
    assert resolve_job_capabilities(SimpleNamespace(jobs=ports)) is ports
    with pytest.raises(TypeError):
        resolve_job_capabilities(SimpleNamespace(jobs=jobs))


@pytest.fixture
def authenticated_job_app(tmp_path: Path):
    from types import SimpleNamespace

    from ab_monitor.config import AppConfig
    from ab_monitor.identity.service import AuthStore
    from ab_monitor.jobs import JobSubmission, SqliteJobStore
    from ab_monitor.main import create_app
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    auth = AuthStore(tmp_path / "auth.json")
    users = [{"id": "transport-owner", "username": "synthetic-user", "role": "user", "enabled": True},
             {"id": "transport-admin", "username": "synthetic-admin", "role": "admin", "enabled": True}]
    auth.data["users"] = users
    sessions = {user["role"]: auth.make_session(user) for user in users}
    own = jobs.submit(JobSubmission(job_type="quark_fetch", title="own", actor=JobActor.from_user(users[0]),
                                    message="/mnt/nas/private password=hidden")).job
    foreign = jobs.submit(JobSubmission(job_type="quark_fetch", title="foreign", actor=JobActor(user_id="foreign"))).job
    system = jobs.submit(JobSubmission(job_type="scrape_review", title="system", actor=JobActor.system(),
                                       extra={"system_task": True})).job
    config = AppConfig(root_dir=tmp_path, legacy_module=ROOT / "ab_bangumi_monitor.py", state_db=tmp_path / "state.db",
                       frontend_dist=tmp_path / "frontend", upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "releases",
                       host="127.0.0.1", port=0, worker_poll_seconds=1, worker_concurrency=2, public_https=False)
    app = create_app(config)
    class PoisonMonitor:
        def __getattribute__(self, name: str) -> object:
            raise AssertionError(f"task transport must not access old core: {name}")
    app.state.runtime = SimpleNamespace(jobs=jobs.capabilities(), repository=repository, web_auth=auth, monitor=PoisonMonitor())
    yield app, jobs, sessions, own, foreign, system
    repository.engine.dispose()


def test_task_http_uses_verified_session_and_ignores_forged_admin_fields(authenticated_job_app) -> None:
    import asyncio

    import httpx

    app, jobs, sessions, own, foreign, system = authenticated_job_app
    async def check() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            assert (await client.get("/api/v1/jobs")).status_code == 401
            client.cookies.set("ab_monitor_session", sessions["user"])
            response = await client.get("/api/v1/jobs?is_admin=true&role=admin")
            assert response.status_code == 200
            assert [row["id"] for row in response.json()["jobs"]] == [own["id"]]
            assert "/mnt/nas" not in response.text and "hidden" not in response.text
            for target in [foreign, system]:
                response = await client.post("/api/v1/jobs/action", json={"job_id": target["id"], "action": "cancel", "is_admin": True, "role": "admin"})
                assert response.status_code == 400
                assert jobs.get(target["id"])["status"] == "queued"
            client.cookies.set("ab_monitor_session", sessions["admin"])
            response = await client.get("/api/v1/jobs")
            assert response.status_code == 200 and [row["id"] for row in response.json()["jobs"]] == [system["id"]]
            response = await client.post("/api/v1/jobs/action", json={"job_id": system["id"], "action": "cancel"})
            assert response.status_code == 200 and jobs.get(system["id"])["status"] == "canceled"
    asyncio.run(check())


def test_task_sse_asgi_transport_authenticates_and_cleans_up_on_disconnect(authenticated_job_app) -> None:
    import asyncio
    import json

    import ab_monitor.main as main

    app, _jobs, sessions, own, _foreign, _system = authenticated_job_app
    async def check() -> None:
        disconnected = asyncio.Event()
        messages: list[dict] = []
        initial = [True]
        async def receive() -> dict:
            if initial[0]:
                initial[0] = False
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}
        async def send(message: dict) -> None:
            messages.append(message)
            if b"event: jobs" in message.get("body", b""):
                disconnected.set()
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
                 "method": "GET", "scheme": "http", "path": "/api/v1/events", "raw_path": b"/api/v1/events",
                 "query_string": b"is_admin=true&role=admin", "root_path": "", "server": ("testserver", 80),
                 "client": ("127.0.0.1", 12345),
                 "headers": [(b"host", b"testserver"), (b"cookie", ("ab_monitor_session=" + sessions["user"]).encode())]}
        await asyncio.wait_for(app(scope, receive, send), timeout=3)
        start = next(message for message in messages if message["type"] == "http.response.start")
        assert start["status"] == 200
        assert dict(start["headers"])[b"content-type"].startswith(b"text/event-stream")
        body = b"".join(message.get("body", b"") for message in messages)
        rows = json.loads(body.decode().split("data: ", 1)[1].split("\n\n", 1)[0])
        assert [row["id"] for row in rows] == [own["id"]]
        assert b"/mnt/nas" not in body and b"hidden" not in body
        assert "transport-owner" not in main._SSE_CONNECTIONS
    asyncio.run(check())


@pytest.mark.parametrize("source", [
    "field = 'status_snapshot'\n[getattr(runtime.monitor, field)() for field in ['_set_background_job']]\n",
    "field = '_set_background_job'\ndef bad():\n    global field\n    getattr(runtime.monitor, field)('id')\n    field = 'status_snapshot'\n",
    "def outer():\n    field = '_set_background_job'\n    def inner():\n        nonlocal field\n        getattr(runtime.monitor, field)('id')\n        field = 'status_snapshot'\n",
    "lookup = getattr\nlookup(runtime.monitor, '_set_background_job')('id')\n",
    "from builtins import getattr as lookup\nlookup(runtime.monitor, requested)('id')\n",
    "import builtins as builtin\nbuiltin.getattr(runtime.monitor, requested)('id')\n",
])
def test_job_gate_rejects_comprehension_closures_and_accessor_aliases(tmp_path: Path, source: str) -> None:
    target = tmp_path / "backend/ab_monitor/services/new.py"
    target.parent.mkdir(parents=True)
    target.write_text(source)
    assert CHECKER["main"](["--root", str(tmp_path)]) == 1
