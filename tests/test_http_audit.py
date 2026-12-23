"""Audit delivery, responsiveness and retention with isolated ASGI and SQLite instances."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from ab_monitor.api.request_audit import _offload
from ab_monitor.main import create_app
from ab_monitor.repositories.models import AuditEvent
from ab_monitor.repositories.state import StateRepository
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from test_modern_architecture import config_for


def test_blocked_audit_writer_does_not_block_unrelated_health_request(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config)) as client, ThreadPoolExecutor(max_workers=2) as pool:
        repo = client.app.state.runtime.repository
        started = threading.Event()
        seen_loop = []

        def about_to_write(_conn, _cursor, statement, _params, _context, _many):
            if statement.startswith("INSERT INTO audit_events"):
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    seen_loop.append(False)
                else:
                    seen_loop.append(True)
                started.set()

        with closing(sqlite3.connect(config.state_db)) as busy:
            busy.execute("BEGIN IMMEDIATE")
            event.listen(repo.engine, "before_cursor_execute", about_to_write)
            try:
                mutation = pool.submit(client.post, "/api/v1/auth/qr/exchange", json={},
                                       headers={"X-Request-ID": "pending-audit"})
                assert started.wait(5)
                live = pool.submit(client.get, "/health/live")
                assert live.result(timeout=2).json()["ok"] is True
                assert not mutation.done(), "Write response must wait for its own audit transaction"
            finally:
                busy.rollback()
                event.remove(repo.engine, "before_cursor_execute", about_to_write)
        assert mutation.result(timeout=5).status_code == 422
        assert seen_loop == [False]
        rows = [r for r in repo.audit_events() if r["request_id"] == "pending-audit"]
        assert len(rows) == 1
        assert rows[0]["action"] == "http.post" and rows[0]["details"] == {"status": 422}


def test_ordinary_audit_error_preserves_response_and_chunk_exclusion(tmp_path, monkeypatch, caplog) -> None:
    with TestClient(create_app(config_for(tmp_path))) as client:
        repo = client.app.state.runtime.repository
        calls = []

        def failed(*args):
            calls.append(args)
            raise RuntimeError("synthetic private database parameter")

        monkeypatch.setattr(repo, "record_audit", failed)
        assert client.get("/health/live").status_code == 200
        client.post("/api/v1/uploads/unused/chunks", content=b"x")
        assert not calls
        reply = client.post("/api/v1/auth/qr/exchange?unused=private", json={},
                            headers={"X-Request-ID": "test-failure"})
        assert reply.status_code == 422 and reply.headers["X-Request-ID"] == "test-failure"
        assert calls == [("test-failure", None, "http.post", "/api/v1/auth/qr/exchange", {"status": 422})]
        messages = [r.getMessage() for r in caplog.records if "audit write failed" in r.getMessage()]
        assert len(messages) == 1 and "test-failure" in messages[0] and "RuntimeError" in messages[0]
        assert "private" not in messages[0] and "parameter" not in messages[0]


def _raw(repo):
    with repo.session() as db:
        return [(row.action, row.resource, row.details_json)
                for row in db.scalars(select(AuditEvent).order_by(AuditEvent.id))]


@pytest.mark.parametrize("historical", [False, True])
def test_invites_registration_and_qr_do_not_publish_credentials(tmp_path, historical):
    repo = StateRepository(tmp_path / "audit.db")
    repo.initialize()
    fixtures = [
        ("invite.create", "CODE-SAMPLE", {"name": "private name", "via": "agent", "expires_days": 7}),
        ("auth.invite_register", "local@example.invalid", {"invite": "CODE-SAMPLE", "permissions": ["read"]}),
        ("auth.qr.approve", "old-ticket", {"device": "private device"}),
        ("auth.qr.exchange", "other-ticket", {"device": "other private device"}),
        ("invite.create", "12345678", {"invite_id": "CODE-SAMPLE", "max_uses": {"field": "private"}}),
    ]
    for action, resource, details in fixtures:
        if historical:
            with repo.session() as db, db.begin():
                db.add(AuditEvent(request_id="req", actor_id="u", action=action, resource=resource,
                                  details_json=json.dumps(details), created_at=100.0))
        else:
            repo.record_audit("req", "u", action, resource, details)
    before = _raw(repo)
    viewed = repo.audit_events()
    assert [row["action"] for row in viewed] == [row[0] for row in reversed(fixtures)]
    assert all(row["actor_id"] == "u" and row["request_id"] == "req" for row in viewed)
    assert viewed[-1]["details"] == {"via": "agent", "expires_days": 7}
    for secret in ["CODE-SAMPLE", "12345678", "example.invalid", "-ticket", "private"]:
        assert secret not in json.dumps(viewed)
        assert (secret in json.dumps(before)) is historical
    assert _raw(repo) == before


def test_invite_api_returns_code_only_to_manager_and_audits_numeric_id(tmp_path, monkeypatch):
    with TestClient(create_app(config_for(tmp_path))) as client:
        assert client.get("/api/v1/audit").status_code == 401
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).is_success
        repo = client.app.state.runtime.repository
        read = repo.audit_events
        inside = []

        def observed(limit):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                inside.append(False)
            else:
                inside.append(True)
            return read(limit)

        monkeypatch.setattr(repo, "audit_events", observed)
        created = client.post("/api/v1/invites", json={"name": "internal label", "expires_days": 2, "max_uses": 4})
        invite = created.json()["invite"]
        assert invite["code"] and invite["id"]
        audit = client.get("/api/v1/audit?limit=50")
        assert audit.is_success and inside == [False]
        record = next(row for row in audit.json()["events"] if row["action"] == "invite.create")
        assert record["details"]["invite_id"] == invite["id"]
        assert record["details"]["max_uses"] == 4 and record["details"]["expires_days"] == 2
        assert record["actor_id"]
        for text in (audit.text, json.dumps(_raw(repo))):
            assert invite["code"] not in text and "internal label" not in text


@pytest.mark.parametrize("step", [1, 3])
def test_audit_rollover_uses_row_count_for_sparse_ids(tmp_path, step):
    repo = StateRepository(tmp_path / "audit.db")
    repo.initialize()
    with repo.engine.begin() as connection:
        connection.exec_driver_sql(
            "WITH RECURSIVE seed(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seed WHERE n<9999) "
            "INSERT INTO audit_events (id,request_id,action,resource,details_json,created_at) "
            "SELECT n*?, 'old', 'http.patch', '/demo', '{}', n FROM seed", (step,),
        )
    statements = []
    event.listen(repo.engine, "before_cursor_execute", lambda _c, _cur, stmt, *_: statements.append(stmt.lower()))
    repo.record_audit("one", None, "http.put", "/new", {})
    assert len(_raw(repo)) == 10_000
    if step == 1:
        assert not any("count(" in s for s in statements)
    repo.record_audit("two", None, "http.put", "/new", {})
    with repo.session() as db:
        ids = list(db.scalars(select(AuditEvent.id).order_by(AuditEvent.id)))
    assert len(ids) == 9000 and ids[0] == 1002 * step
    assert [r["request_id"] for r in repo.audit_events(2)] == ["two", "one"]
    assert len(repo.audit_events(0)) == 1 and len(repo.audit_events(10000)) == 500


def test_queued_writes_survive_request_cancellation_without_occupying_other_threads():
    async def run():
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
        started, release = threading.Event(), threading.Event()
        order = []

        def blocked():
            started.set()
            if not release.wait(5):
                raise TimeoutError("write was not released")
            order.append("first")

        async with anyio.create_task_group() as tasks:
            try:
                tasks.start_soon(_offload, request, blocked)
                assert await anyio.to_thread.run_sync(started.wait, 3)
                limiter = request.app.state.audit_writes
                tasks.start_soon(_offload, request, lambda: order.append("next"))
                with anyio.fail_after(3):
                    while not limiter.statistics().tasks_waiting:
                        await anyio.sleep(0.01)
                    assert not order
                    assert await anyio.to_thread.run_sync(lambda: "ok") == "ok"
                tasks.cancel_scope.cancel()
            finally:
                release.set()
        assert order == ["first", "next"]
        assert limiter.borrowed_tokens == 0 and limiter.statistics().tasks_waiting == 0

    anyio.run(run)
