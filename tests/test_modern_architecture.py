from __future__ import annotations

import dataclasses
import io
import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
from ab_monitor.config import AppConfig
from ab_monitor.export_legacy import export_legacy
from ab_monitor.integrations.legacy import SqliteCacheAdapter, build_runtime
from ab_monitor.main import create_app
from ab_monitor.migrate import migrate
from ab_monitor.playback import embedded_rules, font_rules, subtitle_rules
from ab_monitor.repositories.models import ResumableUpload
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.rate_limit import SlidingWindowLimiter
from ab_monitor.services.uploads import ResumableUploadService
from fastapi.testclient import TestClient
from job_domain_test_support import inject_agent_tool_ports, inject_netdisk_test_ports
from runtime_test_support import graph_for, identity_for, job_store_for, jobs_for
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]


def test_episode_source_selection_accepts_server_derived_rss_source() -> None:
    from legacy_test_support import load_legacy_module

    legacy = load_legacy_module(ROOT / "ab_bangumi_monitor.py")
    sources = [
        {"episode": 2, "url": "https://example.test/2.torrent", "hash": "b" * 40},
        {"episode": 1, "url": "https://example.test/1.torrent", "hash": "a" * 40},
    ]
    assert legacy.matching_episode_source(sources, 1)["url"].endswith("/1.torrent")
    assert legacy.matching_episode_source(sources, 1, source_hash="a" * 40)["episode"] == 1
    assert legacy.matching_episode_source(sources, 1, source_url="https://example.test/wrong") is None


def config_for(root: Path) -> AppConfig:
    return AppConfig(
        root_dir=root,
        legacy_module=ROOT / "ab_bangumi_monitor.py",
        state_db=root / "state.db",
        frontend_dist=ROOT / "frontend-dist",
        upload_dir=root / "uploads",
        app_releases_dir=root / "app-releases",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=2,
        public_https=False,
    )


def test_sqlite_wal_cache_and_preferences(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    with repository.engine.connect() as connection:
        assert connection.execute(text("PRAGMA journal_mode")).scalar_one().lower() == "wal"
        assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1

    repository.set_cache("demo", "one", {"value": 1}, ts=100.0)
    assert repository.get_cache_entry("demo", "one") == {
        "ts": 100.0,
        "expires_at": None,
        "value": {"value": 1},
    }
    assert repository.patch_preferences("u1", {"mine_only": True})["mine_only"] is True
    assert repository.patch_preferences("u1", {"status_filter": "completed"}) == {
        "mine_only": True,
        "status_filter": "completed",
    }


def test_sqlite_cache_adapter_uses_short_lived_l1_and_updates_it(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    adapter = SqliteCacheAdapter(repository)
    repository.set_cache("demo", "one", {"value": 1})
    assert adapter.get_any("demo", "one") == {"value": 1}
    repository.set_cache("demo", "one", {"value": 2})
    assert adapter.get_any("demo", "one") == {"value": 1}
    adapter.set("demo", "one", {"value": 3})
    assert adapter.get_any("demo", "one") == {"value": 3}


def test_sqlite_cache_adapter_rejects_future_timestamp(tmp_path: Path, monkeypatch) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.set_cache("demo", "future", {"value": 1}, ts=1_000.0)
    adapter = SqliteCacheAdapter(repository)
    monkeypatch.setattr("ab_monitor.persistence.cache.time.time", lambda: 100.0)

    assert adapter.get("demo", "future", ttl=3_600) is None
    assert adapter.get_any("demo", "future") == {"value": 1}


def test_sliding_window_rate_limiter_expires_old_requests() -> None:
    limiter = SlidingWindowLimiter()
    assert limiter.check("one", 2, 10, now=100) == (True, 0)
    assert limiter.check("one", 2, 10, now=101) == (True, 0)
    allowed, retry_after = limiter.check("one", 2, 10, now=102)
    assert allowed is False
    assert retry_after == 9
    assert limiter.check("one", 2, 10, now=111) == (True, 0)


def test_sliding_window_rate_limiter_has_a_hard_key_bound() -> None:
    limiter = SlidingWindowLimiter()
    for index in range(limiter.MAX_KEYS + 500):
        assert limiter.check(f"random-{index}", 2, 300, now=100) == (True, 0)
    assert len(limiter._events) == limiter.MAX_KEYS


def test_subtitle_language_priority_and_hls_timeline_alignment(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert not hasattr(runtime, "_legacy")
        assert embedded_rules.subtitle_language_label("字幕 JPSC") == "中文 - 简体"
        assert embedded_rules.subtitle_language_label("字幕 JPTC") == "中文 - 繁体"
        offset = subtitle_rules.subtitle_player_timeline_offset(0.25, 120.5)
        assert offset == -120.25
        adjusted = subtitle_rules.adjust_vtt_for_player(
            "WEBVTT\n\n00:02:05.000 --> 00:02:07.000\n测试\n",
            offset=offset,
        )
        assert "00:00:04.750 --> 00:00:06.750" in adjusted
    finally:
        runtime.close()


def test_high_fidelity_subtitle_filters_preserve_ass_layout_and_seek_time(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert not hasattr(runtime, "_legacy")
        fonts = tmp_path / "fonts"
        fonts.mkdir()
        ass_path = tmp_path / "styled.ass"
        ass_path.write_text("[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n", encoding="utf-8")

        assert embedded_rules.subtitle_render_mode_for_codec("ass") == "burn"
        assert embedded_rules.subtitle_render_mode_for_codec("ssa") == "burn"
        assert embedded_rules.subtitle_render_mode_for_codec("hdmv_pgs_subtitle") == "burn"
        assert embedded_rules.subtitle_render_mode_for_codec("srt") == "track"

        external_filter = subtitle_rules.ffmpeg_text_subtitle_filter(ass_path, fonts, "ass", 1920, 1080)
        assert external_filter.startswith("ass=")
        assert "original_size=1920x1080" in external_filter
        assert "shaping=complex" in external_filter

        embedded_filter = subtitle_rules.ffmpeg_text_subtitle_filter(
            tmp_path / "episode.mkv", fonts, "ass", 1920, 1080, stream_ordinal=1
        )
        assert embedded_filter.startswith("subtitles=")
        assert ":si=1:" in embedded_filter
        assert "wrap_unicode=1" in embedded_filter

        chain = subtitle_rules.ffmpeg_subtitle_timeline_chain(embedded_filter, "scale=-2:1080", 123.5)
        assert chain.startswith("setpts=PTS+123.500/TB,")
        assert ",setpts=PTS-123.500/TB," in chain
    finally:
        runtime.close()


def test_subtitle_font_catalog_stamp_changes_with_uploaded_fonts(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert not hasattr(runtime, "_legacy")
        fonts = tmp_path / "fonts"
        fonts.mkdir()
        before = font_rules.subtitle_font_catalog_stamp(fonts)
        (fonts / "custom.ttf").write_bytes(b"font-one")
        after = font_rules.subtitle_font_catalog_stamp(fonts)
        assert before != after
        (fonts / "ignored.txt").write_text("ignored", encoding="utf-8")
        assert font_rules.subtitle_font_catalog_stamp(fonts) == after
    finally:
        runtime.close()


def test_cache_updates_are_serialized_in_process(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.set_cache("counter", "value", 0)

    def increment(_: int) -> None:
        repository.update_cache("counter", "value", lambda value: int(value or 0) + 1)

    with ThreadPoolExecutor(max_workers=12) as executor:
        list(executor.map(increment, range(100)))
    assert repository.get_cache_entry("counter", "value")["value"] == 100


def test_legacy_migration_is_idempotent_and_preserves_auth(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    auth = {
        "version": 1,
        "session_secret": "stable-secret",
        "users": [
            {
                "id": "u1",
                "username": "owner",
                "role": "admin",
                "enabled": True,
                "permissions": ["monitor.view"],
                "password_hash": "pbkdf2_sha256$1$bad$bad",
                "created_at": "2026-01-01T00:00:00+08:00",
            }
        ],
    }
    (tmp_path / "auth.json").write_text(json.dumps(auth), encoding="utf-8")
    (tmp_path / "app-settings.json").write_text(json.dumps({"version": 1, "follow": {"quick_auto_default": True}}), encoding="utf-8")
    (tmp_path / "cache.json").write_text(json.dumps({"subjects": {"1": {"ts": 123, "value": {"id": 1}}}}), encoding="utf-8")
    dry_run = migrate(config, dry_run=True)
    assert dry_run["users"] == 1
    assert config.state_db.exists() is False
    first = migrate(config)
    second = migrate(config)
    repository = StateRepository(config.state_db)
    repository.initialize()
    assert first["users"] == 1
    assert second["skipped"] is True
    assert repository.load_auth()["session_secret"] == "stable-secret"
    assert repository.load_auth()["users"][0]["username"] == "owner"
    assert repository.get_cache_entry("subjects", "1")["value"] == {"id": 1}

    repository.patch_preferences("u1", {"mine_only": True})
    exported = export_legacy(config, backup=False)
    assert exported["users"] == 1
    assert json.loads((tmp_path / "auth.json").read_text(encoding="utf-8"))["session_secret"] == "stable-secret"
    exported_cache = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
    assert exported_cache["subjects"]["1"]["value"] == {"id": 1}


def test_resumable_upload_enforces_offset_and_size(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    service = ResumableUploadService(repository, tmp_path / "uploads")
    upload = service.create("u1", "episode.mkv", 6, {})
    first = service.append("u1", upload["id"], 0, io.BytesIO(b"abc"), 3)
    assert first["received_size"] == 3
    try:
        service.append("u1", upload["id"], 1, io.BytesIO(b"def"), 3)
    except ValueError as exc:
        assert "offset mismatch" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("offset mismatch was accepted")
    second = service.append("u1", upload["id"], 3, io.BytesIO(b"def"), 3)
    assert second["received_size"] == 6
    completed = service.complete("u1", upload["id"], {})
    assert completed["state"] == "uploaded"
    assert Path(completed["temp_path"]).read_bytes() == b"abcdef"


def test_fastapi_health_auth_preferences_and_legacy_contract(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["ok"] is True
        assert health.headers["x-content-type-options"] == "nosniff"
        assert client.get("/health/live").status_code == 200
        ready = client.get("/health/ready")
        assert ready.status_code == 200
        # VULN-009: the unauthenticated probe exposes only the verdict.
        assert ready.json() == {"ok": True}

        initial = client.get("/api/v1/auth/state").json()
        assert initial["initialized"] is False
        assert client.get("/static/fonts/private.ttf").status_code == 401
        assert client.get("/api/v1/media-roots").status_code == 401
        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text
        state = client.get("/api/v1/auth/state")
        assert state.status_code == 200
        assert state.json()["authenticated"] is True
        assert client.get("/api/v1/media-roots").status_code == 200

        legacy_entry = client.get("/legacy-entry?target=subtitles", follow_redirects=False)
        assert legacy_entry.status_code == 410
        assert legacy_entry.json()["error"] == "legacy_ui_removed"
        replace_entry = client.get(
            "/legacy-entry?target=replace&bangumi_id=17&episode=3", follow_redirects=False
        )
        assert replace_entry.status_code == 410
        upload_entry = client.get(
            "/legacy-entry?target=upload&bangumi_id=17&episode=3", follow_redirects=False
        )
        assert upload_entry.status_code == 410
        assert client.get("/legacy-entry?target=replace", follow_redirects=False).status_code == 410
        assert client.get("/legacy-entry?target=outside", follow_redirects=False).status_code == 410
        legacy_page = client.get("/legacy")
        assert legacy_page.status_code == 410
        assert legacy_page.json()["error"] == "legacy_ui_removed"

        patched = client.patch(
            "/api/v1/preferences",
            json={
                "mine_only": True,
                "status_filter": "ongoing",
                "danmaku_enabled": False,
                "danmaku_settings": {
                    "show_scrolling": True,
                    "show_fixed": False,
                    "show_colored": True,
                    "scale_with_screen": True,
                    "display_area": 0.75,
                    "density": "sparse",
                    "opacity": 0.7,
                    "font_scale": 1.1,
                    "speed": 1.2,
                    "font_id": "0123456789abcdef",
                },
            },
        )
        assert patched.status_code == 200
        assert patched.json()["preferences"]["mine_only"] is True
        preferences = client.get("/api/v1/preferences").json()["preferences"]
        assert preferences["status_filter"] == "ongoing"
        assert preferences["danmaku_enabled"] is False
        assert "danmaku_font" not in preferences
        assert preferences["danmaku_settings"]["density"] == "sparse"
        assert preferences["danmaku_settings"]["font_id"] == "0123456789abcdef"
        assert preferences["danmaku_settings"]["display_area"] == 0.75
        client.app.state.runtime.web_playback = __import__("dataclasses").replace(
            client.app.state.runtime.web_playback, fonts=lambda: [
            {
                "id": "0123456789abcdef",
                "family": "Demo Font",
                "name": "Demo.ttf",
                "format": "ttf",
                "source": "uploaded",
                "url": "/static/fonts/Demo.ttf",
                "size": 999,
                "mtime": 123,
                "path": "/server/private/Demo.ttf",
            },
            {
                "id": "fedcba9876543210fedcba98",
                "family": "System Demo",
                "name": "System.otf",
                "format": "otf",
                "source": "system",
                "url": "/api/subtitle-fonts/system?id=fedcba9876543210fedcba98",
            },
            {
                "id": "invalid",
                "family": "Rejected",
                "source": "system",
                "url": "https://attacker.example/font.ttf",
            },
        ])
        font_catalog = client.get("/api/v1/danmaku/fonts")
        assert font_catalog.status_code == 200
        assert font_catalog.headers["cache-control"].startswith("private")
        assert [font["family"] for font in font_catalog.json()["fonts"]] == ["Demo Font", "System Demo"]
        assert "path" not in json.dumps(font_catalog.json())
        uploaded_font = graph_for(client.app.state.runtime).settings.static_dir / "fonts" / "Demo.ttf"
        uploaded_font.parent.mkdir(parents=True, exist_ok=True)
        uploaded_font.write_bytes(b"demo-font")
        served_font = client.get("/static/fonts/Demo.ttf")
        assert served_font.status_code == 200
        assert served_font.content == b"demo-font"
        assert served_font.headers["cache-control"].startswith("private")
        assert client.get("/static/fonts/../app-settings.json").status_code == 404
        invalid_danmaku = client.patch(
            "/api/v1/preferences",
            json={"danmaku_settings": {"display_area": 2}},
        )
        assert invalid_danmaku.status_code == 422
        invalid_danmaku_font = client.patch(
            "/api/v1/preferences",
            json={"danmaku_settings": {"font_id": "../../etc/passwd"}},
        )
        assert invalid_danmaku_font.status_code == 422
        legacy_ignored = client.patch(
            "/api/v1/preferences",
            json={"danmaku_font": "rounded"},
        )
        assert legacy_ignored.status_code == 200
        assert "danmaku_font" not in legacy_ignored.json()["preferences"]
        assert client.get("/api/jobs").status_code == 200
        audit = client.get("/api/v1/audit").json()["events"]
        assert any(event["resource"] == "/api/v1/preferences" and event["actor_id"] for event in audit)
        assert all("password" not in json.dumps(event) for event in audit)


def test_cross_origin_mutation_is_rejected(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        response = client.post(
            "/api/auth/setup",
            headers={"Origin": "https://attacker.example"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert response.status_code == 403
        assert response.json()["error"] == "cross_origin_rejected"


def test_qr_login_requires_confirmation_and_is_single_use(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        setup = client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200
        scanner_session = client.cookies.get("ab_monitor_session")
        assert scanner_session

        client.cookies.clear()
        created = client.post(
            "/api/v1/auth/qr/start",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/140.0"},
            json={},
        )
        assert created.status_code == 200, created.text
        credentials = {
            "ticket": created.json()["ticket"],
            "secret": created.json()["secret"],
        }
        assert created.json()["device"] == "Windows 设备 · Chrome"
        assert created.json()["expires_at"] > time.time()

        assert client.post("/api/v1/auth/qr/inspect", json=credentials).status_code == 401
        wrong = {**credentials, "secret": "x" * len(credentials["secret"])}
        assert client.post("/api/v1/auth/qr/exchange", json=wrong).status_code == 410
        pending = client.post("/api/v1/auth/qr/exchange", json=credentials)
        assert pending.status_code == 200
        assert pending.json()["state"] == "pending"

        client.cookies.set("ab_monitor_session", scanner_session)
        inspected = client.post("/api/v1/auth/qr/inspect", json=credentials)
        assert inspected.status_code == 200
        assert inspected.json()["device"] == "Windows 设备 · Chrome"
        approved = client.post("/api/v1/auth/qr/approve", json=credentials)
        assert approved.status_code == 200
        assert approved.json()["state"] == "approved"
        assert client.post("/api/v1/auth/qr/approve", json=credentials).status_code == 410

        client.cookies.clear()
        exchanged = client.post("/api/v1/auth/qr/exchange", json=credentials)
        assert exchanged.status_code == 200, exchanged.text
        assert exchanged.json()["state"] == "authenticated"
        assert exchanged.json()["user"]["username"] == "owner"
        assert "httponly" in exchanged.headers["set-cookie"].lower()
        assert "samesite=strict" in exchanged.headers["set-cookie"].lower()
        assert client.get("/api/v1/auth/state").json()["authenticated"] is True
        assert client.post("/api/v1/auth/qr/exchange", json=credentials).status_code == 410
        audit = client.get("/api/v1/audit").json()["events"]
        assert any(event["action"] == "auth.qr.approve" for event in audit)
        assert any(event["action"] == "auth.qr.exchange" for event in audit)


def test_qr_login_atomic_consume_and_expiry(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    ticket = "t" * 24
    secret_hash = "a" * 64
    repository.create_qr_login_ticket(ticket, secret_hash, "测试设备", time.time() + 120)
    approved = repository.approve_qr_login_ticket(ticket, secret_hash, "user-1")
    assert approved and approved["approved_now"] is True

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda _index: repository.consume_qr_login_ticket(ticket, secret_hash),
                range(8),
            )
        )
    assert sum(bool(result and result.get("consumed_now")) for result in results) == 1

    expired_ticket = "e" * 24
    repository.create_qr_login_ticket(expired_ticket, secret_hash, "过期设备", time.time() - 1)
    expired = repository.inspect_qr_login_ticket(expired_ticket, secret_hash)
    assert expired and expired["state"] == "expired"
    assert repository.approve_qr_login_ticket(expired_ticket, secret_hash, "user-1")["state"] == "expired"


def test_qr_login_cookie_security_follows_request_scheme(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="https://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        scanner_session = client.cookies.get("ab_monitor_session")
        client.cookies.clear()
        created = client.post("/api/v1/auth/qr/start", json={}).json()
        credentials = {"ticket": created["ticket"], "secret": created["secret"]}
        client.cookies.set("ab_monitor_session", scanner_session)
        assert client.post("/api/v1/auth/qr/approve", json=credentials).status_code == 200
        client.cookies.clear()
        response = client.post("/api/v1/auth/qr/exchange", json=credentials)
        assert response.status_code == 200
        assert "secure" in response.headers["set-cookie"].lower()


def test_subscription_duplicate_confirmation_is_forwarded_to_legacy_domain(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    app = create_app(config)
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        captured: dict[str, object] = {}
        import ab_monitor.main as main_module

        def capture(service, payload, user, *, record_follow, start_executor=None):
            captured.update(payload)
            assert user["username"] == "owner"
            assert start_executor is None
            return {"ok": True, "background": True, "job": {"id": "test"}}

        # 订阅入口已迁到任务域: 拦截 main 模块导入的 intake 函数。
        monkeypatch_fixture = pytest.MonkeyPatch()
        monkeypatch_fixture.setattr(main_module, "submit_subscribe_job", capture)
        try:
            response = client.post(
            "/api/v1/subscriptions",
            json={
                "mikan_bangumi_id": 3997,
                "quick_auto": True,
                "allow_duplicate": True,
                "display_title": "Test Show Third Season",
                    "client_action_key": "test-action",
                },
            )
        finally:
            monkeypatch_fixture.undo()

        assert response.status_code == 200, response.text
        assert captured["duplicate_confirmed"] is True
        assert captured["_allow_duplicate_subscription"] is True


def test_agent_confirm_requires_agent_use_permission(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        runtime = client.app.state.runtime
        # subscription.create alone must not be enough to execute agent actions;
        # the confirm route requires agent.use AND subscription.create.
        identity_for(runtime).create_user("sub-only", "sub-only-password", ["subscription.create"])
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.post(
            "/api/auth/login",
            json={"username": "sub-only", "password": "sub-only-password"},
        ).status_code == 200

        response = client.post(
            "/api/v1/agent/actions/confirm",
            json={"run_id": "a" * 16, "proposal_id": "b" * 16},
        )

        assert response.status_code == 403


def test_agent_confirm_agent_use_only_reaches_proposal_checks(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        runtime = client.app.state.runtime
        # VULN-036 之后业务权限按提案类型在 service 层校验; agent.use 单独
        # 持有即可进入提案校验(未知提案 -> 400), 不再被路由层一刀切 403。
        identity_for(runtime).create_user("agent-only", "agent-only-password", ["agent.use"])
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.post(
            "/api/auth/login",
            json={"username": "agent-only", "password": "agent-only-password"},
        ).status_code == 200

        response = client.post(
            "/api/v1/agent/actions/confirm",
            json={"run_id": "a" * 16, "proposal_id": "b" * 16},
        )

        assert response.status_code == 400
        assert "推荐已失效" in response.json()["message"]


def test_agent_confirm_with_both_permissions_reaches_business_logic(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        runtime = client.app.state.runtime
        identity_for(runtime).create_user(
            "agent-full",
            "agent-full-password",
            ["agent.use", "subscription.create"],
        )
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.post(
            "/api/auth/login",
            json={"username": "agent-full", "password": "agent-full-password"},
        ).status_code == 200

        # An unknown/expired proposal must fail inside the service layer (400),
        # which proves both permission dependencies let the request through.
        response = client.post(
            "/api/v1/agent/actions/confirm",
            json={"run_id": "a" * 16, "proposal_id": "b" * 16},
        )

        assert response.status_code not in {401, 403}


def test_episode_download_status_reads_live_qb_values(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    app = create_app(config)
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        torrent_hash = "a" * 40
        graph_for(app.state.runtime).catalog_snapshot.status_snapshot = lambda **_kwargs: {
            "items": [
                {
                    "id": 17,
                    "episode_statuses": [
                        {
                            "episode": 5,
                            "status": "downloading",
                            "primary_qb_hash": torrent_hash,
                            "qb_tasks": [
                                {
                                    "hash": torrent_hash,
                                    "state": "queuedDL",
                                    "progress": 0,
                                    "size": 1_000_000,
                                    "completed": 0,
                                    "dlspeed": 0,
                                }
                            ],
                        }
                    ],
                }
            ]
        }
        graph_for(app.state.runtime).clients.qb.torrents = lambda: [
            {
                "hash": torrent_hash,
                "name": "Show - 05.mkv",
                "state": "downloading",
                "progress": 0.4,
                "size": 1_000_000,
                "completed": 400_000,
                "dlspeed": 100_000,
            }
        ]

        response = client.get("/api/v1/library/17/episodes/5/download")

        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["progress"]["ratio"] == 0.4
        assert payload["progress"]["total_size"] == 1_000_000
        assert payload["progress"]["download_speed"] == 100_000
        assert payload["progress"]["eta_seconds"] == 6


def test_episode_download_status_reports_live_replacement_before_snapshot_refresh(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    app = create_app(config)
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        torrent_hash = "c" * 40
        graph_for(app.state.runtime).catalog_snapshot.status_snapshot = lambda **_kwargs: {
            "items": [
                {
                    "id": 17,
                    "save_path": "/downloads/Show",
                    "episode_statuses": [
                        {
                            "episode": 5,
                            "status": "missing",
                            "qb_tasks": [],
                            "tooltip": "旧快照",
                        }
                    ],
                }
            ]
        }
        graph_for(app.state.runtime).clients.qb.torrents = lambda: [
            {
                "hash": torrent_hash,
                "name": "[Group] Show - 05 [1080p]",
                "state": "checkingResumeData",
                "progress": 0,
                "size": 0,
                "completed": 0,
                "dlspeed": 0,
                "save_path": "/downloads/Show",
            }
        ]

        response = client.get("/api/v1/library/17/episodes/5/download")

        assert response.status_code == 200, response.text
        payload = response.json()
        # 快照仍是旧 missing, 但 qB 已有新任务: 换源后立即显示下载中与阶段。
        assert payload["status"] == "downloading"
        assert payload["stage"] == "preparing"
        assert "校验断点" in payload["stage_label"]
        assert payload["qb_state"] == "checkingResumeData"
        assert payload["qb_tasks"][0]["hash"] == torrent_hash
        assert payload["source"] == "live"


def test_page_episode_downloads_uses_one_qb_inventory_for_tv_and_sp(tmp_path: Path) -> None:
    app = create_app(config_for(tmp_path))
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        graph = graph_for(app.state.runtime)
        graph.catalog_snapshot.status_snapshot = lambda **_kwargs: {"items": [{
            "id": 17, "save_path": "/downloads/Show",
            "episode_statuses": [{"episode": 5, "status": "downloading", "playable": False}],
            "special_episode_statuses": [{"episode": 5, "status": "missing", "playable": False}],
        }]}
        calls = []

        def torrents():
            calls.append(True)
            return [
                {"hash": "a" * 40, "name": "[Group] Show - 05 [1080p]", "save_path": "/downloads/Show",
                 "state": "uploading", "progress": 1, "size": 100},
                {"hash": "b" * 40, "name": "Show SP05.mkv", "save_path": "/downloads/Show",
                 "state": "moving", "progress": 1, "size": 120},
            ]

        graph.clients.qb.torrents = torrents
        response = client.get("/api/v1/library/17/episode-downloads", params=[("selected", "sp:5")])
        assert response.status_code == 200, response.text
        rows = response.json()["episodes"]
        assert rows["tv:5"]["stage"] == "awaiting_media"
        assert rows["sp:5"]["stage"] == "moving"
        assert rows["tv:5"]["progress"]["percent"] == rows["sp:5"]["progress"]["percent"] == 100
        assert calls == [True]


@pytest.mark.parametrize("selected_priority", [1, 0])
def test_live_episode_status_uses_only_selected_video_before_catalog_indexes_files(
    tmp_path: Path, selected_priority: int,
) -> None:
    app = create_app(config_for(tmp_path))
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup", json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        graph = graph_for(app.state.runtime)
        digest = "a" * 40
        parent = {
            "hash": digest, "name": "Show EP09 [TV & Uncut]", "save_path": "/downloads/Show",
            "state": "downloading", "progress": 0.5, "size": 1800, "completed": 900, "priority": 17, "dlspeed": 500,
        }
        graph.catalog_snapshot.status_snapshot = lambda **_kwargs: {"items": [{
            "id": 17, "save_path": "/downloads/Show", "episode_statuses": [{
                "episode": 9, "status": "downloading", "playable": False, "qb_tasks": [parent],
            }],
        }]}
        graph.clients.qb.torrents = lambda: [parent]
        graph.clients.qb.torrent_files = lambda _digest: [
            {"index": 0, "name": "release/Show EP09 TV.mkv", "size": 733, "progress": 0, "priority": 0},
            {"index": 1, "name": "release/Show EP09 Uncut.mkv", "size": 671, "progress": 1, "priority": selected_priority},
            {"index": 2, "name": "release/bonus.zip", "size": 1129, "progress": 0.2, "priority": 1},
        ]

        responses = [
            client.get("/api/v1/library/17/episode-downloads"),
            client.get("/api/v1/library/17/episodes/9/download"),
        ]
        for response in responses:
            assert response.status_code == 200, response.text
        batch, single = (response.json() for response in responses)
        for result in (batch["episodes"]["tv:9"], single):
            assert result["playable"] is False
            if selected_priority == 0:
                assert result["progress"]["percent"] == 0
                assert result["status"] == "missing"
                assert result["qb_tasks"] == []
                continue
            assert result["progress"]["percent"] == 100
            assert result["progress"]["total_size"] == 671
            assert result["stage"] == "awaiting_media"
            assert [task["name"] for task in result["qb_tasks"]] == ["Show EP09 Uncut.mkv"]
            assert result["qb_tasks"][0]["priority"] == 17
            assert result["progress"]["download_speed"] == 0


@pytest.mark.parametrize("state, expected", [("moving", "moving"), ("checkingUP", "checking"), ("missingFiles", "error")])
def test_pack_file_status_uses_live_processing_state_when_file_inventory_is_unavailable(
    tmp_path: Path, state: str, expected: str,
) -> None:
    app = create_app(config_for(tmp_path))
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup", json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        graph = graph_for(app.state.runtime)
        digest = "a" * 40
        cached = {
            "hash": digest, "file_index": 0, "name": "Show EP09 Uncut.mkv", "state": "uploading",
            "progress": 1, "size": 671, "completed": 671,
        }
        graph.catalog_snapshot.status_snapshot = lambda **_kwargs: {"items": [{
            "id": 17, "save_path": "/downloads/Show", "episode_statuses": [{
                "episode": 9, "status": "complete", "playable": False, "qb_tasks": [cached],
            }],
        }]}
        graph.clients.qb.torrents = lambda: [{
            "hash": digest, "name": "Show EP01-12", "save_path": "/downloads/Show",
            "state": state, "progress": 0.5, "size": 1600, "completed": 800,
        }]

        def fail(_digest):
            raise OSError("temporary qB file list failure")

        graph.clients.qb.torrent_files = fail
        response = client.get("/api/v1/library/17/episode-downloads")
        assert response.status_code == 200, response.text
        result = response.json()["episodes"]["tv:9"]
        assert result["stage"] == expected
        assert result["source"] == "live"
        assert result["playable"] is False
        assert result["progress"]["percent"] == 100
        assert result["qb_tasks"][0]["name"] == cached["name"]


def test_episode_download_status_falls_back_to_snapshot_when_qb_is_unavailable(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    app = create_app(config)
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        torrent_hash = "d" * 40
        graph_for(app.state.runtime).catalog_snapshot.status_snapshot = lambda **_kwargs: {
            "items": [
                {
                    "id": 17,
                    "save_path": "/downloads/Show",
                    "episode_statuses": [
                        {
                            "episode": 5,
                            "status": "downloading",
                            "primary_qb_hash": torrent_hash,
                            "qb_tasks": [
                                {
                                    "hash": torrent_hash,
                                    "state": "downloading",
                                    "progress": 0.4,
                                    "size": 1_000_000,
                                    "completed": 400_000,
                                    "dlspeed": 0,
                                }
                            ],
                        }
                    ],
                }
            ]
        }

        def unavailable():
            raise OSError("fixture qb offline")

        graph_for(app.state.runtime).clients.qb.torrents = unavailable

        response = client.get("/api/v1/library/17/episodes/5/download")

        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["status"] == "downloading"
        assert payload["progress"]["ratio"] == 0.4
        assert payload["source"] == "snapshot"


def test_watch_room_http_and_websocket_contract(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        created = client.post(
            "/api/v1/watch-rooms",
            json={
                "name": "Test room",
                "title": "Demo episode",
                "bangumi_id": 1,
                "episode": 1,
                "file": 0,
            },
        )
        assert created.status_code == 200, created.text
        room = created.json()["room"]
        assert client.get("/api/v1/watch-rooms").json()["rooms"][0]["id"] == room["id"]
        with client.websocket_connect(
            f"/api/v1/watch-rooms/{room['id']}/ws",
            headers={"Origin": "http://testserver"},
        ) as socket:
            welcome = socket.receive_json()
            assert welcome["type"] == "room"
            assert welcome["role"] == "host"
            socket.send_json(
                {
                    "type": "state",
                    "position": 25,
                    "duration": 100,
                    "playing": True,
                    "buffering": False,
                    "playback_rate": 1,
                }
            )
        with client.websocket_connect(
            "/api/v1/watch-rooms/missing-room/ws",
            headers={"Origin": "http://testserver"},
        ) as socket:
            closed = socket.receive_json()
            assert closed["type"] == "room_closed"
            assert "不存在" in closed["reason"]
        assert client.delete(f"/api/v1/watch-rooms/{room['id']}").status_code == 200
        assert client.get("/api/v1/watch-rooms").json()["rooms"] == []


def test_cookie_security_follows_the_actual_request_scheme(tmp_path: Path) -> None:
    http_config = config_for(tmp_path / "http")
    with TestClient(create_app(http_config), base_url="http://testserver") as client:
        response = client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"})
        assert response.status_code == 200
        assert "secure" not in response.headers["set-cookie"].lower()

    https_config = config_for(tmp_path / "https")
    with TestClient(create_app(https_config), base_url="https://testserver") as client:
        response = client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"})
        assert response.status_code == 200
        assert "secure" in response.headers["set-cookie"].lower()
        assert client.get("/api/v1/auth/state").json()["authenticated"] is True


def test_restart_recovers_running_jobs_and_finishes_canceling_jobs(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    repository = StateRepository(config.state_db)
    repository.initialize()
    repository.set_cache(
        "background_jobs",
        "items",
        {
            "resume": {
                "id": "resume",
                "type": "subscribe",
                "status": "running",
                "percent": 42,
                "payload": {"mikan_bangumi_id": 1},
            },
            "cancel": {
                "id": "cancel",
                "type": "subscribe",
                "status": "canceling",
                "percent": 42,
                "cancel_requested": True,
            },
        },
    )
    runtime = build_runtime(config, compatibility=False, recover_jobs=True)
    try:
        jobs = job_store_for(runtime).read()
        assert jobs["resume"]["status"] == "queued"
        assert "重新进入队列" in jobs["resume"]["message"]
        assert jobs["cancel"]["status"] == "canceled"
    finally:
        runtime.close()


def test_non_worker_runtime_does_not_requeue_active_jobs(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    repository = StateRepository(config.state_db)
    repository.initialize()
    repository.set_cache(
        "background_jobs",
        "items",
        {
            "active": {
                "id": "active",
                "type": "subscribe",
                "status": "running",
                "percent": 42,
                "payload": {"mikan_bangumi_id": 1},
            }
        },
    )

    runtime = build_runtime(config, compatibility=False)
    try:
        job = job_store_for(runtime).read()["active"]
        assert job["status"] == "running"
        assert job["percent"] == 42
    finally:
        runtime.close()


def test_task_payload_collapses_recurring_agent_follow_history(tmp_path: Path) -> None:
    from ab_monitor.jobs import JobActor
    config = config_for(tmp_path)
    repository = StateRepository(config.state_db)
    repository.initialize()
    jobs = {}
    for index in range(3):
        job_id = f"follow-check-{index}"
        jobs[job_id] = {
            "id": job_id,
            "type": "agent_download",
            "status": "succeeded",
            "percent": 100,
            "title": "Agent 下载：约会大作战 第二季",
            "message": "本轮没有新资源",
            "owner_id": "owner",
            "created_at": f"2099-01-01T00:0{index}:00+00:00",
            "updated_at": f"2099-01-01T00:0{index}:00+00:00",
            "completed_at": f"2099-01-01T00:0{index}:00+00:00",
            "payload": {"proposal_id": f"proposal-{index}", "follow_id": "same-follow"},
        }
    repository.set_cache("background_jobs", "items", jobs)

    runtime = build_runtime(config, compatibility=False)
    try:
        payload = runtime.jobs.web.queries.list_for_user(JobActor("owner", is_admin=True))
        assert [job["id"] for job in payload["jobs"]] == ["follow-check-2"]
    finally:
        runtime.close()


def test_admin_deletes_failed_system_task_over_http_without_auth_attribute(tmp_path: Path) -> None:
    """生产实锤(2026-10-01): FastAPI 栈的 ModernMonitor 不注入 auth 属性, 旧的
    job_action_payload 直接读 self.auth 会让管理员删系统任务 500。任务域迁移后
    兼容门面以 getattr 兜底构造 actor; 契约: 与生产同形(auth 属性缺失)的
    monitor 上, 管理员经 HTTP 删除失败系统任务必须成功。"""
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text
        runtime = client.app.state.runtime
        assert not hasattr(runtime, "_monitor")
        assert not hasattr(runtime, "auth")
        now = datetime.now(UTC).isoformat()
        job_store_for(runtime).replace_all({
            "media-sys": {
                "id": "media-sys",
                "type": "media_scan",
                "status": "failed",
                "percent": 100,
                "title": "增量扫描媒体目录",
                "message": "该任务排队超过时限仍未开始，已自动结束；请重新提交。",
                "owner_id": "system",
                "system_task": True,
                "created_at": now,
                "updated_at": now,
                "completed_at": now,
            },
        })
        response = client.post(
            "/api/v1/jobs/action",
            headers={"Origin": "http://testserver"},
            json={"job_id": "media-sys", "action": "delete"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["deleted"] is True
        assert "media-sys" not in job_store_for(runtime).read()


def test_runtime_exposes_job_domain_service(tmp_path: Path) -> None:
    """现代运行时必须直接暴露任务域服务; Monitor 上的同名能力是兼容门面。"""
    from ab_monitor.jobs import BackgroundJobService, JobActor

    config = config_for(tmp_path)
    runtime = build_runtime(config, compatibility=False)
    try:
        from ab_monitor.jobs import JobActor, JobSubmission
        from ab_monitor.jobs.ports import JobCapabilities
        assert isinstance(runtime.jobs, JobCapabilities)
        assert isinstance(jobs_for(runtime), BackgroundJobService)
        # The compatibility facade alone owns storage; modern ports see its fresh records.
        assert jobs_for(runtime)._store is job_store_for(runtime)
        assert not any(hasattr(runtime, name) for name in ("_monitor", "job_lock", "_background_job_store"))
        row = jobs_for(runtime).submit(JobSubmission("subscribe", "test", JobActor("test"))).job
        assert runtime.jobs.legacy.queries.get(row["id"]) == row
        claim = runtime.jobs.legacy.execution.claim(row["id"])
        assert claim.ok and jobs_for(runtime).get(row["id"])["exec_token"] == claim.token
    finally:
        runtime.close()


def test_live_worker_recovers_only_stale_orphaned_jobs(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    repository = StateRepository(config.state_db)
    repository.initialize()
    repository.set_cache(
        "background_jobs",
        "items",
        {
            "stale": {
                "id": "stale",
                "type": "subscribe",
                "status": "running",
                "percent": 42,
                "updated_at": "2020-01-01T00:00:00+00:00",
            },
            "recent": {
                "id": "recent",
                "type": "subscribe",
                "status": "running",
                "percent": 42,
                "updated_at": datetime.now(UTC).isoformat(),
            },
            "canceling": {
                "id": "canceling",
                "type": "subscribe",
                "status": "canceling",
                "cancel_requested": True,
                "updated_at": "2020-01-01T00:00:00+00:00",
            },
        },
    )
    runtime = build_runtime(config, compatibility=False)
    try:
        result = runtime.jobs.maintenance.recover_stale(stale_after_seconds=60)
        jobs = job_store_for(runtime).read()
        assert result == {"recovered": 1, "canceled": 1, "failed": 0}
        assert jobs["stale"]["status"] == "queued"
        assert jobs["stale"]["recovery_count"] == 1
        assert jobs["recent"]["status"] == "running"
        assert jobs["canceling"]["status"] == "canceled"
    finally:
        runtime.close()


def test_live_worker_stops_infinitely_recovering_one_job(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    repository = StateRepository(config.state_db)
    repository.initialize()
    repository.set_cache(
        "background_jobs",
        "items",
        {
            "stale": {
                "id": "stale",
                "type": "subscribe",
                "status": "running",
                "percent": 42,
                "recovery_count": 2,
                "updated_at": "2020-01-01T00:00:00+00:00",
            }
        },
    )
    runtime = build_runtime(config, compatibility=False)
    try:
        result = runtime.jobs.maintenance.recover_stale(stale_after_seconds=60, max_recoveries=2)
        job = job_store_for(runtime).read()["stale"]
        assert result == {"recovered": 0, "canceled": 0, "failed": 1}
        assert job["status"] == "failed"
        assert job["percent"] == 100
    finally:
        runtime.close()


def test_resumable_upload_rejects_parallel_same_offset(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        created = client.post(
            "/api/v1/uploads",
            json={"filename": "episode.mkv", "total_size": 3, "metadata": {"episode": 1}},
        ).json()["upload"]

        def send(value: bytes) -> tuple[int, dict[str, object]]:
            response = client.put(
                f"/api/v1/uploads/{created['id']}/chunks",
                headers={"Upload-Offset": "0", "Content-Length": "3"},
                content=value,
            )
            return response.status_code, response.json()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(send, (b"abc", b"xyz")))
        assert sorted(status for status, _payload in results) == [200, 409]

        completed = client.post(
            f"/api/v1/uploads/{created['id']}/complete",
            json={"metadata": {"confirmed": True}},
        )
        assert completed.status_code == 200
        owner_id = client.get("/api/v1/auth/state").json()["user"]["id"]
        stored = client.app.state.runtime.repository.get_upload(created["id"], owner_id)
        assert stored is not None
        part = Path(stored["temp_path"]).stat()
        assert stored["metadata"] == {"episode": 1, "confirmed": True, "_part_identity": [part.st_dev, part.st_ino]}
        assert Path(stored["temp_path"]).read_bytes() in {b"abc", b"xyz"}


def test_subscription_action_key_is_idempotent_under_parallel_requests(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        body = {
            "mikan_bangumi_id": 3949,
            "filters": ["720p"],
            "quick_auto": True,
            "requirements": "1080p，中文字幕",
            "dry_run": True,
            "client_action_key": "same-browser-action",
        }

        def submit(_: int) -> tuple[int, dict[str, object]]:
            response = client.post("/api/v1/subscriptions", json=body)
            return response.status_code, response.json()

        with ThreadPoolExecutor(max_workers=8) as executor:
            responses = list(executor.map(submit, range(12)))
        assert all(status == 200 for status, _payload in responses)
        jobs = client.get("/api/v1/jobs").json()["jobs"]
        assert len(jobs) == 1
        assert jobs[0]["status"] == "queued"
        stored_jobs = job_store_for(client.app.state.runtime).read()
        stored = next(iter(stored_jobs.values()))
        assert stored["payload"]["auto_select"] is True
        assert stored["payload"]["subgroup_id"] is None


def test_settings_are_refreshed_across_runtime_instances(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    first = build_runtime(config, compatibility=False)
    second = build_runtime(config, compatibility=False)
    try:
        graph_for(first).app_settings.update_from_payload(
            {
                "ai": {
                    "enabled": True,
                    "base_url": "https://api.example.test/v1",
                    "model": "new-model",
                    "api_key": "secret",
                }
            }
        )
        loaded = graph_for(second).app_settings.private_payload()
        assert loaded["ai"]["enabled"] is True
        assert loaded["ai"]["model"] == "new-model"
        assert loaded["ai"]["api_key"] == "secret"
    finally:
        first.close()
        second.close()


def test_watch_progress_and_episode_metadata_are_user_scoped(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        runtime = client.app.state.runtime
        runtime.repository.save_status(
            {
                "items": [
                    {
                        "id": 7,
                        "title": "Example",
                        "bangumi_tv": {"subject": {"id": 99, "images": {"large": "https://example.test/poster.jpg"}}},
                        "episode_statuses": [
                            {"episode": 1, "status": "complete", "video_files": [{"index": 0, "name": "S01E01.mkv"}]},
                            {"episode": 2, "status": "upcoming", "video_files": []},
                        ],
                    }
                ]
            },
            time.time(),
        )
        graph_for(runtime).cache.set("episodes", "99", [{"sort": 1, "name": "Original", "name_cn": "第一话", "airdate": "2026-07-01"}])
        saved = client.put("/api/v1/watch-progress", json={"bangumi_id": 7, "episode": 1, "file": 0, "position": 420, "duration": 1440})
        assert saved.status_code == 200
        progress = client.get("/api/v1/watch-progress").json()["items"]
        assert progress["7:1:0"]["position"] == 420
        episodes = client.get("/api/v1/library/7/episodes").json()
        assert episodes["cover"] == "https://example.test/poster.jpg"
        assert episodes["items"][0]["name"] == "第一话"
        assert episodes["items"][0]["thumbnail"] == "/api/v1/library/7/episodes/1/thumbnail?file=0&kind=tv&v=2"


def test_delete_user_api_clears_personal_state_and_preserves_admin(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        setup = client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"})
        assert setup.status_code == 200
        runtime = client.app.state.runtime
        owner = identity_for(runtime).user_by_name("owner")
        viewer = identity_for(runtime).create_user("viewer", "viewer-password", ["monitor.view"])
        viewer_id = str(viewer["id"])
        runtime.repository.patch_preferences(viewer_id, {"mine_only": True})
        graph_for(runtime).cache.set("user_follows", viewer_id, {"items": {"mikan:1": {"title": "Example"}}})

        self_delete = client.delete(f"/api/v1/users/{owner['id']}")
        assert self_delete.status_code == 409
        assert self_delete.json()["detail"] == "不能删除当前登录账户"

        deleted = client.delete(f"/api/v1/users/{viewer_id}")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted_user_id"] == viewer_id
        assert identity_for(runtime).user_by_id(viewer_id) is None
        assert runtime.repository.get_preferences(viewer_id) == {}
        assert graph_for(runtime).cache.get_any("user_follows", viewer_id) is None
        audit = runtime.repository.audit_events(20)
        assert any(event["action"] == "user.delete" and event["resource"] == viewer_id for event in audit)

        assert client.post("/api/auth/logout", json={}).status_code == 200
        login = client.post("/api/auth/login", json={"username": "viewer", "password": "viewer-password"})
        assert login.status_code == 400


@pytest.mark.parametrize("filename", ["Local Show S01E01.mkv", "Local Show S01E01.mkv "])
def test_scanned_local_media_is_visible_and_playable_through_modern_catalog(tmp_path: Path, filename: str) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        runtime = client.app.state.runtime
        media_root = tmp_path / "media"
        item_dir = media_root / "Local Show"
        item_dir.mkdir(parents=True)
        video = item_dir / filename
        video.write_bytes(b"local-video")
        if filename.endswith(" "):
            (item_dir / filename.rstrip(" ")).write_bytes(b"other-video")
        root = runtime.media_library.repository.list_roots()[0]
        runtime.media_library.repository.patch_root(
            int(root["id"]),
            {"host_path": str(media_root), "downloader_path": "/downloads", "enabled": True},
        )
        runtime.media_library.apply_primary_to_runtime(sync_external=False)
        item = runtime.media_library.repository.upsert_item(
            int(root["id"]),
            "Local Show",
            {"folder_name": "Local Show", "title": "Local Show", "season": 1},
        )
        runtime.media_library.repository.upsert_file(
            int(item["id"]),
            video.name,
            {
                "filename": video.name,
                "size": video.stat().st_size,
                "mtime_ns": video.stat().st_mtime_ns,
                "fingerprint": "local-one",
                "episode": 1,
                "season": 1,
                "episode_kind": "tv",
                # a real scan stores the ffprobe result; probe-verified files
                # are the ones counted as playable
                "media_info": {"codec_name": "h264", "duration": 60.0},
            },
        )
        runtime.repository.save_status({"items": []}, time.time())
        runtime.catalog_snapshot.latest_status = {"items": []}

        catalog = client.get("/api/v1/catalog").json()
        local = next(row for row in catalog["items"] if row.get("library_key") == item["library_key"])
        assert local["title"] == "Local Show"
        assert local["scrape_state"] == "pending"
        episodes = client.get(f"/api/v1/library/{local['id']}/episodes")
        assert episodes.status_code == 200, episodes.text
        assert episodes.json()["items"][0]["playable"] is True
        meta = client.get(f"/api/video/meta?bangumi_id={local['id']}&episode=1&file=0").json()
        assert meta["file"]["name"] == video.name
        assert "path" not in meta["file"]
        route = f"/api/video?bangumi_id={local['id']}&episode=1&file=0"
        response = client.get(route, headers={"Range": "bytes=0-4"})
        assert response.status_code == 206
        assert response.content == b"local"

        identity_for(runtime).create_user("viewer", "viewer-password", ["monitor.view"])
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.post("/api/auth/login", json={"username": "viewer", "password": "viewer-password"}).status_code == 200
        assert client.get("/api/v1/media-roots").status_code == 403
        viewer_catalog = client.get("/api/v1/catalog").json()
        viewer_local = next(row for row in viewer_catalog["items"] if row.get("library_key") == item["library_key"])
        assert "local" not in viewer_local
        assert str(media_root) not in json.dumps(viewer_local)


def test_original_range_refuses_replaced_file_in_scanned_smb_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ab_monitor.catalog.root_scan import scan_file_fingerprint
    from ab_monitor.services.media_library import MEDIA_ID_OFFSET

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        runtime = client.app.state.runtime
        repository = runtime.media_library.repository
        directory = tmp_path / "smb" / "Share Show"
        directory.mkdir(parents=True)
        mount = {"path": str(directory.parent.resolve()), "filesystem": "cifs", "source": "//nas.test/Media"}
        monkeypatch.setattr("ab_monitor.services.media_library._safe_mount_paths", lambda **kwargs: [mount])
        root = repository.create_root({
            "name": "SMB", "host_path": str(directory.parent), "mount_type": "smb",
            "smb_server": "nas.test", "smb_share": "Media",
        })
        video = directory / "Share Show S01E01.mp4"
        video.write_bytes(b"correct-original")
        observed = video.stat()
        item = repository.upsert_item(root["id"], directory.name, {"folder_name": directory.name, "title": directory.name})
        repository.upsert_file(item["id"], video.name, {
            "filename": video.name, "size": observed.st_size, "mtime_ns": observed.st_mtime_ns,
            "fingerprint": scan_file_fingerprint(video.name, observed), "episode": 1, "season": 1, "episode_kind": "tv",
            "media_info": {"codec_name": "h264", "duration": 60.0},
        })
        runtime.repository.save_status({"items": []}, time.time())
        runtime.catalog_snapshot.latest_status = {"items": []}
        route = f"/api/video?bangumi_id={MEDIA_ID_OFFSET + item['id']}&episode=1&file=0"
        headers = {"Range": "bytes=0-6"}
        correct = client.get(route, headers=headers)
        assert correct.status_code == 206, correct.text
        assert correct.content == b"correct"

        other = directory / "other.mp4"
        other.write_bytes(b"foreign-original")
        other.replace(video)

        stale = client.get(route, headers=headers)
        assert stale.status_code == 404, stale.text

        observed = video.stat()
        repository.upsert_file(item["id"], video.name, {
            "filename": video.name, "size": observed.st_size, "mtime_ns": observed.st_mtime_ns,
            "fingerprint": scan_file_fingerprint(video.name, observed), "episode": 1, "season": 1, "episode_kind": "tv",
            "media_info": {"codec_name": "h264", "duration": 60.0},
        })
        refreshed = client.get(route, headers=headers)
        assert refreshed.status_code == 206, refreshed.text
        assert refreshed.content == b"foreign"


def test_episode_thumbnail_timeout_returns_503(tmp_path: Path, monkeypatch) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        # 三个互不相同的视频文件: 存储守卫对同文件在途探测去重(防 NAS 挂死
        # 堆积, 见 MediaStorageGuard), 同文件并发会被合并而到不了渲染段——
        # 本测试验证的是全局渲染信号量(≤2, 第三个 503 排队), 用不同文件忠实
        # 触发该契约; 同文件去重行为由 test_media_storage_guard.py 单测覆盖。
        videos = []
        for index in range(3):
            video = tmp_path / f"episode-{index}.mkv"
            video.write_bytes(b"not-a-real-video")
            videos.append(video)
        call_lock = threading.Lock()
        call_index = {"n": 0}

        def video_payload_for(*_args):
            with call_lock:
                index = call_index["n"]
                call_index["n"] += 1
            chosen = videos[min(index, len(videos) - 1)]
            return {"file": {"path": chosen, "name": chosen.name}}

        rt = client.app.state.runtime
        rt.web_playback = dataclasses.replace(rt.web_playback, video=video_payload_for)
        # VULN-018 rejects untrusted paths; the test fakes one, so mark it trusted.
        graph_for(client.app.state.runtime).media_path_validator = lambda _target: True

        def timeout(*_args, **_kwargs):
            raise subprocess.TimeoutExpired("ffmpeg", 45)

        monkeypatch.setattr("ab_monitor.media_storage.subprocess.run", timeout)
        response = client.get("/api/v1/library/1/episodes/1/thumbnail?file=0")
        assert response.status_code == 503
        assert response.json()["detail"] == "暂时无法生成剧集封面"


def test_episode_thumbnail_waits_for_healthy_metadata_probe(tmp_path: Path, monkeypatch) -> None:
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        media = tmp_path / "healthy.mkv"
        media.write_bytes(b"readable-media")
        rt = client.app.state.runtime
        rt.web_playback = dataclasses.replace(
            rt.web_playback, video=lambda *_: {"file": {"path": media, "name": media.name}}
        )
        graph_for(rt).media_path_validator = lambda _: True
        guard = rt.web_playback.storage
        entered, release = threading.Event(), threading.Event()
        errors = []
        def run(command, **kwargs):
            if command[0] == "controlled-metadata":
                entered.set()
                assert release.wait(3)
            else:
                Path(command[-1]).write_bytes(b"jpeg")
            return subprocess.CompletedProcess(command, 0, b"ok", b"")
        monkeypatch.setattr(subprocess, "run", run)
        def metadata():
            try:
                guard.run_probe(["controlled-metadata"], media, timeout=2)
            except BaseException as error:
                errors.append(error)
        worker = threading.Thread(target=metadata)
        worker.start()
        assert entered.wait(1)
        timer = threading.Timer(0.1, release.set)
        timer.start()
        try:
            response = client.get("/api/v1/library/1/episodes/1/thumbnail")
            assert response.status_code == 200
            assert response.content == b"jpeg"
        finally:
            release.set()
            worker.join(3)
            timer.join()
        assert not errors


def test_episode_thumbnail_ffmpeg_filter_uses_requested_width(tmp_path: Path, monkeypatch) -> None:
    """Regression: the frame-probe filter must interpolate the width.

    The primary command once passed the literal ``scale={width}`` (missing
    f-string), so ffmpeg always rejected it and every cache miss silently
    fell back to the slower -ss 2 path.
    """
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        # 三个互不相同的视频文件: 存储守卫对同文件在途探测去重(防 NAS 挂死
        # 堆积, 见 MediaStorageGuard), 同文件并发会被合并而到不了渲染段——
        # 本测试验证的是全局渲染信号量(≤2, 第三个 503 排队), 用不同文件忠实
        # 触发该契约; 同文件去重行为由 test_media_storage_guard.py 单测覆盖。
        videos = []
        for index in range(3):
            video = tmp_path / f"episode-{index}.mkv"
            video.write_bytes(b"not-a-real-video")
            videos.append(video)
        call_lock = threading.Lock()
        call_index = {"n": 0}

        def video_payload_for(*_args):
            with call_lock:
                index = call_index["n"]
                call_index["n"] += 1
            chosen = videos[min(index, len(videos) - 1)]
            return {"file": {"path": chosen, "name": chosen.name}}

        rt = client.app.state.runtime
        rt.web_playback = dataclasses.replace(rt.web_playback, video=video_payload_for)
        # VULN-018 rejects untrusted paths; the test fakes one, so mark it trusted.
        graph_for(client.app.state.runtime).media_path_validator = lambda _target: True

        captured: list[list[str]] = []

        def failing_run(command, *_args, **_kwargs):
            captured.append(list(command))
            raise subprocess.TimeoutExpired("ffmpeg", 45)

        monkeypatch.setattr("ab_monitor.media_storage.subprocess.run", failing_run)
        response = client.get("/api/v1/library/1/episodes/1/thumbnail?file=0&width=288")
        assert response.status_code == 503
        assert len(captured) >= 2  # primary probe + timed fallback both attempted
        for command in captured:
            vf = command[command.index("-vf") + 1]
            assert "scale=288:-2" in vf
            assert "{width}" not in vf
        assert "select=eq(n" in captured[0][captured[0].index("-vf") + 1]


def test_acquire_lease_atomic_under_contention(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    def attempt(index: int) -> bool:
        return repository.acquire_lease("contended-key", f"owner-{index}", 60)

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(attempt, range(16)))
    assert sum(results) == 1


def test_acquire_lease_owner_renewal(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    assert repository.acquire_lease("media-scan:job", "worker-a", 60) is True
    # Same owner may always renew while the lease is held (heartbeat semantics).
    assert repository.acquire_lease("media-scan:job", "worker-a", 60) is True
    # A different owner cannot steal an unexpired lease.
    assert repository.acquire_lease("media-scan:job", "worker-b", 60) is False
    # Shrinking the TTL to zero expires the lease; another owner takes over.
    assert repository.acquire_lease("media-scan:job", "worker-a", 0) is True
    assert repository.acquire_lease("media-scan:job", "worker-b", 60) is True
    assert repository.acquire_lease("media-scan:job", "worker-a", 60) is False


def test_watch_progress_concurrent_writes_merge(tmp_path: Path) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200

        def save_many(seed: int) -> list[int]:
            statuses = []
            for episode in range(25):
                response = client.put(
                    "/api/v1/watch-progress",
                    json={
                        "bangumi_id": seed * 100 + episode,
                        "episode": 1,
                        "file": 0,
                        "position": seed,
                        "duration": 100,
                    },
                )
                statuses.append(response.status_code)
            return statuses

        with ThreadPoolExecutor(max_workers=2) as executor:
            all_statuses = list(executor.map(save_many, (1, 2)))
        assert all(status == 200 for statuses in all_statuses for status in statuses)

        items = client.get("/api/v1/watch-progress").json()["items"]
        assert len(items) == 50
        assert items["100:1:0"]["position"] == 1
        assert items["224:1:0"]["position"] == 2


def test_config_tolerates_invalid_worker_poll(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AB_MONITOR_ROOT", str(tmp_path))
    monkeypatch.setenv("AB_MONITOR_WORKER_POLL", "not-a-number")
    assert AppConfig.from_env().worker_poll_seconds == 1.0
    monkeypatch.setenv("AB_MONITOR_WORKER_POLL", "99")
    assert AppConfig.from_env().worker_poll_seconds == 10.0
    monkeypatch.setenv("AB_MONITOR_WORKER_POLL", "0.01")
    assert AppConfig.from_env().worker_poll_seconds == 0.25


def test_episode_thumbnail_concurrency_limit(tmp_path: Path, monkeypatch) -> None:
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        # 三个互不相同的视频文件: 存储守卫对同文件在途探测去重(防 NAS 挂死
        # 堆积, 见 MediaStorageGuard), 同文件并发会被合并而到不了渲染段——
        # 本测试验证的是全局渲染信号量(≤2, 第三个 503 排队), 用不同文件忠实
        # 触发该契约; 同文件去重行为由 test_media_storage_guard.py 单测覆盖。
        videos = []
        for index in range(3):
            video = tmp_path / f"episode-{index}.mkv"
            video.write_bytes(b"not-a-real-video")
            videos.append(video)
        call_lock = threading.Lock()
        call_index = {"n": 0}

        def video_payload_for(*_args):
            with call_lock:
                index = call_index["n"]
                call_index["n"] += 1
            chosen = videos[min(index, len(videos) - 1)]
            return {"file": {"path": chosen, "name": chosen.name}}

        rt = client.app.state.runtime
        rt.web_playback = dataclasses.replace(rt.web_playback, video=video_payload_for)
        # VULN-018 rejects untrusted paths; the test fakes one, so mark it trusted.
        graph_for(client.app.state.runtime).media_path_validator = lambda _target: True

        started = 0
        started_lock = threading.Lock()
        both_started = threading.Event()
        release = threading.Event()

        def blocking_run(*_args, **_kwargs):
            nonlocal started
            with started_lock:
                started += 1
                if started >= 2:
                    both_started.set()
            release.wait(timeout=30)
            raise subprocess.TimeoutExpired("ffmpeg", 45)

        monkeypatch.setattr("ab_monitor.media_storage.subprocess.run", blocking_run)

        def fetch(index: int) -> tuple[int, str]:
            response = client.get(f"/api/v1/library/1/episodes/{index + 1}/thumbnail?file=0")
            return response.status_code, str(response.json().get("detail") or "")

        with ThreadPoolExecutor(max_workers=3) as executor:
            rendering = [executor.submit(fetch, index) for index in range(2)]
            # 10s 窗口在慢环境/守卫有界探测线程下会饿死调度——放宽到 30s,
            # 断言语义不变(仍要求两个并发探测都真正启动)。
            assert both_started.wait(30)
            queued_status, queued_detail = executor.submit(fetch, 2).result(timeout=30)
            release.set()
            results = [future.result(timeout=30) for future in rendering]

        assert queued_status == 503
        assert "排队" in queued_detail
        assert all(status == 503 for status, _detail in results)


def test_spa_file_only_assets_immutable(tmp_path: Path) -> None:
    dist = tmp_path / "frontend-dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "index-Bv65sc3J.js").write_text("export {}", encoding="utf-8")
    (dist / "service-worker.js.map").write_text("{}", encoding="utf-8")
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    config = dataclasses.replace(config_for(tmp_path), frontend_dist=dist)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        hashed = client.get("/assets/index-Bv65sc3J.js")
        assert hashed.status_code == 200
        assert hashed.headers["cache-control"] == "public, max-age=31536000, immutable"
        # Derived files outside assets/ must not be cached forever, even when
        # their stem contains a dot (e.g. service-worker.js.map).
        derived = client.get("/service-worker.js.map")
        assert derived.status_code == 200
        assert "cache-control" not in derived.headers


def _snapshot_harness() -> object:
    from ab_monitor.catalog.snapshot import CatalogSnapshotService
    from catalog_snapshot_parity_scenarios import SnapshotStore

    harness = CatalogSnapshotService(SnapshotStore(), lambda: 60, lambda: {}, lambda force: {},
                                     lambda limit: {}, lambda: [], lambda payload: None, '0.1.1')
    harness.latest_status = {"items": ["old"]}
    harness.latest_status_ts = 100.0
    return harness


def test_try_adopt_persisted_status_adopts_newer_worker_snapshot() -> None:
    harness = _snapshot_harness()

    def fake_load():
        return {"items": ["fresh"]}, 200.0

    harness.store.load = fake_load

    assert harness.try_adopt_persisted_status() is True
    assert harness.latest_status == {"items": ["fresh"]}
    assert harness.latest_status_ts == 200.0


def test_try_adopt_persisted_status_ignores_stale_missing_and_broken_snapshots() -> None:

    # 持久化副本不比内存新: 不采纳。
    harness = _snapshot_harness()

    def same_age_load():
        return {"items": ["same"]}, 100.0

    harness.store.load = same_age_load
    assert harness.try_adopt_persisted_status() is False
    assert harness.latest_status == {"items": ["old"]}

    # 存储层没有副本(时间戳被清零): 还原现场并回落本地 build。
    harness = _snapshot_harness()

    def missing_load():
        return None, 0.0

    harness.store.load = missing_load
    assert harness.try_adopt_persisted_status() is False
    assert harness.latest_status_ts == 100.0

    # 读取抛错: 安全回落。
    harness = _snapshot_harness()

    def broken_load():
        raise RuntimeError("db unavailable")

    harness.store.load = broken_load
    assert harness.try_adopt_persisted_status() is False
    assert harness.latest_status == {"items": ["old"]}


def test_status_snapshot_prefers_persisted_snapshot_over_local_rebuild() -> None:
    harness = _snapshot_harness()
    harness.interval = lambda: 120
    harness.latest_status_ts = time.time() - 10_000
    fresh_ts = time.time() - 5

    def fake_load():
        return {"items": [{"id": "fresh"}]}, fresh_ts

    harness.store.load = fake_load

    def no_rebuild(force_refresh: bool = False) -> bool:
        raise AssertionError("fresh persisted snapshot must not trigger a local rebuild")

    harness.start_background_refresh = no_rebuild
    harness.waiting_queue = lambda: []

    payload = harness.status_snapshot()

    assert payload["items"][0]["id"] == "fresh"
    assert payload["cache_age_seconds"] is not None


def test_catalog_endpoint_reuses_gzip_bytes_within_a_snapshot_revision(tmp_path: Path) -> None:
    from ab_monitor import main as monitor_main

    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        monitor_main._catalog_response_cache.clear()
        monitor = graph_for(client.app.state.runtime)
        calls = {"count": 0}

        def fake_snapshot(**_kwargs):
            calls["count"] += 1
            return {"items": [{"id": 1, "title": "Demo Show"}], "cache_age_seconds": 0}

        monitor.catalog_snapshot.status_snapshot = fake_snapshot
        monitor.catalog_snapshot.latest_status_ts = time.time()

        first = client.get("/api/v1/catalog")
        assert first.status_code == 200
        assert first.headers["content-encoding"] == "gzip"
        assert first.json()["items"][0]["title"] == "Demo Show"

        second = client.get("/api/v1/catalog")
        assert second.status_code == 200
        assert second.json() == first.json()
        assert calls["count"] == 1

        # 手动刷新绕过缓存.
        forced = client.get("/api/v1/catalog?refresh=1&force=1")
        assert forced.status_code == 200
        assert calls["count"] == 2

        # 不接受 gzip 的客户端走直通序列化, 不读也不写字节缓存。
        identity = client.get("/api/v1/catalog", headers={"accept-encoding": "identity"})
        assert identity.status_code == 200
        assert "content-encoding" not in identity.headers
        assert identity.json() == first.json()
        assert calls["count"] == 3

        # worker 写入新快照(时间戳前进)后: 先回上一版 gzip(秒开, 带 stale 头),
        # 后台线程重建; 重建完成后下一次请求即新版本且无 stale 标记。
        monitor.catalog_snapshot.latest_status_ts = time.time() + 1
        refreshed = client.get("/api/v1/catalog")
        assert refreshed.status_code == 200
        assert refreshed.headers["content-encoding"] == "gzip"
        assert refreshed.headers.get("x-catalog-stale") == "1"
        assert refreshed.json() == first.json()
        # 后台重建可能与本断言并发完成: 3=尚在后台, 4=已完成。
        assert calls["count"] in (3, 4)
        deadline = time.time() + 5
        while time.time() < deadline and calls["count"] < 4:
            time.sleep(0.05)
        assert calls["count"] == 4
        fresh = client.get("/api/v1/catalog")
        assert fresh.status_code == 200
        assert fresh.headers.get("x-catalog-stale") is None
        assert calls["count"] == 4


def test_catalog_response_cache_invalidates_when_user_follow_changes(tmp_path: Path) -> None:
    from ab_monitor import main as monitor_main

    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        monitor_main._catalog_response_cache.clear()
        runtime = client.app.state.runtime
        monitor = graph_for(runtime)
        calls = {"count": 0}

        def fake_snapshot(**_kwargs):
            calls["count"] += 1
            return {"items": [{"id": 1, "title": "Demo Show"}], "cache_age_seconds": 0}

        monitor.catalog_snapshot.status_snapshot = fake_snapshot
        monitor.catalog_snapshot.latest_status_ts = time.time()

        first = client.get("/api/v1/catalog")
        assert first.status_code == 200
        second = client.get("/api/v1/catalog")
        assert second.status_code == 200
        # 同一 revision 且追番状态未变: 命中按用户字节缓存。
        assert calls["count"] == 1

        # 追番动作只推进 user_follows.updated_at(不推进快照 revision),
        # catalog 缓存键必须因此失效并重新标注, 否则追番状态在 worker 停机期间永远滞后。
        owner_id = str(identity_for(runtime).list_users()[0]["id"])
        monitor.cache.update(
            "user_follows",
            owner_id,
            lambda _store: {"version": 1, "items": {"media:1": {"key": "media:1", "created_at": "now", "updated_at": "now"}}, "updated_at": "2026-09-19T00:00:00+00:00"},
        )
        third = client.get("/api/v1/catalog")
        assert third.status_code == 200
        assert calls["count"] == 2
        assert third.json()["user_follow"]["count"] == 1


def test_catalog_endpoint_caches_admin_and_viewer_payloads_separately(tmp_path: Path) -> None:
    from ab_monitor import main as monitor_main

    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        monitor_main._catalog_response_cache.clear()
        runtime = client.app.state.runtime
        calls = {"count": 0}

        def fake_snapshot(**_kwargs):
            calls["count"] += 1
            return {
                "items": [{
                    "id": 7,
                    "title": "Private Show",
                    "host_save_path": "/private/media/path",
                    "rss_link": "https://private.invalid/feed",
                }],
                "cache_age_seconds": 0,
            }

        graph_for(runtime).catalog_snapshot.status_snapshot = fake_snapshot
        runtime.catalog_snapshot.latest_status_ts = time.time()

        admin = client.get("/api/v1/catalog")
        assert admin.status_code == 200
        assert "/private/media/path" in admin.text
        assert calls["count"] == 1

        # 管理员二次读取命中缓存(不触发快照), 内容不变。
        admin_again = client.get("/api/v1/catalog")
        assert admin_again.content == admin.content
        assert calls["count"] == 1

        identity_for(runtime).create_user("viewer", "viewer-password", ["monitor.view"])
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.post("/api/auth/login", json={"username": "viewer", "password": "viewer-password"}).status_code == 200

        viewer = client.get("/api/v1/catalog")
        assert viewer.status_code == 200
        assert calls["count"] == 2
        assert "/private/media/path" not in viewer.text
        assert "private.invalid" not in viewer.text


def test_bgm_comment_proxy_refuses_cross_origin_targets(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """VULN-027: 抓取自 bgm 页面的表单 action/删除链接必须同源相对路径。

    非相对路径意味着页面异常或被篡改; 代理绝不携带用户 bgm cookie
    请求任意外部主机。
    """
    config = config_for(tmp_path)
    app = create_app(config)
    recorded: list[tuple[str, str]] = []

    class FakeResponse:
        def __init__(self, text: str = "", url: str = "") -> None:
            self.text = text
            self.status_code = 200
            self.url = url

    class FakeAsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> FakeAsyncClient:
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

        async def aclose(self) -> None:
            return None

        async def get(self, url: str, **kwargs: object) -> FakeResponse:
            recorded.append(("GET", str(url)))
            if url == "https://bgm.tv/ep/1":
                return FakeResponse(
                    '<form action="https://evil.example/post" method="post">'
                    '<input type="hidden" name="formhash" value="abcd1234">'
                    '<textarea name="post_main"></textarea></form>'
                    '<a id="erase_9" href="https://evil.example/erase?t=x">del</a>'
                )
            if url.startswith("https://bgm.tv/ep/2"):
                return FakeResponse(
                    '<form action="/ep/2/post" method="post">'
                    '<input type="hidden" name="formhash" value="abcd1234">'
                    '<textarea name="post_main"></textarea></form>'
                    '<a id="erase_9" href="/erase/9?gid=2">del</a>'
                )
            return FakeResponse()

        async def post(self, url: str, **kwargs: object) -> FakeResponse:
            recorded.append(("POST", str(url)))
            return FakeResponse()

    monkeypatch.setattr("ab_monitor.integrations.capabilities.AsyncPurposeClient", FakeAsyncClient)

    with TestClient(app, base_url="http://testserver") as client:
        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text
        user_id = setup.json().get("user", {}).get("id") or "user-1"
        app.state.runtime.repository.patch_preferences(
            user_id,
            {"bgm_session": {"cookie": "chii_auth=secret", "ua": "TestUA/1.0"}},
        )

        # 表单 action 为绝对地址 -> 400, 且不出站到 evil.example。
        rejected = client.post(
            "/api/v1/bgm/ep/1/comments",
            json={"content": " hello "},
        )
        assert rejected.status_code == 400
        assert "回应表单异常" in rejected.json()["detail"]
        assert not any(url.startswith("https://evil.example") for _method, url in recorded)

        # 相对 action 正常提交到 bgm.tv 同源。
        accepted = client.post(
            "/api/v1/bgm/ep/2/comments",
            json={"content": " hello "},
        )
        assert accepted.status_code == 200
        assert accepted.json()["ok"] is True
        assert ("POST", "https://bgm.tv/ep/2/post") in recorded

        # 删除链接为绝对地址 -> 400, 不出站。
        bad_delete = client.post("/api/v1/bgm/ep/1/comments/9/delete")
        assert bad_delete.status_code == 400
        assert "删除入口异常" in bad_delete.json()["detail"]
        assert not any("evil.example" in url for _method, url in recorded)

        # 相对删除链接按站点同源语义执行。
        good_delete = client.post("/api/v1/bgm/ep/2/comments/9/delete")
        assert good_delete.status_code == 200
        assert ("GET", "https://bgm.tv/erase/9?gid=2&ajax=1") in recorded


# ---- 2026-09-25 安全修复回归 (VULN-029/033/034/035/036) ----


def _seed_completed_run_and_proposal(runtime, user_id: str, proposal_type: str) -> tuple[str, str]:  # type: ignore[no-untyped-def]
    repository = runtime.repository
    thread = repository.create_agent_thread(user_id, "测试")
    run, _created = repository.create_agent_run(thread["id"], user_id, "想看测试", f"key-{proposal_type}")
    repository.update_agent_run(str(run["id"]), status="completed")
    proposal_id = "p" * 24
    graph_for(runtime).cache.set(
        "agent_proposal",
        proposal_id,
        {
            "owner_id": user_id,
            "run_id": str(run["id"]),
            "state": "ready",
            "type": proposal_type,
            "label": "测试提案",
            "source_label": "测试来源",
        },
    )
    return str(run["id"]), proposal_id


def test_agent_confirm_business_permission_follows_proposal_type(tmp_path: Path) -> None:
    """VULN-036: retry 提案要求 download.retry, 订阅提案要求 subscription.create。"""
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        runtime = client.app.state.runtime
        retry_user = identity_for(runtime).create_user(
            "sub-uploader", "sub-uploader-password", ["agent.use", "subscription.create"]
        )
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.post(
            "/api/auth/login",
            json={"username": "sub-uploader", "password": "sub-uploader-password"},
        ).status_code == 200

        # 持 subscription.create 而无 download.retry: retry 提案必须被拒。
        _run_id, proposal_id = _seed_completed_run_and_proposal(runtime, str(retry_user["id"]), "agent_retry_download")
        response = client.post(
            "/api/v1/agent/actions/confirm",
            json={"run_id": _run_id, "proposal_id": proposal_id},
        )
        assert response.status_code == 400
        assert "权限不足" in response.json()["message"]

        # 权限齐备的同类用户通过权限门禁, 进入后续执行校验(此处以未知提案来源报错为准,
        # 不得再出现 权限不足)。
        ok_user = identity_for(runtime).create_user(
            "full-retry", "full-retry-password", ["agent.use", "download.retry"]
        )
        run_id2, proposal_id2 = _seed_completed_run_and_proposal(runtime, str(ok_user["id"]), "agent_retry_download")
        good = client.post(
            "/api/v1/agent/actions/confirm",
            json={"run_id": run_id2, "proposal_id": proposal_id2},
        )
        body = good.json()
        assert "权限不足" not in str(body.get("message", ""))


def test_static_episode_thumbnails_require_session(tmp_path: Path) -> None:
    """VULN-035: 私有媒体帧缩略图必须登录后可读, 其余静态资源保持公开。"""
    config = config_for(tmp_path)
    static_root = tmp_path / "static"
    thumb_dir = static_root / "episode-thumbnails"
    thumb_dir.mkdir(parents=True)
    (thumb_dir / "abc.jpg").write_bytes(b"frame")
    (static_root / "monitor-hero.png").write_bytes(b"hero")
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.get("/static/monitor-hero.png").status_code == 200
        assert client.get("/static/episode-thumbnails/abc.jpg").status_code == 401
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        assert client.get("/static/episode-thumbnails/abc.jpg").status_code == 200


def test_resumable_upload_quota_and_stale_reaper(tmp_path: Path) -> None:
    """VULN-029: 每用户在传数量/总量配额 + 陈旧 .part 回收。"""
    from ab_monitor.services import uploads as uploads_module

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    service = ResumableUploadService(repository, tmp_path / "uploads")

    # 先造一个陈旧上传: 回退 updated_at, 清扫后 .part 删除、行转 expired。
    stale = service.create("u1", "stale.mkv", 2048, {})
    stale_path = tmp_path / "uploads" / f"{stale['id']}.part"
    assert stale_path.exists()
    with repository.session() as db, db.begin():
        row = db.get(ResumableUpload, stale["id"])
        assert row is not None
        row.updated_at = 1.0
    assert service.cleanup_stale_uploads() == 1
    assert not stale_path.exists()
    after = repository.get_upload(str(stale["id"]), "u1")
    assert after is not None and after["state"] == "expired"

    # 过期的上传不再计入在传配额: 可以重新打满。
    for index in range(uploads_module.MAX_ACTIVE_UPLOADS_PER_USER):
        service.create("u1", f"video{index}.mkv", 1024, {})
    with pytest.raises(ValueError, match="上传任务过多"):
        service.create("u1", "overflow.mkv", 1024, {})
    # 其他用户不受影响。
    service.create("u2", "other.mkv", 1024, {})


def test_safe_hls_name_no_longer_exposes_sidecars() -> None:
    """VULN-034: status.json/ffmpeg.log 只在服务端使用, 不对 HTTP 暴露。"""
    import ab_bangumi_monitor as legacy

    assert legacy.safe_hls_name("index.m3u8") == "index.m3u8"
    assert legacy.safe_hls_name("seg-001.ts") == "seg-001.ts"
    for name in ("status.json", "ffmpeg.log", "../index.m3u8"):
        with pytest.raises(ValueError):
            legacy.safe_hls_name(name)


def test_quark_share_url_requires_exact_host(tmp_path: Path) -> None:
    """VULN-033: 子串绕过 (query 携带 pan.quark.cn/s/) 必须被拒。"""
    from ab_monitor.agents.network import validate_quark_share_url
    from ab_monitor.services.agent import AgentService

    assert validate_quark_share_url("https://pan.quark.cn/s/c98f142596d8") == "https://pan.quark.cn/s/c98f142596d8"
    for bad in (
        "https://evil.com/?x=pan.quark.cn/s/abc",
        "http://pan.quark.cn/s/abc",
        "https://pan.quark.cn.evil.com/s/abc",
        "https://pan.quark.cn/download/1",
        "not a url",
    ):
        with pytest.raises(ValueError):
            validate_quark_share_url(bad)

    # submit_quark_fetch 的 URL 校验先于夸克开关: 恶意构造返回 URL 错误而非"未启用"。
    runtime = SimpleNamespace(
        monitor=SimpleNamespace(
            app_settings=SimpleNamespace(private_payload=lambda: {"services": {}}),
        ),
        repository=StateRepository(tmp_path / "state.db"),
    )
    runtime.repository.initialize()
    service = AgentService(inject_agent_tool_ports(inject_netdisk_test_ports(runtime)))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="夸克网盘分享链接"):
        service.submit_quark_fetch({"id": "u"}, "https://evil.com/?x=pan.quark.cn/s/abc", "标题")


def test_bgm_image_proxy_allowlist(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """bgm 图片代理只出站 bgm.tv/lain.bgm.tv 的 https 地址(防 SSRF)。

    评论表情/头像经 /api/v1/bgm/img 转发: 浏览器直连 bgm.tv 不一定可达,
    页面 HTML 本身就是服务端抓取的。
    """
    config = config_for(tmp_path)
    app = create_app(config)
    recorded: list[str] = []

    class FakeResponse:
        status_code = 200
        content = b"gif-bytes"
        text = ""
        headers: ClassVar = {"content-type": "image/gif"}

    class FakeAsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> FakeAsyncClient:
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

        async def aclose(self) -> None:
            return None

        async def get(self, url: str, **kwargs: object) -> FakeResponse:
            recorded.append(str(url))
            return FakeResponse()

    monkeypatch.setattr("ab_monitor.integrations.capabilities.AsyncPurposeClient", FakeAsyncClient)

    with TestClient(app, base_url="http://testserver") as client:
        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text

        ok = client.get("/api/v1/bgm/img", params={"u": "https://bgm.tv/img/smiles/tv/15.gif"})
        assert ok.status_code == 200
        assert ok.content == b"gif-bytes"
        assert ok.headers["cache-control"].startswith("public")
        assert recorded == ["https://bgm.tv/img/smiles/tv/15.gif"]

        lain = client.get("/api/v1/bgm/img", params={"u": "https://lain.bgm.tv/pic/user/l/a.jpg"})
        assert lain.status_code == 200

        # 白名单外 host、非 https、伪装域名一律 400 且绝不出站。
        for bad in [
            "https://evil.example/a.gif",
            "http://bgm.tv/a.gif",
            "https://bgm.tv.evil.com/a.gif",
            "https://lain.bgm.tv@evil.example/a.gif",
        ]:
            rejected = client.get("/api/v1/bgm/img", params={"u": bad})
            assert rejected.status_code == 400, bad
        assert not any("evil" in url for url in recorded)


def test_ai_providers_ordered_chain(tmp_path: Path) -> None:
    """多备用 AI: providers 有序列表按顺序构建嵌套故障切换链。

    0 号为主 AI, 其余按优先级递补; api_key 缺省沿用同 id 已存密钥,
    显式空串清除; 旧 fallback_* 单备用字段在无 providers 时仍生效。
    """
    config = config_for(tmp_path)
    app = create_app(config)
    with TestClient(app, base_url="http://testserver") as client:
        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text

        # 保存 1 主 + 2 备。
        saved = client.post("/api/settings", json={"ai": {"providers": [
            {"id": "primary", "base_url": "https://primary.example/v1", "model": "main-model", "api_key": "key-main"},
            {"base_url": "https://backup-a.example/v1", "model": "backup-a", "api_key": "key-a"},
            {"base_url": "https://backup-b.example/v1", "model": "backup-b", "api_key": "key-b"},
        ]}})
        assert saved.status_code == 200, saved.text
        providers = saved.json()["ai"]["providers"]
        assert [p["id"] for p in providers] == ["primary", providers[1]["id"], providers[2]["id"]]
        assert [p["base_url"] for p in providers] == [
            "https://primary.example/v1", "https://backup-a.example/v1", "https://backup-b.example/v1",
        ]
        assert all(p["api_key_set"] for p in providers)
        assert all("api_key" not in p for p in providers)
        # 主 AI 镜像到旧字段。
        assert saved.json()["ai"]["base_url"] == "https://primary.example/v1"
        assert saved.json()["ai"]["model"] == "main-model"

        # 客户端链: primary → a → b。
        from ab_bangumi_monitor import OpenAICompatClient
        store = graph_for(app.state.runtime).app_settings
        client_chain = OpenAICompatClient(store.private_payload())
        assert client_chain.model == "main-model"
        first_fallback = client_chain.fallback
        assert first_fallback is not None and first_fallback.model == "backup-a"
        second_fallback = first_fallback.fallback
        assert second_fallback is not None and second_fallback.model == "backup-b"
        assert second_fallback.fallback is None

        # 重排(拖拽语义): 备用 A 提为主, 原 主→备用。api_key 按 id 保留。
        reordered = client.post("/api/settings", json={"ai": {"providers": [
            {"id": providers[1]["id"], "base_url": "https://backup-a.example/v1", "model": "backup-a"},
            {"id": "primary", "base_url": "https://primary.example/v1", "model": "main-model"},
            {"id": providers[2]["id"], "base_url": "https://backup-b.example/v1", "model": "backup-b"},
        ]}})
        assert reordered.status_code == 200, reordered.text
        providers2 = reordered.json()["ai"]["providers"]
        assert [p["base_url"] for p in providers2] == [
            "https://backup-a.example/v1", "https://primary.example/v1", "https://backup-b.example/v1",
        ]
        assert all(p["api_key_set"] for p in providers2)  # 密钥按 id 保留

        # 禁用条目不进链。
        disabled = client.post("/api/settings", json={"ai": {"providers": [
            {"id": "p1", "base_url": "https://p1.example/v1", "model": "m1", "api_key": "k1", "enabled": False},
            {"id": "p2", "base_url": "https://p2.example/v1", "model": "m2", "api_key": "k2"},
        ]}})
        assert disabled.status_code == 200
        store = graph_for(app.state.runtime).app_settings
        chain = OpenAICompatClient(store.private_payload())
        assert chain.model == "m2"
        assert chain.fallback is None

        # 空列表拒绝(至少保留一个提供商)。
        empty = client.post("/api/settings", json={"ai": {"providers": []}})
        assert empty.status_code == 400


def test_setup_status_and_qb_probe_guide_first_install(tmp_path: Path, monkeypatch) -> None:
    """首装向导契约: 全新实例(仅建号) done=false; 配好 qB + 媒体目录后
    done=true; /api/v1/settings/test-qb 按提交值对 qB 做真实登录+版本握手,
    只探测不落盘; 地址缺失/协议不合法必须 400。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(tmp_path / "nas-downloads"))
    (tmp_path / "nas-downloads").mkdir()
    config = config_for(tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        # 未登录先打一发: 设置面接口不得裸奔。
        assert client.get("/api/v1/setup/status").status_code == 401

        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text

        fresh = client.get("/api/v1/setup/status")
        assert fresh.status_code == 200, fresh.text
        assert fresh.json()["initialized"] is True
        assert fresh.json()["done"] is False
        # 首次初始化会把旧版单一根迁移成默认媒体根(指向应用下载目录),
        # 所以 media_ready 天生为真; 真正卡住 done 的是没有默认值的 qB。
        assert fresh.json()["media_ready"] is True
        assert fresh.json()["media_root_count"] >= 1
        assert fresh.json()["qb_configured"] is False
        assert fresh.json()["ai_configured"] is False

        missing = client.post("/api/v1/settings/test-qb", json={})
        assert missing.status_code == 400
        assert "地址" in missing.json()["detail"]
        scheme = client.post("/api/v1/settings/test-qb", json={"qb_url": "ftp://127.0.0.1:1"})
        assert scheme.status_code == 400
        assert "http" in scheme.json()["detail"]

        class FakeQb(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return None

            def _reply(self, payload: bytes) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(length).decode()
                if self.path == "/api/v2/auth/login" and "username=" in body:
                    self._reply(b"Ok.")
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_GET(self) -> None:
                if self.path == "/api/v2/app/version":
                    self._reply(b"5.0.2")
                else:
                    self.send_response(404)
                    self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeQb)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        qb_url = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            probe = client.post(
                "/api/v1/settings/test-qb",
                json={"qb_url": qb_url, "qb_username": "admin", "qb_password": "pw"},
            )
            assert probe.status_code == 200, probe.text
            assert probe.json() == {"ok": True, "version": "5.0.2", "elapsed_ms": probe.json()["elapsed_ms"]}
            assert probe.json()["elapsed_ms"] >= 0
            # 探测是只读动作: 提交的地址与凭据绝不写进配置。
            services = client.app.state.runtime.configuration.private_payload()["services"]
            assert not services.get("qb_url")
        finally:
            server.shutdown()

        runtime = client.app.state.runtime
        runtime.configuration.patch_services({"qb_url": qb_url})
        library_dir = tmp_path / "anime-library"
        library_dir.mkdir()
        media = runtime.media_library
        values = media.validate_root_values({
            "name": "library", "host_path": str(library_dir), "is_primary": True,
            "downloader_path": "/anime-library",
        })
        media.repository.create_root(values)

        done = client.get("/api/v1/setup/status")
        assert done.status_code == 200
        assert done.json()["qb_configured"] is True
        assert done.json()["media_ready"] is True
        # 默认迁移根 + 本用例新增根。
        assert done.json()["media_root_count"] == 2
        assert done.json()["done"] is True


@pytest.mark.parametrize("proposal_type,required_permission", [
    ("download_delete", "download.replace"),
    ("quark_file_operation", "quark.manage"),
])
def test_agent_confirm_media_mutation_requires_current_permission(
    tmp_path: Path, proposal_type: str, required_permission: str,
) -> None:
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup", json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        runtime = client.app.state.runtime
        identity = identity_for(runtime)
        user = identity.create_user("media-user", "media-user-password", ["agent.use", required_permission])
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.post(
            "/api/auth/login", json={"username": "media-user", "password": "media-user-password"},
        ).status_code == 200
        run_id, proposal_id = _seed_completed_run_and_proposal(runtime, str(user["id"]), proposal_type)

        updated = identity.update_user(str(user["id"]), permissions=["agent.use"])
        response = client.post("/api/v1/agent/actions/confirm", json={"run_id": run_id, "proposal_id": proposal_id})

        assert required_permission not in updated["permissions"]
        assert response.status_code == 400
        assert "权限不足" in response.json()["message"]
