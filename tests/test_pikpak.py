from __future__ import annotations

import datetime
import io
import json
import urllib.error
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.jobs import BackgroundJobService, JobActor
from ab_monitor.jobs.execution import ExecutionCanceled
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.pikpak import (
    FAILED_RETRY_SECONDS,
    PikPakDuplicateTask,
    PikPakError,
    PikPakQuotaExceeded,
    PikPakService,
)
from ab_monitor.worker import Worker
from job_domain_test_support import build_job_service, legacy_job_update, read_job_rows, seed_job_store

TODAY = "2026-10-01"


@pytest.fixture(autouse=True)
def synthetic_download_dns(monkeypatch):
    # All transports below are in memory. Supply public DNS for the dummy CDN.
    monkeypatch.setattr("ab_monitor.agents.network._resolve_public_addresses", lambda *_: ["93.184.216.34"])


class FakeRepository:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], dict[str, Any]] = {}
        self.audits: list[dict[str, Any]] = []

    def get_cache_entry(self, namespace: str, key: str) -> dict[str, Any] | None:
        return self.entries.get((namespace, key))

    def set_cache(
        self,
        namespace: str,
        key: str,
        value: Any,
        *,
        ts: float | None = None,
        **_kwargs: Any,
    ) -> None:
        self.entries[(namespace, key)] = {"ts": ts or 0.0, "value": value}

    def delete_cache_entry(self, namespace: str, key: str) -> bool:
        return self.entries.pop((namespace, key), None) is not None

    def record_audit(self, key: str, user: Any, action: str, target: str, payload: Any) -> None:
        self.audits.append({"key": key, "action": action, "target": target, "payload": payload})


class FakeQb:
    def __init__(self, torrents: list[dict[str, Any]] | None = None) -> None:
        self.items = torrents or []
        self.calls: list[str] = []

    def torrents(self) -> list[dict[str, Any]]:
        self.calls.append("torrents")
        if isinstance(self.items, Exception):
            raise self.items
        return [dict(item) for item in self.items]


class FakeSettings:
    def __init__(self, services: dict[str, Any] | None = None) -> None:
        self.services = services or {}

    def private_payload(self) -> dict[str, Any]:
        return {"services": dict(self.services)}

    def patch_services(self, values: dict[str, Any]) -> None:
        self.services.update(values)


class FakeResponse:
    def __init__(self, payload: dict[str, Any]):
        self.payload = payload

    def read(self, _amount: int | None = None) -> bytes:
        return json.dumps(self.payload).encode()

    def close(self) -> None:
        return None

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


class RawResponse:
    """Streaming CDN-style body for retrieval download tests."""

    def __init__(self, body: bytes, *, status: int = 200, headers=None):
        self.body = body
        self.offset = 0
        self.status = status
        self.headers = headers or {}

    def read(self, amount: int | None = None) -> bytes:
        if self.offset >= len(self.body):
            return b""
        take = len(self.body) if amount is None else min(amount, len(self.body) - self.offset)
        chunk = self.body[self.offset:self.offset + take]
        self.offset += take
        return chunk

    def close(self) -> None:
        return None

    def __enter__(self) -> RawResponse:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


class FakeJobBoard:
    """Bridge-shaped board: job state lives in a real job domain service."""

    def __init__(self, downloader_root: str) -> None:
        self.downloader_root = downloader_root
        self.service = build_job_service()

    def _background_jobs_unlocked(self) -> dict[str, dict[str, Any]]:
        return read_job_rows(self.service)

    def _save_background_jobs_unlocked(self, jobs: dict[str, dict[str, Any]]) -> None:
        seed_job_store(self.service, jobs)

    def cleanup_background_jobs_unlocked(self, jobs: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return BackgroundJobService.cleanup(jobs)

    def _set_background_job(self, job_id: str, **patch: Any) -> None:
        legacy_job_update(self.service, job_id, patch)

    def default_downloader_path(self) -> str:
        return self.downloader_root


class FakeLegacy:
    magnet_from_source = staticmethod(lambda name, url, info_hash=None: fake_magnet(name, url, info_hash))
    today = staticmethod(lambda: datetime.date(2026, 10, 1))
    now_iso = staticmethod(lambda: "2026-10-01T00:00:00")
    ab_safe_path_segment = staticmethod(
        lambda value: "".join(c for c in str(value) if c.isalnum() or c in "._-")[:80]
    )


class FakeOpener:
    """Canned response queue; records every request for assertions."""

    def __init__(self, responses: list[Any]):
        self.responses = list(responses)
        self.requests: list[urllib.request.Request] = []

    def open(self, request: Any, data: bytes | None = None, timeout: float = 20) -> Any:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError("unexpected extra PikPak request")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, (FakeResponse, RawResponse)):
            return item
        return FakeResponse(item)


def http_error(status: int, body: dict[str, Any]) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://user.mypikpak.com/v1/signin", status, "err", None, io.BytesIO(json.dumps(body).encode())
    )


def refresh_response(access: str = "A1", refresh: str = "") -> dict[str, Any]:
    return {"access_token": access, "refresh_token": refresh, "expires_in": 3600, "sub": "u1", "token_type": "Bearer"}


def fake_magnet(name: str | None, url: str | None, info_hash: str | None = None) -> str | None:
    if not info_hash:
        return None
    return f"magnet:?xt=urn:btih:{info_hash}&dn={name or 't'}"


def service(
    *,
    services: dict[str, Any] | None = None,
    torrents: list[dict[str, Any]] | None = None,
    responses: list[Any] | None = None,
    proxy_enabled: bool = True,
    now: float = 100_000,
    downloader_root: str = "/downloads",
    fetch_output_root: str | None = None,
) -> tuple[PikPakService, FakeQb, FakeRepository, FakeSettings, FakeOpener]:
    repository = FakeRepository()
    qb = FakeQb(torrents)
    # 旧用例的卡死时长按 24h 构造; 新的 15 天默认值由默认设置用例单独断言。
    test_services = dict(services or {})
    if test_services.get("pikpak_enabled"):
        test_services.setdefault("pikpak_stalled_hours", 24)
    app_settings = FakeSettings(test_services)
    proxy_cfg = {"enabled": proxy_enabled}
    board = FakeJobBoard(downloader_root)
    from ab_monitor.capabilities.netdisk import PikPakCapabilities
    opener = FakeOpener(responses or [])
    capabilities = PikPakCapabilities(app_settings, lambda: bool(proxy_cfg["enabled"]),
                                     lambda request, timeout: opener.open(request, timeout=timeout),
                                     lambda: TODAY, FakeLegacy.ab_safe_path_segment, board.default_downloader_path,
                                     qb.torrents, FakeLegacy.magnet_from_source,
                                     (lambda: fetch_output_root) if fetch_output_root else None)
    runtime = SimpleNamespace(repository=repository, pikpak=capabilities, jobs=board.service.capabilities(),
                              job_board=board)
    built = PikPakService(runtime, clock=lambda: now)
    return built, qb, repository, app_settings, opener


def torrent(
    torrent_hash: str,
    state: str,
    *,
    name: str = "Slime S04E95",
    last_activity: float = 0,
    progress: float = 0,
    dlspeed: int = 0,
    added_on: float = 0,
) -> dict[str, Any]:
    return {
        "hash": torrent_hash,
        "state": state,
        "name": name,
        "last_activity": last_activity,
        "progress": progress,
        "dlspeed": dlspeed,
        "added_on": added_on,
    }


HASH_A = "a" * 40
HASH_B = "b" * 40
NOW = 100_000.0


def test_settings_default_off_with_day_threshold() -> None:
    built, _qb, _repo, _settings, _opener = service()
    assert built.settings().enabled is False
    assert built.settings().stalled_hours == 360.0
    assert built.settings().bound is False


def test_proxy_disabled_blocks_bind_without_any_request() -> None:
    built, *_rest = service(proxy_enabled=False)
    try:
        built.bind("user@example.com", "pw")
    except PikPakError as exc:
        assert "代理" in str(exc)
    else:
        raise AssertionError("bind must fail when proxy is disabled")


def test_proxy_disabled_offload_reports_proxy_off_without_submissions() -> None:
    built, qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        torrents=[torrent(HASH_A, "stalledDL", last_activity=1)],
        proxy_enabled=False,
    )
    result = built.run_offload_cycle()
    assert result["status"] == "proxy_off"
    assert result["tracked"] == 0
    assert qb.calls == []
    # 未走代理时不发起任何提交; 状态缓存仅记录本轮摘要。
    assert repository.entries[(built.namespace, "state")]["value"]["items"] == {}


def test_bind_signs_in_and_persists_credentials() -> None:
    built, _qb, _repo, app_settings, opener = service(
        responses=[
            {"captcha_token": "CT"},
            refresh_response(access="A0", refresh="R1"),
            {"sub": "u1", "username": "someone@example.com", "vip": {"status": "vip"}},
        ]
    )
    result = built.bind("user@example.com", "pw")
    assert result["ok"] is True
    # 真实 about 接口不带用户名, 显示登录账号。
    assert result["username"] == "user@example.com"
    assert app_settings.services["pikpak_username"] == "user@example.com"
    assert app_settings.services["pikpak_password"] == "pw"
    assert app_settings.services["pikpak_refresh_token"] == "R1"
    assert app_settings.services["pikpak_device_id"]
    assert len(opener.requests) == 3
    # 登录请求绝不把令牌带回前端。
    assert "R1" not in json.dumps(result)


def test_bind_maps_bad_credentials_to_friendly_error() -> None:
    built, *_rest = service(responses=[
        {"captcha_token": "CT"},
        http_error(400, {"error": "invalid_grant", "error_description": "bad password"}),
    ])
    try:
        built.bind("user@example.com", "wrong")
    except PikPakError as exc:
        assert "账号或密码错误" in str(exc)
    else:
        raise AssertionError("bind must fail on 400 invalid credentials")


def test_bind_with_refresh_token_only_skips_signin_chain() -> None:
    built, _qb, _repo, app_settings, opener = service(
        responses=[refresh_response(access="A9", refresh="R2"), {"user_type": ""}],
    )
    result = built.bind("", "", refresh_token=" R0 ")
    assert result["ok"] is True
    assert "令牌绑定成功" in result["message"]
    # 只走 token 换发 + about 两次请求, 绝不碰 captcha/signin。
    assert len(opener.requests) == 2
    assert all("/auth/signin" not in str(request.full_url) for request in opener.requests)
    assert app_settings.services["pikpak_refresh_token"] == "R2"
    assert "pikpak_password" not in app_settings.services
    # 响应与持久层都不回显令牌明文。
    assert "R2" not in json.dumps(result)


def test_bind_refresh_token_keeps_optional_credentials() -> None:
    built, _qb, _repo, app_settings, opener = service(
        responses=[refresh_response(access="A9"), {"user_type": ""}],
    )
    result = built.bind("user@example.com", "pw", refresh_token="R0")
    assert result["ok"] is True
    assert result["username"] == "user@example.com"
    assert app_settings.services["pikpak_username"] == "user@example.com"
    assert app_settings.services["pikpak_password"] == "pw"
    # 响应没带新令牌时, 原令牌必须落盘, 绑定不能落空。
    assert app_settings.services["pikpak_refresh_token"] == "R0"
    assert all("/auth/signin" not in str(request.full_url) for request in opener.requests)


def test_bind_bad_refresh_token_maps_to_token_error() -> None:
    built, _qb, _repo, app_settings, _opener = service(
        responses=[http_error(400, {"error": "invalid_grant"})],
    )
    try:
        built.bind("", "", refresh_token="stale")
    except PikPakError as exc:
        assert "refresh_token 无效或已过期" in str(exc)
        assert "账号或密码" not in str(exc)
    else:
        raise AssertionError("bad refresh_token must fail with token-specific error")
    assert "pikpak_refresh_token" not in app_settings.services


def test_bind_requires_proxy_for_token_path_too() -> None:
    built, *_rest = service(proxy_enabled=False)
    try:
        built.bind("", "", refresh_token="R0")
    except PikPakError as exc:
        assert "代理" in str(exc)
    else:
        raise AssertionError("token bind must also be blocked when proxy is disabled")


def test_signin_captcha_challenge_surfaces_verification_url() -> None:
    built, *_rest = service(responses=[
        {"captcha_token": "", "url": "https://user.mypikpak.net/captcha/v2/txCaptcha.html?aid=x"},
    ])
    try:
        built.bind("user@example.com", "pw")
    except PikPakError as exc:
        assert "人机验证" in str(exc)
        assert "txCaptcha.html" in str(exc)
    else:
        raise AssertionError("captcha challenge must surface the verification url")


def test_unbind_clears_credentials() -> None:
    built, _qb, _repo, app_settings, _opener = service(services={"pikpak_refresh_token": "R", "pikpak_username": "u"})
    result = built.unbind()
    assert result["ok"] is True
    assert app_settings.services["pikpak_refresh_token"] == ""
    assert app_settings.services["pikpak_username"] == ""


def test_unbind_clears_tracked_offload_state_and_traffic() -> None:
    built, _qb, repository, app_settings, _opener = service(
        services={"pikpak_refresh_token": "R", "pikpak_username": "u"}
    )
    complete_item(built)
    seed_traffic(built, bytes_used=1024)
    built.unbind()
    assert app_settings.services["pikpak_refresh_token"] == ""
    assert (built.namespace, built.state_key) not in repository.entries
    assert (built.namespace, "last") not in repository.entries
    assert (built.namespace, built.traffic_key) not in repository.entries


def test_switching_pikpak_account_clears_old_cloud_tasks() -> None:
    built, _qb, repository, app_settings, _opener = service(
        services={
            "pikpak_username": "old@example.com",
            "pikpak_password": "old-password",
            "pikpak_refresh_token": "OLD",
        },
        responses=[
            {"captcha_token": "CT"},
            refresh_response(access="A0", refresh="R1"),
            {"sub_type": "vip"},
        ],
    )
    complete_item(built)
    seed_traffic(built, bytes_used=1024)
    result = built.bind("new@example.com", "new-password")
    assert result["ok"] is True
    assert app_settings.services["pikpak_username"] == "new@example.com"
    assert (built.namespace, built.state_key) not in repository.entries
    # 换号会清掉旧账号 1KB 流量; 新号绑定/探测自身产生的少量 API 流量仍会记账。
    traffic = repository.entries.get((built.namespace, built.traffic_key))
    assert traffic is None or traffic["value"]["bytes"] < 1024


def test_offload_budget_caps_attempts_when_submissions_keep_failing() -> None:
    built, _qb, repository, _settings, opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        torrents=[
            torrent(HASH_A, "stalledDL", last_activity=1),
            torrent(HASH_B, "stalledDL", last_activity=1),
            torrent("c" * 40, "stalledDL", last_activity=1),
        ],
        responses=[
            refresh_response(),
            http_error(500, {}),
            http_error(500, {}),
        ],
    )
    result = built.run_offload_cycle()
    items = repository.entries[(built.namespace, "state")]["value"]["items"]
    assert result["errors"] == 2
    assert len(items) == 2
    assert len(opener.requests) == 3


def test_canceled_retrieve_job_releases_queue_for_retry() -> None:
    """取回任务取消后必须清掉 retrieve=queued/running, 否则该任务永久不再重试。"""
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[],
    )
    complete_item(built, extra={"file_id": "FILE1"})
    job = built.submit_retrieve_job(torrent_hash=HASH_A, name="Slime 01", task_id="T1")
    holder = {"id": str(job["id"])}
    built._collect_task_files = lambda _file_id: [
        {"id": "F1", "name": "01.mkv", "size": 10, "web_link": "http://example.invalid/01.mkv"}
    ]

    def cancel_mid_file(*_args: Any, **_kwargs: Any) -> None:
        built.runtime.job_board.service.job_action(
            {"job_id": holder["id"], "action": "cancel"}, JobActor.system())
        raise ExecutionCanceled("canceled during retrieval")

    built._retrieve_one_file = cancel_mid_file  # type: ignore[method-assign]
    built.run_retrieve_job(holder["id"])
    rows = read_job_rows(built.jobs)
    assert rows[holder["id"]]["status"] == "canceled"
    item = repository.entries[(built.namespace, built.state_key)]["value"]["items"][HASH_A]
    assert item["retrieve"] == ""
    assert item["retrieve_job_id"] == ""

    # 下一轮必须能重新排队一个取回任务, 而不是永久停在等待取回。
    built.run_offload_cycle()
    rows = read_job_rows(built.jobs)
    assert len(rows) == 2
    item = repository.entries[(built.namespace, built.state_key)]["value"]["items"][HASH_A]
    assert item["retrieve"] == "queued"
    assert item["retrieve_job_id"] and item["retrieve_job_id"] != holder["id"]


def test_rescue_row_uses_local_retrieval_progress() -> None:
    built, *_rest = service(services={"pikpak_refresh_token": "R"})
    item = {
        "name": "n", "phase": "complete", "retrieve": "running", "size": 1000,
        "retrieve_total": 1000, "retrieve_bytes": 400, "retrieve_speed": 50, "retrieve_eta": 12,
        "submitted_at": 1, "updated_at": 2,
    }
    row = built._rescue_row(HASH_A, item, 0)
    assert row["phase_label"] == "正在取回片库"
    assert row["progress"] == 40.0
    assert row["completed_size"] == 400
    assert row["size"] == 1000
    assert row["download_speed"] == 50
    assert row["eta_seconds"] == 12


def test_download_to_file_reports_progress_callback(tmp_path) -> None:
    built, _qb, _repository, _settings, _opener = service(responses=[RawResponse(b"0123456789")])
    seen: list[int] = []
    built._download_to_file(
        "http://example.invalid/movie.mp4", tmp_path / "movie.mp4", expected_size=10,
        on_progress=seen.append)
    assert seen and seen[-1] == 10


def test_download_to_file_resumes_owned_partial_with_range(tmp_path) -> None:
    from ab_monitor.services.netdisk_files import NetdiskFile

    url = "http://example.invalid/movie.mp4"
    built, _qb, _repository, _settings, opener = service(responses=[
        RawResponse(b"56789", status=206, headers={"ETag": '"original"', "Content-Range": "bytes 5-9/10"}),
    ])
    target = tmp_path / "movie.mp4"
    transfer = NetdiskFile(target, url, 10)
    with transfer.open_part(0, {"ETag": '"original"'}) as stream:
        stream.write(b"01234")
    assert built._download_to_file(url, target, expected_size=10) == 10
    assert target.read_bytes() == b"0123456789"
    assert not transfer.part.exists()
    assert opener.requests[-1].headers.get("Range") == "bytes=5-"
    assert opener.requests[-1].headers.get("If-range") == '"original"'


def test_download_to_file_restarts_when_server_ignores_range(tmp_path) -> None:
    from ab_monitor.services.netdisk_files import NetdiskFile

    url = "http://example.invalid/movie.mp4"
    built, _qb, _repository, _settings, _opener = service(responses=[RawResponse(b"0123456789")])
    target = tmp_path / "movie.mp4"
    transfer = NetdiskFile(target, url, 10)
    with transfer.open_part(0, {"ETag": '"original"'}) as stream:
        stream.write(b"XXXXX")
    assert built._download_to_file(url, target, expected_size=10) == 10
    assert target.read_bytes() == b"0123456789"
    assert not transfer.part.exists()


def test_download_to_file_finalizes_prepared_publication_without_request(tmp_path, monkeypatch) -> None:
    from ab_monitor.services.netdisk_files import NetdiskFile

    url = "http://example.invalid/movie.mp4"
    built, _qb, _repository, _settings, opener = service(responses=[])
    target = tmp_path / "movie.mp4"
    transfer = NetdiskFile(target, url, 10)
    with transfer.open_part(0, {}) as stream:
        stream.write(b"0123456789")

    def interrupt(*_args, **_kwargs):
        raise OSError("simulated stop before publication")

    with monkeypatch.context() as during_publish, pytest.raises(OSError, match="simulated stop"):
        during_publish.setattr("ab_monitor.services.netdisk_files.rename_exclusive", interrupt)
        transfer.publish(10)
    assert transfer.prepared_size() == 10
    assert built._download_to_file(url, target, expected_size=10) == 10
    assert target.read_bytes() == b"0123456789"
    assert not transfer.part.exists()
    assert opener.requests == []


def test_download_to_file_does_not_publish_oversized_unowned_partial(tmp_path) -> None:
    url = "http://example.invalid/movie.mp4"
    built, _qb, _repository, _settings, opener = service(responses=[RawResponse(b"0123456789")])
    target = tmp_path / "movie.mp4"
    partial = target.with_suffix(".mp4.part")
    partial.write_bytes(b"unowned partial")
    assert built._download_to_file(url, target, expected_size=10) == 10
    assert target.read_bytes() == b"0123456789"
    assert partial.read_bytes() == b"unowned partial"
    assert "Range" not in opener.requests[-1].headers


def test_download_to_file_rejects_wrong_range_and_preserves_owned_prefix(tmp_path):
    from ab_monitor.services.netdisk_files import NetdiskFile

    url = "http://example.invalid/movie.mp4"
    built, _qb, _repository, _settings, _ = service(responses=[
        RawResponse(b"56789", status=206, headers={"ETag": '"original"', "Content-Range": "bytes 4-8/10"}),
    ])
    target = tmp_path / "movie.mp4"
    transfer = NetdiskFile(target, url, 10)
    with transfer.open_part(0, {"ETag": '"original"'}) as stream:
        stream.write(b"01234")
    with pytest.raises(ValueError, match="续传范围"):
        built._download_to_file(url, target, expected_size=10)
    assert transfer.part.read_bytes() == b"01234"
    assert not target.exists()


def test_retrieval_failure_stops_after_three_attempts() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        torrents=[],
    )
    complete_item(built)
    built._collect_task_files = lambda _file_id: (_ for _ in ()).throw(PikPakError("cloud file gone"))  # type: ignore[method-assign]
    for _ in range(3):
        job = built.submit_retrieve_job(torrent_hash=HASH_A, name="Slime 01", task_id="T1")
        built.run_retrieve_job(str(job["id"]))
    item = repository.entries[(built.namespace, built.state_key)]["value"]["items"][HASH_A]
    assert item["retrieve_attempts"] == 3
    assert item["retrieve_failed"] is True
    jobs_before = len(read_job_rows(built.jobs))
    built.run_offload_cycle()
    assert len(read_job_rows(built.jobs)) == jobs_before


def test_offload_cycle_save_does_not_clobber_retrieval_result() -> None:
    """循环开始时读的旧快照不能把取回任务刚写入的 retrieved 覆盖回 complete。"""
    built, _qb, repository, _settings, _opener = service()
    complete_item(built)
    stale = built._load_state()
    built._update_item(
        HASH_A,
        phase="retrieved",
        retrieve="",
        output_dir="/media/Slime01",
        retrieved_at=NOW,
    )
    built._save_state(stale, status="active", now=NOW + 1)
    item = repository.entries[(built.namespace, built.state_key)]["value"]["items"][HASH_A]
    assert item["phase"] == "retrieved"
    assert item["output_dir"] == "/media/Slime01"


def test_offload_submits_only_long_stalled_incomplete_torrent() -> None:
    built, qb, repository, _settings, opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        torrents=[
            torrent(HASH_A, "stalledDL", last_activity=NOW - 25 * 3600),
            torrent(HASH_B, "stalledDL", last_activity=NOW - 60),
            torrent("c" * 40, "downloading", dlspeed=512, last_activity=1),
            torrent("d" * 40, "stalledDL", progress=1.0, last_activity=1),
            torrent("short", "stalledDL", last_activity=1),
        ],
        responses=[refresh_response(), {"task": {"id": "T1"}}],
    )
    result = built.run_offload_cycle()
    assert result["status"] == "active"
    assert result["submitted_now"] == 1
    items = repository.entries[(built.namespace, "state")]["value"]["items"]
    assert list(items) == [HASH_A]
    assert items[HASH_A]["task_id"] == "T1"
    assert items[HASH_A]["phase"] == "submitted"
    # 提交的磁力来自 hash+名称, 只含 xt/dn, 不碰 qB 任务本身。
    submit_body = json.loads(opener.requests[-1].data.decode())
    assert submit_body["kind"] == "drive#file"
    assert submit_body["folder_type"] == "DOWNLOAD"
    assert submit_body["name"] == "Slime S04E95"
    assert submit_body["upload_type"] == "UPLOAD_TYPE_URL"
    # PikPak proto 要求 url 是 {"url": magnet} 对象, 字符串会被 400 拒绝。
    assert submit_body["url"]["url"].startswith(f"magnet:?xt=urn:btih:{HASH_A}")
    assert qb.calls == ["torrents"]
    assert repository.audits and repository.audits[-1]["action"] == "pikpak.offload.submit"


def test_offload_marks_duplicate_task_as_exists() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        torrents=[torrent(HASH_A, "stalledDL", last_activity=1)],
        responses=[refresh_response(), http_error(400, {"error_code": 6, "error_description": "task exists"})],
    )
    result = built.run_offload_cycle()
    assert result["submitted_now"] == 1
    items = repository.entries[(built.namespace, "state")]["value"]["items"]
    assert items[HASH_A]["phase"] == "exists"
    assert result["errors"] == 0


def seed_failed_item(built: PikPakService, repository: FakeRepository, *, updated_at: float) -> None:
    repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "Slime S04E95",
                    "magnet": f"magnet:?xt=urn:btih:{HASH_A}&dn=Slime+S04E95",
                    "task_id": "",
                    "phase": "failed",
                    "progress": 0.0,
                    "size": 0,
                    "submitted_at": NOW - 2 * 86400,
                    "updated_at": updated_at,
                    "attempts": 3,
                    "error": "proto syntax error",
                }
            },
            "updated_at": updated_at,
        },
    )


def test_failed_item_retries_after_cooldown() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        torrents=[torrent(HASH_A, "stalledDL", last_activity=1)],
        responses=[refresh_response(), {"task": {"id": "T2"}}],
    )
    seed_failed_item(built, repository, updated_at=NOW - FAILED_RETRY_SECONDS - 1)
    result = built.run_offload_cycle()
    assert result["submitted_now"] == 1
    item = repository.entries[(built.namespace, built.state_key)]["value"]["items"][HASH_A]
    assert item["phase"] == "submitted"
    assert item["task_id"] == "T2"
    assert item["attempts"] == 1


def test_failed_item_waits_out_cooldown() -> None:
    built, _qb, repository, _settings, opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        torrents=[torrent(HASH_A, "stalledDL", last_activity=1)],
    )
    seed_failed_item(built, repository, updated_at=NOW - 60)
    result = built.run_offload_cycle()
    assert result["submitted_now"] == 0
    item = repository.entries[(built.namespace, built.state_key)]["value"]["items"][HASH_A]
    assert item["phase"] == "failed"
    assert item["attempts"] == 3
    assert opener.requests == []


def test_create_offline_task_derives_name_from_magnet_dn() -> None:
    built, _qb, _repository, _settings, opener = service(
        services={"pikpak_refresh_token": "R"},
        responses=[refresh_response(), {"task": {"id": "T9"}}],
    )
    magnet = f"magnet:?xt=urn:btih:{HASH_A}&dn=%E5%B9%B3%E5%87%A1%E8%81%8C%E4%B8%9A"
    assert built.create_offline_task(magnet) == "T9"
    submit_body = json.loads(opener.requests[-1].data.decode())
    assert submit_body["name"] == "平凡职业"
    assert submit_body["url"] == {"url": magnet}


def test_offline_task_captcha_uses_files_action_and_retries() -> None:
    """离线创建被 captcha 拦截时必须按 POST:/drive/v1/files 初始化并重试。"""
    built, _qb, _repository, _settings, opener = service(
        services={"pikpak_refresh_token": "R"},
        responses=[
            refresh_response(),
            http_error(400, {"error_code": 9, "error_description": "Verification code is invalid"}),
            {"captcha_token": "CAP"},
            {"task": {"id": "T9"}},
        ],
    )
    assert built.create_offline_task(f"magnet:?xt=urn:btih:{HASH_A}&dn=x") == "T9"
    files_requests = [request for request in opener.requests if request.full_url.endswith("/drive/v1/files")]
    init_requests = [request for request in opener.requests if "/shield/captcha/init" in request.full_url]
    assert len(files_requests) == 2
    assert len(init_requests) == 1
    assert json.loads(init_requests[0].data.decode())["action"] == "POST:/drive/v1/files"
    assert files_requests[-1].headers.get("X-captcha-token") == "CAP"


def test_offload_duplicate_maps_to_dedicated_exception() -> None:
    built, *_rest = service(
        services={"pikpak_refresh_token": "R"},
        responses=[refresh_response(), http_error(400, {"error_code": 6, "error_description": "task exists"})],
    )
    try:
        built.create_offline_task("magnet:?xt=urn:btih:x")
    except PikPakDuplicateTask:
        pass
    else:
        raise AssertionError("duplicate submission must raise PikPakDuplicateTask")


def test_poll_updates_tracked_task_to_complete() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[
            refresh_response(),
            {"task": {"phase": "PHASE_TYPE_COMPLETE", "progress": 2, "name": "file.mkv", "file_size": 5}},
        ],
    )
    repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "n",
                    "magnet": "magnet:?x",
                    "task_id": "T1",
                    "phase": "running",
                    "progress": 10.0,
                    "size": 0,
                    "submitted_at": NOW - 600,
                    "updated_at": NOW - 300,
                    "attempts": 1,
                    "error": "",
                }
            },
        },
        ts=NOW - 300,
    )
    result = built.run_offload_cycle()
    items = repository.entries[(built.namespace, "state")]["value"]["items"]
    assert items[HASH_A]["phase"] == "complete"
    assert items[HASH_A]["progress"] == 100.0
    assert items[HASH_A]["size"] == 5
    assert result["complete"] == 1


def test_poll_computes_cloud_speed_and_eta() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[
            refresh_response(),
            {"task": {"phase": "PHASE_TYPE_RUNNING", "progress": 20, "name": "n", "file_size": 1000}},
        ],
    )
    repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "n", "magnet": "magnet:?x", "task_id": "T1", "phase": "running",
                    "progress": 10.0, "size": 1000, "submitted_at": NOW - 600,
                    "updated_at": NOW - 100, "attempts": 1, "error": "",
                }
            },
        },
        ts=NOW - 100,
    )
    built.run_offload_cycle()
    item = repository.entries[(built.namespace, built.state_key)]["value"]["items"][HASH_A]
    # 100 秒内进度 10% -> 20%: 100 字节 / 100 秒 = 1 B/s, 剩余 800 字节 -> 800 秒。
    assert item["download_speed"] == 1.0
    assert item["eta_seconds"] == 800
    assert item["progress"] == 20.0


def test_first_running_poll_ignores_queue_time_in_speed() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[
            refresh_response(),
            {"task": {"phase": "PHASE_TYPE_RUNNING", "progress": 20, "name": "n", "file_size": 1000}},
            {"task": {"phase": "PHASE_TYPE_RUNNING", "progress": 30, "name": "n", "file_size": 1000}},
        ],
    )
    repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "n", "magnet": "magnet:?x", "task_id": "T1", "phase": "submitted",
                    "progress": 0.0, "size": 1000, "submitted_at": NOW - 3600,
                    "updated_at": NOW - 3600, "attempts": 1, "error": "",
                }
            },
        },
        ts=NOW - 3600,
    )
    built.run_offload_cycle()
    state = repository.entries[(built.namespace, built.state_key)]["value"]
    item = state["items"][HASH_A]
    # 从 submitted 进入 running 的首个采样: 排队 1 小时不能算下载耗时。
    assert item["phase"] == "running" and item["progress"] == 20.0
    assert item["download_speed"] == 0.0 and item["eta_seconds"] == 0
    # 模拟 100 秒后的第二次采样: 进度 20% -> 30% -> 100 字节/100 秒 = 1 B/s。
    item["updated_at"] = NOW - 100
    repository.set_cache(built.namespace, built.state_key, state, ts=NOW - 100)
    built.run_offload_cycle()
    item = repository.entries[(built.namespace, built.state_key)]["value"]["items"][HASH_A]
    assert item["progress"] == 30.0
    assert item["download_speed"] == 1.0
    assert item["eta_seconds"] == 700


def test_rescue_tasks_ordered_by_submission_and_sanitized() -> None:
    built, _qb, repository, _settings, _opener = service(services={"pikpak_refresh_token": "R"})
    repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "A", "magnet": "magnet:?secret", "task_id": "T1", "phase": "running",
                    "progress": 50.0, "size": 1000, "download_speed": 10.0, "eta_seconds": 50,
                    "submitted_at": 100.0, "updated_at": 150.0, "output_dir": "/secret/path",
                    "error": "magnet:?xt=secret",
                },
                HASH_B: {
                    "name": "B", "magnet": "magnet:?b", "task_id": "T2", "phase": "submitted",
                    "progress": 0.0, "size": 0, "submitted_at": 200.0, "updated_at": 200.0,
                },
                "c" * 40: {
                    "name": "C", "magnet": "magnet:?c", "task_id": "T3", "phase": "submitted",
                    "progress": 0.0, "size": 0, "submitted_at": 50.0, "updated_at": 50.0,
                },
                "d" * 40: {
                    "name": "D", "magnet": "magnet:?d", "task_id": "T4", "phase": "retrieved",
                    "progress": 100.0, "size": 1000, "submitted_at": 10.0, "updated_at": 20.0,
                },
            },
        },
        ts=NOW,
    )
    report = built.rescue_tasks()
    rows = report["items"]
    assert [row["name"] for row in rows] == ["C", "A", "B"]
    positions = {row["name"]: row["queue_position"] for row in rows}
    assert positions == {"C": 1, "A": 0, "B": 2}
    assert report["stalled_hours"] == 360.0
    a_row = next(row for row in rows if row["name"] == "A")
    assert a_row["completed_size"] == 500
    assert a_row["download_speed"] == 10.0 and a_row["eta_seconds"] == 50
    # 普通用户接口不得泄露磁力、本地路径或原始错误。
    assert all("magnet" not in row and "output_dir" not in row and "error" not in row for row in rows)


def test_rescue_tasks_marks_exhausted_retrieval_as_failed() -> None:
    built, _qb, repository, _settings, _opener = service(services={"pikpak_refresh_token": "R"})
    repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "A", "magnet": "magnet:?a", "task_id": "T1", "phase": "complete",
                    "progress": 100.0, "size": 1000, "retrieve": "", "retrieve_failed": True,
                    "submitted_at": 100.0, "updated_at": 200.0,
                }
            },
        },
        ts=NOW,
    )
    rows = built.rescue_tasks()["items"]
    assert len(rows) == 1
    assert rows[0]["phase_label"] == "取回失败，请检查云端文件"
    assert rows[0]["queue_position"] == 0


def test_offload_submits_oldest_stalled_first() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        torrents=[
            torrent(HASH_A, "stalledDL", last_activity=1),
            torrent(HASH_B, "stalledDL", last_activity=100),
        ],
        responses=[refresh_response(), {"task": {"id": "T1"}}, {"task": {"id": "T2"}}],
    )
    result = built.run_offload_cycle()
    assert result["submitted_now"] == 2
    items = repository.entries[(built.namespace, built.state_key)]["value"]["items"]
    assert list(items) == [HASH_A, HASH_B]


def test_retrieval_picks_oldest_submission_first() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[refresh_response()],
    )
    repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "older", "magnet": "magnet:?a", "task_id": "T1", "phase": "complete",
                    "progress": 100.0, "size": 10, "submitted_at": NOW - 1000,
                    "updated_at": NOW - 100, "attempts": 1, "error": "",
                },
                HASH_B: {
                    "name": "newer", "magnet": "magnet:?b", "task_id": "T2", "phase": "complete",
                    "progress": 100.0, "size": 10, "submitted_at": NOW - 500,
                    "updated_at": NOW - 900, "attempts": 1, "error": "",
                },
            },
        },
        ts=NOW,
    )
    built.run_offload_cycle()
    jobs = read_job_rows(built.jobs)
    assert len(jobs) == 1
    job = next(iter(jobs.values()))
    assert job["payload"]["torrent_hash"] == HASH_A


def test_poll_failure_marks_failed_after_cap() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[refresh_response(), http_error(500, {}), http_error(500, {}), http_error(500, {})],
    )
    repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "n",
                    "magnet": "magnet:?x",
                    "task_id": "T1",
                    "phase": "running",
                    "progress": 0.0,
                    "size": 0,
                    "submitted_at": NOW - 600,
                    "updated_at": NOW - 300,
                    "attempts": 1,
                    "error": "",
                }
            },
        },
        ts=NOW,
    )
    first = built.run_offload_cycle()
    second = built.run_offload_cycle()
    third = built.run_offload_cycle()
    items = repository.entries[(built.namespace, "state")]["value"]["items"]
    # 连续轮询失败达到上限后标记 failed, 不再无限重试。
    assert items[HASH_A]["phase"] == "failed"
    assert first["errors"] == 1
    assert second["errors"] == 1
    assert third["status"] == "poll_failed"


def test_submit_failure_retries_then_gives_up() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        torrents=[torrent(HASH_A, "stalledDL", last_activity=1)],
        responses=[
            refresh_response(),
            http_error(500, {}),
            http_error(500, {}),
            http_error(500, {}),
        ],
    )
    first = built.run_offload_cycle()
    items = repository.entries[(built.namespace, "state")]["value"]["items"]
    assert items[HASH_A]["phase"] == "error"
    assert items[HASH_A]["attempts"] == 1
    second = built.run_offload_cycle()
    items = repository.entries[(built.namespace, "state")]["value"]["items"]
    assert items[HASH_A]["attempts"] == 2
    third = built.run_offload_cycle()
    items = repository.entries[(built.namespace, "state")]["value"]["items"]
    assert items[HASH_A]["phase"] == "failed"
    assert first["errors"] == 1
    assert second["submitted_now"] == 0
    assert third["errors"] == 1


def test_disabled_auto_offload_still_polls_tracked_tasks() -> None:
    built, _qb, _repository, _settings, _opener = service(
        services={"pikpak_enabled": False, "pikpak_refresh_token": "R"},
        responses=[refresh_response(), {"task": {"phase": "PHASE_TYPE_RUNNING", "progress": 0.4}}],
    )
    built.repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "n",
                    "magnet": "magnet:?x",
                    "task_id": "T1",
                    "phase": "submitted",
                    "progress": 0.0,
                    "size": 0,
                    "submitted_at": NOW - 600,
                    "updated_at": NOW - 300,
                    "attempts": 1,
                    "error": "",
                }
            },
        },
        ts=NOW,
    )
    result = built.run_offload_cycle()
    assert result["status"] == "monitor_only"


def test_unbound_cycle_reports_unbound() -> None:
    built, *_rest = service(services={"pikpak_enabled": True})
    result = built.run_offload_cycle()
    assert result["status"] == "unbound"


def test_qb_outage_reports_and_skips_submission() -> None:
    built, qb, _repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[],
    )
    qb.items = RuntimeError("qb down")
    result = built.run_offload_cycle()
    assert result["status"] == "qb_unavailable"
    assert result["submitted_now"] == 0


def test_terminal_items_are_pruned_after_retention() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": False, "pikpak_refresh_token": "R"},
        responses=[],
    )
    stale_updated_at = NOW - 31 * 24 * 3600
    repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "old",
                    "magnet": "magnet:?x",
                    "task_id": "T0",
                    "phase": "complete",
                    "progress": 100.0,
                    "size": 0,
                    "submitted_at": stale_updated_at - 10,
                    "updated_at": stale_updated_at,
                    "attempts": 1,
                    "error": "",
                }
            },
        },
        ts=stale_updated_at,
    )
    result = built.run_offload_cycle()
    assert result["tracked"] == 0
    assert repository.entries[(built.namespace, "state")]["value"]["items"] == {}


def test_status_summary_reports_without_leaking_magnet_or_tokens() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R", "pikpak_username": "u@example.com"},
        responses=[refresh_response()],
    )
    repository.set_cache(
        built.namespace,
        built.state_key,
        {
            "version": 1,
            "items": {
                HASH_A: {
                    "name": "Slime E95",
                    "magnet": "magnet:?secret-marker",
                    "task_id": "T1",
                    "phase": "running",
                    "progress": 40.0,
                    "size": 0,
                    "submitted_at": NOW,
                    "updated_at": NOW,
                    "attempts": 1,
                    "error": "",
                }
            },
        },
        ts=NOW,
    )
    summary = built.status_summary()
    assert summary["bound"] is True
    assert summary["enabled"] is True
    assert summary["items"][0]["name"] == "Slime E95"
    dumped = json.dumps(summary)
    assert "magnet" not in dumped
    assert summary.get("refresh_token") is None


def test_worker_runs_offload_under_rate_limited_lease(monkeypatch) -> None:
    events: list[tuple[Any, ...]] = []

    class LeaseRepository:
        def acquire_lease(self, key: str, owner: str, seconds: int) -> bool:
            events.append(("acquire", key, owner, seconds))
            return True

        def release_lease(self, key: str, owner: str) -> None:
            events.append(("release", key, owner))

    class FakePikPak:
        def run_offload_cycle(self) -> dict[str, Any]:
            events.append(("run",))
            return {"status": "idle", "submitted_now": 0, "errors": 0}

    worker = Worker.__new__(Worker)
    worker.last_pikpak_offload = 0.0
    worker.owner = "worker-test"
    worker.runtime = SimpleNamespace(repository=LeaseRepository())
    worker.pikpak = FakePikPak()
    monkeypatch.setattr("ab_monitor.worker.time.time", lambda: 400.0)

    worker.schedule_pikpak_offload()
    worker.schedule_pikpak_offload()

    assert events == [
        ("acquire", "pikpak-offload", "worker-test", 280),
        ("run",),
        ("release", "pikpak-offload", "worker-test"),
    ]


def seed_traffic(built: PikPakService, *, date: str = TODAY, bytes_used: float) -> None:
    built.repository.set_cache(built.namespace, built.traffic_key, {"date": date, "bytes": bytes_used}, ts=NOW)


def complete_item(built: PikPakService, *, extra: dict[str, Any] | None = None) -> None:
    item = {
        "name": "Slime S04E95",
        "magnet": "magnet:?x",
        "task_id": "T1",
        "phase": "complete",
        "progress": 100.0,
        "size": 0,
        "file_id": "DIR1",
        "submitted_at": NOW - 600,
        "updated_at": NOW - 300,
        "attempts": 1,
        "error": "",
    }
    item.update(extra or {})
    built.repository.set_cache(
        built.namespace, built.state_key, {"version": 1, "items": {HASH_A: item}}, ts=NOW - 300
    )


def test_settings_default_traffic_quota_unlimited() -> None:
    built, *_rest = service()
    assert built.settings().daily_traffic_gb == 0.0
    assert built.quota_remaining() is None


def test_quota_blocks_requests_when_exhausted() -> None:
    built, *_rest = service(
        services={"pikpak_daily_traffic_gb": 1, "pikpak_refresh_token": "R"},
        responses=[],
    )
    seed_traffic(built, bytes_used=1024 ** 3)
    try:
        built.bind("u@example.com", "pw")
    except PikPakQuotaExceeded as exc:
        assert "限额" in str(exc)
    else:
        raise AssertionError("quota-exhausted requests must be blocked before any network call")
    assert built.capabilities.configuration is not None


def test_traffic_recorded_after_api_cycle() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        torrents=[torrent(HASH_A, "stalledDL", last_activity=NOW - 25 * 3600)],
        responses=[refresh_response(), {"task": {"id": "T1"}}],
    )
    result = built.run_offload_cycle()
    traffic = repository.entries[(built.namespace, built.traffic_key)]["value"]
    assert traffic["date"] == TODAY
    assert traffic["bytes"] > 0
    assert result["traffic"]["used_bytes"] > 0
    assert result["traffic"]["unlimited"] is True


def test_traffic_resets_next_day() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_daily_traffic_gb": 1, "pikpak_refresh_token": "R"},
        torrents=[torrent(HASH_A, "stalledDL", last_activity=NOW - 25 * 3600)],
        responses=[refresh_response(), {"task": {"id": "T1"}}],
    )
    seed_traffic(built, date="2026-09-30", bytes_used=1024 ** 3)
    result = built.run_offload_cycle()
    # 昨天的用量不计入今天: 配额视为重置, 本轮正常提交。
    assert result["status"] == "active"
    assert result["submitted_now"] == 1
    traffic = repository.entries[(built.namespace, built.traffic_key)]["value"]
    assert traffic["date"] == TODAY


def test_cycle_reports_quota_exhausted_without_submitting() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_daily_traffic_gb": 1, "pikpak_refresh_token": "R"},
        torrents=[torrent(HASH_A, "stalledDL", last_activity=NOW - 25 * 3600)],
        responses=[],
    )
    seed_traffic(built, bytes_used=1024 ** 3)
    result = built.run_offload_cycle()
    assert result["status"] == "quota_exhausted"
    assert result["tracked"] == 0
    assert repository.entries[(built.namespace, built.state_key)]["value"]["items"] == {}


def test_completed_item_gets_retrieval_job_with_dedupe() -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[refresh_response()],
    )
    complete_item(built)
    built.run_offload_cycle()
    jobs = read_job_rows(built.jobs)
    assert len(jobs) == 1
    job = next(iter(jobs.values()))
    assert job["type"] == "pikpak_retrieve"
    assert job["payload"]["torrent_hash"] == HASH_A
    items = repository.entries[(built.namespace, built.state_key)]["value"]["items"]
    assert items[HASH_A]["retrieve"] == "queued"
    built.run_offload_cycle()
    assert len(read_job_rows(built.jobs)) == 1


FOLDER_OBJ = {"id": "DIR1", "kind": "drive#folder", "file_type": "folder", "name": "task"}


@pytest.mark.parametrize("replace_before_intake", [False, True])
def test_run_retrieve_job_downloads_and_marks_retrieved(tmp_path, monkeypatch, replace_before_intake) -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[
            refresh_response(),
            FOLDER_OBJ,
            {"files": [{"id": "F1", "name": "ep01.mkv", "size": "10", "file_type": "file",
                        "web_content_link": "https://cdn.example/f1"}]},
            RawResponse(b"0123456789"),
        ],
        downloader_root=str(tmp_path),
    )
    complete_item(built)
    job = built.submit_retrieve_job(torrent_hash=HASH_A, name="Slime 01", task_id="T1")
    target = tmp_path / "Slime01" / "ep01.mkv"
    if replace_before_intake:
        retrieve = built._retrieve_one_file

        def replace_after_retrieve(*args, **kwargs):
            size = retrieve(*args, **kwargs)
            replacement = tmp_path / "unrelated.mkv"
            replacement.write_bytes(b"other file")
            replacement.replace(target)
            return size

        monkeypatch.setattr(built, "_retrieve_one_file", replace_after_retrieve)
    built.run_retrieve_job(str(job["id"]))
    board = read_job_rows(built.jobs)
    if replace_before_intake:
        assert target.read_bytes() == b"other file"
        assert board[str(job["id"])]["status"] == "failed"
        return
    assert board[str(job["id"])]["status"] == "succeeded"
    assert target.read_bytes() == b"0123456789"
    items = repository.entries[(built.namespace, built.state_key)]["value"]["items"]
    assert items[HASH_A]["phase"] == "retrieved"
    assert items[HASH_A]["output_dir"].endswith("Slime01")
    traffic = repository.entries[(built.namespace, built.traffic_key)]["value"]
    assert traffic["bytes"] >= 10


def test_retrieve_job_handles_single_file_task(tmp_path) -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[
            refresh_response(),
            {"id": "F9", "kind": "drive#file", "file_type": "file", "name": "movie.mkv",
             "size": "6", "web_content_link": "https://cdn.example/movie"},
            RawResponse(b"movie!"),
        ],
        downloader_root=str(tmp_path),
    )
    complete_item(built, extra={"file_id": "F9"})
    job = built.submit_retrieve_job(torrent_hash=HASH_A, name="Movie", task_id="T1")
    built.run_retrieve_job(str(job["id"]))
    board = read_job_rows(built.jobs)
    assert board[str(job["id"])]["status"] == "succeeded"
    assert (tmp_path / "Movie" / "movie.mkv").read_bytes() == b"movie!"
    items = repository.entries[(built.namespace, built.state_key)]["value"]["items"]
    assert items[HASH_A]["phase"] == "retrieved"


def test_retrieve_job_defers_when_quota_insufficient(tmp_path) -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_daily_traffic_gb": 0.0000001, "pikpak_refresh_token": "R"},
        responses=[
            refresh_response(),
            FOLDER_OBJ,
            {"files": [{"id": "F1", "name": "big.mkv", "size": "1000", "file_type": "file",
                        "web_content_link": "https://cdn.example/f1"}]},
        ],
        downloader_root=str(tmp_path),
    )
    complete_item(built)
    job = built.submit_retrieve_job(torrent_hash=HASH_A, name="Slime 01", task_id="T1")
    built.run_retrieve_job(str(job["id"]))
    board = read_job_rows(built.jobs)
    assert board[str(job["id"])]["status"] == "failed"
    assert "明天" in str(board[str(job["id"])]["message"])
    assert not (tmp_path / "pikpak" / "Slime01" / "big.mkv").exists()
    items = repository.entries[(built.namespace, built.state_key)]["value"]["items"]
    assert items[HASH_A]["phase"] == "complete"
    assert items[HASH_A]["retrieve_deferred"] == TODAY
    # 顺延标记让下一轮不再重复提交取回任务, 明天日期变化后自动恢复。
    repository.set_cache(built.namespace, "last", {}, ts=NOW)
    built.run_offload_cycle()
    assert len(read_job_rows(built.jobs)) == 1


def test_retrieve_job_aborts_mid_stream_on_quota(tmp_path) -> None:
    built, _qb, repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_daily_traffic_gb": 0.001, "pikpak_refresh_token": "R"},
        responses=[
            refresh_response(),
            FOLDER_OBJ,
            {"files": [{"id": "F1", "name": "ep.mkv", "size": "1048576", "file_type": "file",
                        "web_content_link": "https://cdn.example/f1"}]},
            RawResponse(b"x" * (3 * 1024 * 1024)),
        ],
        downloader_root=str(tmp_path),
    )
    complete_item(built)
    job = built.submit_retrieve_job(torrent_hash=HASH_A, name="Slime 01", task_id="T1")
    built.run_retrieve_job(str(job["id"]))
    board = read_job_rows(built.jobs)
    assert board[str(job["id"])]["status"] == "failed"
    # 半截文件被清理, 不留下损坏媒体。
    assert not (tmp_path / "pikpak" / "Slime01" / "ep.mkv").exists()
    items = repository.entries[(built.namespace, built.state_key)]["value"]["items"]
    assert items[HASH_A]["phase"] == "complete"
    assert items[HASH_A]["retrieve_deferred"] == TODAY
    traffic = repository.entries[(built.namespace, built.traffic_key)]["value"]
    assert traffic["bytes"] > 0


def test_worker_registers_pikpak_retrieve_handler() -> None:
    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=None, repository=object(), quality_jobs=None, ai_subtitles=None)
    worker.legacy_execution = SimpleNamespace(
        run_subscribe_job=lambda job_id: None, run_upload_finalize_job=lambda job_id: None
    )
    worker.agent = SimpleNamespace(run_job=lambda job_id: None, run_action_job=lambda job_id: None)
    worker.quark = SimpleNamespace(run_fetch_job=lambda job_id: None, run_netdisk_fetch_job=lambda job_id: None)
    worker.pikpak = SimpleNamespace(run_retrieve_job=lambda job_id: None)
    registry = worker._build_execution_registry()
    # 执行策略与处理器一体注册: pikpak_retrieve 必须走线程化派发。
    assert registry.require("pikpak_retrieve").mode == "threaded"
    assert "pikpak_retrieve" in registry.handler_registry().types


def test_worker_triggers_incremental_scan_after_netdisk_fetch(tmp_path) -> None:
    """取回完成必须立刻触发增量扫描: 此前要等 6 小时定时扫描,
    任务「已完成」后片库看不到作品(2026-10-13 生产实锤)。"""
    from job_domain_test_support import build_job_service

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = build_job_service(seed={"job-1": {"id": "job-1", "type": "quark_netdisk_fetch", "status": "succeeded"}})
    worker = Worker.__new__(Worker)
    enqueued: list[list[int]] = []
    library = SimpleNamespace(
        repository=SimpleNamespace(list_roots=lambda enabled_only=True: [
            {"id": 1, "host_path": "/mnt/nas-download/Anime", "enabled": 1, "is_primary": 1},
            {"id": 2, "host_path": "/mnt/library/Bangumi", "enabled": 1, "is_primary": 0},
        ]),
        enqueue_scan=lambda root_ids, full, owner, system_task, **_kw: enqueued.append(list(root_ids)),
    )
    worker.runtime = SimpleNamespace(media_library=library, repository=repository, jobs=jobs.capabilities())
    worker.legacy_execution = SimpleNamespace(
        run_subscribe_job=lambda job_id: None, run_upload_finalize_job=lambda job_id: None
    )
    worker.agent = SimpleNamespace(run_job=lambda job_id: None, run_action_job=lambda job_id: None)
    ran = {"fetch": False}
    worker.quark = SimpleNamespace(
        run_fetch_job=lambda job_id: None,
        run_netdisk_fetch_job=lambda job_id: ran.__setitem__("fetch", True),
    )
    worker.pikpak = SimpleNamespace(run_retrieve_job=lambda job_id: None)
    worker._handle_quark_netdisk_fetch_job("job-1", {})
    assert ran["fetch"] is True
    assert enqueued == [[1, 2]]
    # media_library 缺失(旧运行时)时静默跳过, 不抛错。
    worker.runtime = SimpleNamespace(media_library=None, repository=object())
    worker._handle_pikpak_retrieve_job("job-2", {})


def test_run_retrieve_job_lands_under_fetch_output_root(tmp_path) -> None:
    """PikPak 取回落点必须是媒体根 host_path(fetch_output_root):
    download_root 是下载器视角, AniPlayer 容器未挂载时文件会进容器可写层
    随重建丢失(与网盘取回 108 文件丢失同类)。"""
    media_root = tmp_path / "media-root"
    built, _qb, _repository, _settings, _opener = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[
            refresh_response(),
            FOLDER_OBJ,
            {"files": [{"id": "F1", "name": "ep01.mkv", "size": "10", "file_type": "file",
                        "web_content_link": "https://cdn.example/f1"}]},
            RawResponse(b"0123456789"),
        ],
        downloader_root=str(tmp_path / "downloader-view"),
        fetch_output_root=str(media_root),
    )
    complete_item(built)
    job = built.submit_retrieve_job(torrent_hash=HASH_A, name="Slime 01", task_id="T1")
    built.run_retrieve_job(str(job["id"]))
    board = read_job_rows(built.jobs)
    assert board[str(job["id"])]["status"] == "succeeded"
    landed = media_root / "Slime01" / "ep01.mkv"
    assert landed.read_bytes() == b"0123456789"
    assert not (tmp_path / "downloader-view" / "pikpak").exists()


def test_pikpak_split_job_stores_actual_output_locations(tmp_path):
    names = ("Example Saga - 01.mkv", "Example Saga II - 01.mkv")
    built, _, repository, _, _ = service(
        services={"pikpak_enabled": True, "pikpak_refresh_token": "R"},
        responses=[
            refresh_response(),
            FOLDER_OBJ,
            {"files": [
                {"id": f"F{index}", "name": name, "size": "4", "file_type": "file",
                 "web_content_link": f"https://cdn.example/{index}"}
                for index, name in enumerate(names)
            ]},
            RawResponse(b"data"),
            RawResponse(b"more"),
        ],
        downloader_root=str(tmp_path),
    )
    complete_item(built)
    job = built.submit_retrieve_job(torrent_hash=HASH_A, name="Collection", task_id="T1")
    built.run_retrieve_job(str(job["id"]))
    recorded = read_job_rows(built.jobs)[str(job["id"])]
    assert recorded["status"] == "succeeded"
    actual = [tmp_path / "Example Saga", tmp_path / "Example Saga II"]
    assert recorded["result"]["output_dirs"] == [str(directory) for directory in actual]
    assert all((directory / name).is_file() for directory, name in zip(actual, names, strict=True))
    item = repository.entries[(built.namespace, built.state_key)]["value"]["items"][HASH_A]
    assert item["output_dir"] == str(actual[0])
