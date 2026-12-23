"""Exercise real executors; replace only external network/file operations."""
from __future__ import annotations

import io
import threading
import time
import urllib.error
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from ab_monitor.jobs import (
    BackgroundJobService,
    JobActor,
    JobSubmission,
    LegacyJobExecutionAdapter,
    SqliteJobStore,
)
from ab_monitor.repositories.state import StateRepository
from ab_monitor.runtime.model import _model_execution_scope
from ab_monitor.services.job_dispatch import JobHandlerRegistry, ThreadedJobDispatcher
from ab_monitor.services.media_library import MediaLibraryService
from ab_monitor.services.pikpak import PikPakService
from ab_monitor.services.quark import QuarkCliService
from capability_test_support import inject_media_test_ports
from job_domain_test_support import inject_agent_tool_ports, inject_netdisk_test_ports, seed_job_store
from legacy_test_support import load_legacy_module
from runtime_test_support import graph_for, install_catalog_transport, install_metadata_transport

ROOT = Path(__file__).resolve().parents[1]
ACTOR = JobActor(user_id="owner")


def setup_jobs(tmp_path: Path) -> tuple[BackgroundJobService, StateRepository]:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    from job_domain_test_support import register_job_store
    store = SqliteJobStore(repository, tmp_path / "jobs.lock")
    return register_job_store(BackgroundJobService(store), store), repository


def submit(jobs: BackgroundJobService, kind: str, **extra: Any) -> str:
    return jobs.submit(JobSubmission(job_type=kind, title="synthetic", actor=ACTOR,
                                    payload={"dry_run": True, "title": "test", "folder": "/test"}, extra=extra)).job["id"]


@pytest.mark.parametrize("method", ["run_series_review_job", "run_scan_job"])
def test_media_executor_never_claims_another_task_type(tmp_path: Path, method: str) -> None:
    jobs, _repo = setup_jobs(tmp_path)
    identifier = submit(jobs, "subscribe", root_ids=[], series_pair={"key": "wrong-type"})
    media = MediaLibraryService.__new__(MediaLibraryService)
    media._jobs = jobs.capabilities().media
    media.runtime = inject_media_test_ports(SimpleNamespace(jobs=jobs.capabilities()))
    getattr(media, method)(identifier)
    assert jobs.get(identifier)["status"] == "queued"
    assert not jobs.get(identifier).get("exec_token")


@pytest.mark.parametrize("kind", ["subscribe", "upload_finalize"])
@pytest.mark.parametrize("already_claimed", [False, True])
def test_legacy_execution_never_runs_without_winning_claim(tmp_path: Path, kind: str, already_claimed: bool) -> None:
    jobs, _repo = setup_jobs(tmp_path)
    job_id = submit(jobs, kind)
    legacy = load_legacy_module(ROOT / "ab_bangumi_monitor.py")

    class ExecutionMonitor(legacy.Monitor):
        pass

    monitor = ExecutionMonitor.__new__(ExecutionMonitor)
    monitor.background_jobs = jobs
    calls: list[str] = []
    monitor.subscribe_mikan_payload = lambda payload, **kwargs: calls.append("subscribe") or {"message": "ok"}
    monitor.finalize_uploaded_qb_media = lambda *args, **kwargs: calls.append("upload_finalize") or []
    monitor.start_background_refresh = lambda **kwargs: None
    monitor.record_user_mikan_follow = lambda *args, **kwargs: None
    monitor.summarize_background_job_error = lambda *args: {"summary": "error"}
    monitor.remove_user_mikan_follow_if_job = lambda *args: None
    if already_claimed:
        assert jobs.claim(job_id, kind).ok
    adapter = LegacyJobExecutionAdapter(monitor)
    method = adapter.run_subscribe_job if kind == "subscribe" else adapter.run_upload_finalize_job
    method(job_id)
    method(job_id)
    assert calls == ([] if already_claimed else [kind])
    assert jobs.get(job_id)["status"] == ("running" if already_claimed else "succeeded")


def test_quark_cancel_stops_before_second_real_downloader_step(tmp_path: Path) -> None:
    jobs, _repo = setup_jobs(tmp_path)
    job_id = submit(jobs, "quark_netdisk_fetch")
    runtime = SimpleNamespace(jobs=jobs.capabilities(), monitor=SimpleNamespace(default_downloader_path=lambda: str(tmp_path)),
                              repository=None, legacy=SimpleNamespace(ab_safe_path_segment=lambda value: value))
    from ab_monitor.capabilities.netdisk import QuarkCapabilities
    runtime.quark = QuarkCapabilities(SimpleNamespace(private_payload=lambda: {}, patch_services=lambda _value: None),
                                      lambda: "", lambda value: value, lambda: str(tmp_path))
    quark = QuarkCliService(runtime)
    quark._webdav_collect_videos = lambda folder, **kwargs: [
        {"filename": "one.mp4", "remote": "/one.mp4", "size": 0},
        {"filename": "two.mp4", "remote": "/two.mp4", "size": 0},
    ]
    downloads: list[str] = []

    def download(remote: str, directory: str, **kwargs: Any) -> str:
        downloads.append(remote)
        jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        return str(Path(directory) / remote.rsplit("/", 1)[-1])

    quark._webdav_download = download
    quark.run_netdisk_fetch_job(job_id)
    assert downloads == ["/one.mp4"]
    assert jobs.get(job_id)["status"] == "canceled"


def test_pikpak_cancel_stops_before_second_file(tmp_path: Path) -> None:
    jobs, _repo = setup_jobs(tmp_path)
    job_id = submit(jobs, "pikpak_retrieve")
    runtime = SimpleNamespace(jobs=jobs.capabilities(), monitor=SimpleNamespace(default_downloader_path=lambda: str(tmp_path)),
                              repository=None, legacy=SimpleNamespace(ab_safe_path_segment=lambda value: value))
    pikpak = PikPakService(inject_netdisk_test_ports(runtime))
    pikpak._load_state = lambda: {"items": {"": {"file_id": "folder"}}}
    pikpak._collect_task_files = lambda folder, **kwargs: [{"name": "one.mp4"}, {"name": "two.mp4"}]
    pikpak._record_traffic = lambda *args, **kwargs: None
    pikpak._update_item = lambda *args, **kwargs: None
    files: list[str] = []

    def retrieve(row: dict[str, Any], directory: Path, **kwargs: Any) -> None:
        files.append(row["name"])
        jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)

    pikpak._retrieve_one_file = retrieve
    pikpak.run_retrieve_job(job_id)
    assert files == ["one.mp4"]
    assert jobs.get(job_id)["status"] == "canceled"


@pytest.mark.parametrize("stage", ["captcha", "refresh"])
@pytest.mark.parametrize("stop_kind", ["cancel", "recover"])
def test_pikpak_internal_auth_retry_stops_after_execution_revoked(
    tmp_path: Path, stage: str, stop_kind: str,
) -> None:
    jobs, repository = setup_jobs(tmp_path)
    identifier = jobs.submit(JobSubmission(
        job_type="pikpak_retrieve", title="synthetic", actor=ACTOR,
        payload={"task_id": "synthetic-task"},
    )).job["id"]
    configuration = SimpleNamespace(
        private_payload=lambda: {"services": {"pikpak_device_id": "test-device",
            "pikpak_username": "synthetic", "pikpak_password": "synthetic",
            "pikpak_refresh_token": "synthetic"}},
        patch_services=lambda values: pytest.fail("stopped executor changed settings"),
    )
    runtime = inject_netdisk_test_ports(SimpleNamespace(
        jobs=jobs.capabilities(), repository=repository,
        monitor=SimpleNamespace(app_settings=configuration),
    ))
    calls: list[str] = []

    def transport(request: Any, timeout: float) -> Any:
        calls.append(request.full_url)
        if len(calls) == 1:
            if stop_kind == "cancel":
                jobs.job_action({"job_id": identifier, "action": "cancel"}, ACTOR)
            else:
                jobs.recover_after_restart(requeue=True)
            code = 429 if stage == "captcha" else 401
            raise urllib.error.HTTPError(request.full_url, code, "synthetic", {},
                io.BytesIO(b'{"error_description":"captcha required"}'))
        raise AssertionError("stopped executor opened another auth request")

    runtime.pikpak = replace(runtime.pikpak, configuration=configuration,
                            proxy_ready=lambda: True, open_response=transport)
    service = PikPakService(runtime)
    service._load_state = lambda: {"items": {}}
    if stage == "captcha":
        service._access_token = "synthetic"
        service._access_token_expires = time.time() + 3600
    service.run_retrieve_job(identifier)
    assert len(calls) == 1
    assert jobs.get(identifier)["status"] == ("canceled" if stop_kind == "cancel" else "queued")


def test_lease_loss_revokes_claim_and_stops_business_steps(tmp_path: Path) -> None:
    jobs, _repo = setup_jobs(tmp_path)
    job_id = submit(jobs, "quark_netdisk_fetch")
    lost = threading.Event()
    done = threading.Event()
    effects: list[str] = []
    tokens: list[str] = []

    class LeaseBoundary:
        count = 0

        def acquire_lease(self, *_args: Any) -> bool:
            self.count += 1
            if self.count == 1:
                return True
            lost.set()
            return False

        def release_lease(self, *_args: Any) -> None:
            pass

    dispatcher = ThreadedJobDispatcher(LeaseBoundary(), "worker", keepalive_seconds=0.01)
    registry = JobHandlerRegistry()

    def handle(identifier: str, _job: dict[str, Any]) -> None:
        try:
            claim = jobs.claim(identifier)
            tokens.append(claim.token)
            context = jobs.execution_context(identifier, claim.token)
            assert lost.wait(2)
            deadline = time.monotonic() + 0.5
            while jobs.execution_state(identifier, claim.token) == "active" and time.monotonic() < deadline:
                time.sleep(0.005)
            try:
                context.checkpoint()
            except InterruptedError:
                return
            effects.append("after-lease-loss")
            jobs.complete(identifier, token=claim.token)
        finally:
            done.set()

    registry.register("quark_netdisk_fetch", handle)
    assert dispatcher.dispatch(registry, jobs.get(job_id))
    assert done.wait(3)
    dispatcher.join_idle(2)
    assert effects == []
    assert not jobs.complete(job_id, token=tokens[0]).ok
    assert jobs.recover_stale()["recovered"] == 1


def test_old_series_llm_cannot_persist_a_decision_or_complete_new_executor(tmp_path: Path) -> None:
    jobs, repository = setup_jobs(tmp_path)
    job_id = submit(jobs, "series_review", series_pair={"key": "pair", "left_title": "A", "right_title": "B"})
    entered = threading.Event()
    release = threading.Event()
    media = MediaLibraryService.__new__(MediaLibraryService)
    media._jobs = jobs.capabilities().media
    media.repository = SimpleNamespace(state=repository)
    media.runtime = inject_media_test_ports(SimpleNamespace(jobs=jobs.capabilities(), monitor=SimpleNamespace(ai_client=lambda: SimpleNamespace(available=lambda: True)),
                                    legacy=SimpleNamespace(now_iso=lambda: "2026-10-01T00:00:00")))

    def decision(_pair: dict[str, Any]) -> bool:
        entered.set()
        assert release.wait(3)
        return True

    media._llm_same_series = decision
    # The actual series handler derives the job id from the pair key.
    row = jobs.get(job_id)
    seed_job_store(jobs, {"series-review-pair": {**row, "id": "series-review-pair"}})
    job_id = "series-review-pair"
    thread = threading.Thread(target=media.run_series_review_job, args=(job_id,))
    thread.start()
    try:
        assert entered.wait(2)
        jobs.recover_after_restart(requeue=True)
        current = jobs.claim(job_id)
    finally:
        release.set()
        thread.join(3)
    assert not thread.is_alive()
    assert repository.get_cache_entry("series_franchise", "pair") is None
    row = jobs.get(job_id)
    assert row["status"] == "running" and row["exec_token"] == current.token


def test_media_scan_acknowledges_current_cancel_token(tmp_path: Path) -> None:
    from ab_monitor.repositories.media import MediaRepository

    jobs, repository = setup_jobs(tmp_path)
    job_id = submit(jobs, "media_scan", root_ids=[1], full=False)
    media = MediaLibraryService.__new__(MediaLibraryService)
    media._jobs = jobs.capabilities().media
    media.repository = MediaRepository(repository)
    root_path = tmp_path / "library"
    root_path.mkdir()
    media.repository.migrate_legacy_root(str(root_path), "/downloads")
    media.runtime = inject_media_test_ports(SimpleNamespace(jobs=jobs.capabilities()))

    def scan(_root_id: int, **_kwargs: Any) -> dict[str, int]:
        jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        raise InterruptedError("canceled")

    media.scan_root = scan
    media.run_scan_job(job_id)
    assert jobs.get(job_id)["status"] == "canceled"


def test_quark_share_cancel_stops_before_second_file(tmp_path: Path) -> None:
    jobs, _repo = setup_jobs(tmp_path)
    job_id = submit(jobs, "quark_fetch")
    runtime = SimpleNamespace(jobs=jobs.capabilities(), monitor=SimpleNamespace(default_downloader_path=lambda: str(tmp_path)),
                              repository=None, legacy=SimpleNamespace(ab_safe_path_segment=lambda value: value))
    from ab_monitor.capabilities.netdisk import QuarkCapabilities
    runtime.quark = QuarkCapabilities(SimpleNamespace(private_payload=lambda: {}, patch_services=lambda _value: None),
                                      lambda: "", lambda value: value, lambda: str(tmp_path))
    quark = QuarkCliService(runtime)
    quark._saved_dir = lambda url, **kwargs: {"fid": "saved", "name": "saved"}
    quark._webdav_ready = lambda: True
    quark._webdav_find_dir = lambda path: "/saved"
    quark._webdav_collect_videos = lambda path, **kwargs: [{"remote": "/one.mp4"}, {"remote": "/two.mp4"}]
    downloads: list[str] = []

    def download(remote: str, directory: str, **kwargs: Any) -> str:
        downloads.append(remote)
        jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        return str(Path(directory) / remote.rsplit("/", 1)[-1])

    quark._webdav_download = download
    quark.run_fetch_job(job_id)
    assert downloads == ["/one.mp4"]
    assert jobs.get(job_id)["status"] == "canceled"


def test_duplicate_dispatch_does_not_release_live_lease(tmp_path: Path) -> None:
    jobs, repository = setup_jobs(tmp_path)
    job_id = submit(jobs, "subscribe")
    entered, release = threading.Event(), threading.Event()
    registry = JobHandlerRegistry()
    registry.register("subscribe", lambda *args: entered.set() or release.wait(3))
    dispatcher = ThreadedJobDispatcher(repository, "first", keepalive_seconds=60)
    try:
        assert dispatcher.dispatch(registry, jobs.get(job_id))
        assert entered.wait(2)
        assert not dispatcher.dispatch(registry, jobs.get(job_id))
        assert not repository.acquire_lease(f"job-run:{job_id}", "second", 120)
    finally:
        release.set()
        dispatcher.join_idle(3)


@pytest.mark.parametrize("event", ["recover", "lease-failure"])
def test_agent_context_rejects_lost_execution(tmp_path: Path, event: str) -> None:
    from ab_monitor.agents.context import AgentRunContext
    from ab_monitor.jobs.execution import ExecutionLost

    jobs, _repo = setup_jobs(tmp_path)
    job_id = submit(jobs, "agent_search")
    claim = jobs.claim(job_id)
    context = AgentRunContext(runtime=SimpleNamespace(jobs=jobs.capabilities()),
                              repository=SimpleNamespace(acquire_lease=lambda *args: False),
                              run_id="run", job_id=job_id, lease_owner="owner", steps=[], token=claim.token)
    if event == "recover":
        jobs.recover_after_restart(requeue=True)
        jobs.claim(job_id)
        with pytest.raises(ExecutionLost):
            context.cancel_requested()
    else:
        with pytest.raises(ExecutionLost):
            context.renew_lease()
        assert not jobs.complete(job_id, token=claim.token).ok
        assert jobs.recover_stale()["recovered"] == 1


@pytest.mark.parametrize("kind", ["quark", "pikpak"])
def test_transfer_checks_cancel_before_more_reads_and_keeps_partial_file(tmp_path: Path, kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.jobs.execution import check_stop

    stopped = threading.Event()
    reads: list[int] = []

    class Response:
        def __enter__(self) -> Response:
            return self
        def __exit__(self, *args: Any) -> None:
            pass
        def read(self, size: int) -> bytes:
            reads.append(size)
            stopped.set()
            return b"chunk"

    target = tmp_path / "one.mp4"
    if kind == "quark":
        from ab_monitor.capabilities.netdisk import QuarkCapabilities
        capabilities = QuarkCapabilities(SimpleNamespace(private_payload=lambda: {}, patch_services=lambda _value: None),
                                         lambda: "", lambda value: value, lambda: str(tmp_path))
        quark = QuarkCliService(SimpleNamespace(quark=capabilities, repository=None))
        quark.settings = lambda: SimpleNamespace(webdav_base="http://example.invalid", webdav_user="", webdav_password="")
        monkeypatch.setattr("urllib.request.build_opener", lambda *args: SimpleNamespace(open=lambda *args, **kwargs: Response()))
        def transfer() -> Any:
            return quark._webdav_download("/one.mp4", str(tmp_path), stop=stopped)
    else:
        pikpak = PikPakService(inject_netdisk_test_ports(SimpleNamespace(monitor=object(), repository=None)))
        pikpak.quota_remaining = lambda: None
        pikpak._user_agent = lambda: "test"
        pikpak._open = lambda *args: Response()
        pikpak._record_traffic = lambda *args, **kwargs: None
        pikpak._quota_limit_bytes = lambda: 0
        def transfer() -> Any:
            return pikpak._download_to_file("http://example.invalid/one.mp4", target, stop=stopped)
    with pytest.raises(InterruptedError):
        transfer()
    assert len(reads) == 1
    # Only the fetcher's hidden stage can contain an interrupted transfer.
    (partial,) = tmp_path.glob(".aniplayer-fetch-*.part")
    assert not target.exists()
    partial.write_bytes(b"preserved partial")
    with pytest.raises(InterruptedError):
        transfer()
    assert partial.read_bytes() == b"preserved partial"
    with pytest.raises(InterruptedError):
        check_stop(stopped)


@pytest.mark.parametrize("event", ["cancel", "recover"])
def test_agent_download_stops_after_discovery_loses_execution(tmp_path: Path, event: str) -> None:
    from ab_monitor.services.agent import AgentService

    jobs, repository = setup_jobs(tmp_path)
    job_id = jobs.submit(JobSubmission(job_type="agent_download", title="test", actor=ACTOR,
                                       payload={"proposal_id": "proposal"})).job["id"]
    proposal = {"id": "proposal", "type": "agent_source_discovery", "title": "test", "owner_id": "owner"}
    writes: list[Any] = []
    submissions: list[Any] = []
    monitor = SimpleNamespace(cache=SimpleNamespace(get=lambda *args: dict(proposal), set=lambda *args: writes.append(args)),
                              qb=SimpleNamespace(add_url=lambda *args: submissions.append(args)),
                              default_downloader_path=lambda: str(tmp_path))
    runtime = SimpleNamespace(jobs=jobs.capabilities(), repository=repository, monitor=monitor,
                              legacy=SimpleNamespace(ab_safe_path_segment=lambda value: value))
    agent = AgentService(inject_agent_tool_ports(inject_netdisk_test_ports(runtime)))
    agent._duplicate_download_guard = lambda title: None
    current: list[str] = []

    def discover(*args: Any, **kwargs: Any) -> dict[str, Any]:
        if event == "cancel":
            jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        else:
            jobs.recover_after_restart(requeue=True)
            current.append(jobs.claim(job_id).token)
        return {"sources": [{"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "1" * 40}], "_audit": []}

    agent._discover_sources = discover
    agent.run_action_job(job_id)
    assert submissions == []
    assert writes == []
    row = jobs.get(job_id)
    assert row["status"] == ("canceled" if event == "cancel" else "running")
    if current:
        assert row["exec_token"] == current[0]


def test_old_agent_model_result_cannot_write_run_or_conversation_after_reclaim(tmp_path: Path) -> None:
    from ab_monitor.services.agent import AgentService

    jobs, repository = setup_jobs(tmp_path)
    thread_row = repository.create_agent_thread("owner", "test")
    run, _created = repository.create_agent_run(thread_row["id"], "owner", "test", "once")
    job_id = jobs.submit(JobSubmission(job_type="agent_search", title="test", actor=ACTOR,
                                      payload={"run_id": run["id"]})).job["id"]
    runtime = SimpleNamespace(
        jobs=jobs.capabilities(),
        repository=repository,
        monitor=SimpleNamespace(
            ai_client=lambda: SimpleNamespace(available=lambda: True),
            status_snapshot=lambda: {},
        ),
    )
    agent = AgentService(inject_agent_tool_ports(inject_netdisk_test_ports(runtime)))
    entered, release = threading.Event(), threading.Event()
    failures: list[BaseException] = []

    def research(*args: Any, **kwargs: Any) -> dict[str, Any]:
        entered.set()
        assert release.wait(3)
        return {"answer": "old answer", "items": []}

    agent._agentic_research = research  # type: ignore[method-assign]

    def execute() -> None:
        try:
            agent.run_job(job_id)
        except BaseException as exc:
            failures.append(exc)

    executor = threading.Thread(target=execute)
    executor.start()
    try:
        assert entered.wait(2)
        before = repository.get_agent_run(run["id"])
        jobs.recover_after_restart(requeue=True)
        current = jobs.claim(job_id)
    finally:
        release.set()
        executor.join(3)
    assert not executor.is_alive()
    assert failures == []
    assert repository.list_agent_messages(thread_row["id"], "owner") == []
    assert repository.get_agent_run(run["id"]) == before
    assert jobs.get(job_id)["status"] == "running"
    assert jobs.get(job_id)["exec_token"] == current.token


def real_subscription_monitor(jobs: BackgroundJobService) -> Any:
    legacy = load_legacy_module(ROOT / "ab_bangumi_monitor.py")
    class Monitor(legacy.Monitor):
        pass
    monitor = Monitor.__new__(Monitor)
    monitor.background_jobs = jobs
    group = {"id": 1, "rss_url": "https://example.invalid/rss", "name": "test"}
    monitor.mikan_detail_payload = lambda *args, **kwargs: {"id": 1, "groups": [group], "selected_group": group}
    monitor.follow_requirements_default = lambda: "1080p"
    monitor.default_rss_filters = lambda: []
    monitor.rss_payload_for_group = lambda *args: {"url": group["rss_url"]}
    monitor.ab_api = SimpleNamespace(analyse_rss=lambda rss: {}, rss_item_by_url=lambda url: None)
    monitor.prepare_ab_bangumi_data = lambda *args: {"save_path": "/synthetic"}
    monitor.initial_sources_for_group = lambda *args, **kwargs: ([], {})
    monitor.public_download_plan = lambda *args: []
    monitor.record_user_mikan_follow = lambda *args, **kwargs: None
    monitor.start_background_refresh = lambda **kwargs: None
    monitor.summarize_background_job_error = lambda *args: {"summary": "error"}
    monitor.remove_user_mikan_follow_if_job = lambda *args: None
    from ab_monitor.subscriptions.service import SubscriptionService
    monitor.subscription_service = SubscriptionService(
        model=lambda: None, prompt=lambda: None,
        downloader_path=lambda: "/synthetic",
        browse=SimpleNamespace(mikan_detail_payload=monitor.mikan_detail_payload),
        selection=SimpleNamespace(follow_requirements_default=monitor.follow_requirements_default,
            default_rss_filters=monitor.default_rss_filters,initial_sources_for_group=monitor.initial_sources_for_group),
        feed=lambda *a, **k: [], waiting=lambda *a, **k: {}, initial_downloads=lambda *a, **k: {},
        refresh=monitor.start_background_refresh, local_submit=lambda rss, data: {})
    monitor.subscription_service.rss_payload_for_group = monitor.rss_payload_for_group
    monitor.subscription_service.prepare_ab_bangumi_data = monitor.prepare_ab_bangumi_data
    monitor.subscription_service.public_download_plan = monitor.public_download_plan
    from ab_monitor.uploads.finalization import UploadFinalizationService
    monitor.upload_finalization = UploadFinalizationService(
        qb=lambda: monitor.qb, monotonic=legacy.time.monotonic,
        execution=legacy._RssFacadeExecution())
    return monitor


@pytest.mark.parametrize("event", ["cancel", "lost"])
def test_subscription_preparation_remains_cancelable_and_stops_before_commit(tmp_path: Path, event: str) -> None:
    jobs, _repo = setup_jobs(tmp_path)
    job_id = jobs.submit(JobSubmission(job_type="subscribe", title="test", actor=ACTOR,
                                       payload={"mikan_bangumi_id": 1, "subgroup_id": 1})).job["id"]
    monitor = real_subscription_monitor(jobs)
    commits: list[str] = []
    monitor.subscription_service.local_submit = lambda rss, data: commits.append("local") or {"status": True}
    observed: list[bool] = []

    def feed(url: str, **kwargs) -> list[dict[str, Any]]:
        observed.append(bool(jobs.get(job_id).get("cancelable", True)))
        if event == "cancel":
            jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        else:
            row = jobs.get(job_id)
            jobs.invalidate_execution(job_id, row["exec_token"])
        return []

    monitor.subscription_service.feed = feed
    LegacyJobExecutionAdapter(monitor).run_subscribe_job(job_id)
    assert observed == [True]
    assert commits == []
    if event == "cancel":
        assert jobs.get(job_id)["status"] == "canceled"
    else:
        assert jobs.get(job_id)["execution_lost"]
        assert jobs.recover_stale()["recovered"] == 1


def test_subscription_rejects_cancel_only_at_real_ab_commit(tmp_path: Path) -> None:
    jobs, _repo = setup_jobs(tmp_path)
    job_id = jobs.submit(JobSubmission(job_type="subscribe", title="test", actor=ACTOR,
                                       payload={"mikan_bangumi_id": 1, "subgroup_id": 1})).job["id"]
    monitor = real_subscription_monitor(jobs)
    observed: list[bool] = []

    def feed(url: str, **kwargs) -> list[dict[str, Any]]:
        observed.append(bool(jobs.get(job_id).get("cancelable", True)))
        return [{"name": "[G] Show - 01 [1080p][CHS]"}]

    monitor.subscription_service.feed = feed

    def commit(rss: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
        assert jobs.get(job_id)["cancelable"] is False
        with pytest.raises(ValueError, match="保存订阅"):
            jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        return {"status": True}

    monitor.ab_api.subscribe = commit
    LegacyJobExecutionAdapter(monitor).run_subscribe_job(job_id)
    assert observed == [True]
    assert jobs.get(job_id)["status"] == "succeeded"


def test_upload_internal_qb_steps_stop_on_execution_revocation(tmp_path: Path) -> None:
    jobs, _repo = setup_jobs(tmp_path)
    hashes = ["1" * 40, "2" * 40]
    job_id = jobs.submit(JobSubmission(job_type="upload_finalize", title="test", actor=ACTOR,
                                       payload={"torrent_hashes": hashes, "save_path": "/synthetic"}, extra={"cancelable": False})).job["id"]
    monitor = real_subscription_monitor(jobs)
    effects: list[str] = []

    def recheck(torrent_hash: str) -> None:
        effects.append(torrent_hash)
        row = jobs.get(job_id)
        jobs.invalidate_execution(job_id, row["exec_token"])

    monitor.qb = SimpleNamespace(
        torrents=lambda: [
            {"hash": value, "save_path": "/synthetic", "added_on": 101, "state": "pausedUP"}
            for value in hashes
        ],
        recheck=recheck,
        pause=lambda value: effects.append("pause"),
    )
    LegacyJobExecutionAdapter(monitor).run_upload_finalize_job(job_id)
    assert effects == [hashes[0]]
    assert jobs.get(job_id)["execution_lost"]
    assert jobs.recover_stale()["recovered"] == 1


def test_agent_discovery_cancel_stops_before_next_source(tmp_path: Path) -> None:
    from ab_monitor.services.agent import AgentService

    jobs, repository = setup_jobs(tmp_path)
    job_id = submit(jobs, "agent_download")
    claim = jobs.claim(job_id)
    service = AgentService(inject_agent_tool_ports(inject_netdisk_test_ports(SimpleNamespace(jobs=jobs.capabilities(), repository=repository, monitor=SimpleNamespace()))))
    service._resource_sites = lambda: ["https://one.invalid", "https://two.invalid"]
    calls: list[str] = []

    def search(site: str, terms: list[str]) -> list[dict[str, str]]:
        calls.append(site)
        jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        return []

    service._search_resource_site = search
    service._generic_source_search = lambda terms: calls.append("generic") or []
    with pytest.raises(InterruptedError):
        service._discover_sources({"title": "test"}, job_id, token=claim.token)
    assert calls == ["https://one.invalid"]


@pytest.mark.parametrize("stop_kind", ["cancel", "recover", "lease"])
def test_agent_parallel_resource_workers_keep_execution_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop_kind: str,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from ab_monitor.jobs.execution import ExecutionScope, dispatch_scope
    from ab_monitor.services import agent as agent_module

    jobs, repository = setup_jobs(tmp_path)
    identifier = submit(jobs, "agent_download")
    scope = ExecutionScope(identifier)
    runtime = inject_agent_tool_ports(inject_netdisk_test_ports(SimpleNamespace(
        jobs=jobs.capabilities(), repository=repository, monitor=SimpleNamespace(),
    )))
    writes: list[str] = []
    runtime.cache = SimpleNamespace(get=lambda *args: None, set=lambda *args: writes.append(args[0]))
    service = agent_module.AgentService(runtime)
    service._resource_sites = lambda: ["https://animetosho.org/", "https://bangumi.moe/"]
    calls: list[str] = []
    def fetch(url: str, **kwargs: Any) -> tuple[str, str, bytes]:
        calls.append(url)
        if len(calls) == 1:
            if stop_kind == "cancel":
                jobs.job_action({"job_id": identifier, "action": "cancel"}, ACTOR)
            elif stop_kind == "recover":
                jobs.recover_after_restart(requeue=True)
            else:
                scope.revoke()
        return url, "application/json", b'[{"title":"synthetic","magnet_url":"magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}]'

    monkeypatch.setattr(agent_module, "_fetch_public_bytes", fetch)
    # One actual worker leaves the second submitted site queued, so the
    # accepted stop must prevent it from opening a new network operation.
    monkeypatch.setattr(agent_module, "ThreadPoolExecutor", lambda **kwargs: ThreadPoolExecutor(max_workers=1))
    with dispatch_scope(scope):
        claim = jobs.claim(identifier)
        context = jobs.execution_context(identifier, claim.token)
        binding = agent_module._SOURCE_CHECK.set(context.checkpoint)
        try:
            with pytest.raises(InterruptedError):
                service.web_resource_search("synthetic")
        finally:
            agent_module._SOURCE_CHECK.reset(binding)
    assert len(calls) == 1
    assert writes == []


@pytest.mark.parametrize("stop_kind", ["during_response", "during_wait"])
def test_agent_model_retry_obeys_execution_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop_kind: str,
) -> None:
    from ab_monitor.services import agent as agent_module

    jobs, repository = setup_jobs(tmp_path)
    identifier = submit(jobs, "agent_search")
    claim = jobs.claim(identifier)
    calls: list[str] = []
    sleeps: list[float] = []

    def cancel() -> None:
        jobs.job_action({"job_id": identifier, "action": "cancel"}, ACTOR)

    def chat_tools(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append("model")
        if stop_kind == "during_response":
            cancel()
        raise TimeoutError("synthetic timeout")

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        cancel()

    runtime = inject_agent_tool_ports(inject_netdisk_test_ports(SimpleNamespace(
        jobs=jobs.capabilities(), repository=repository,
        monitor=SimpleNamespace(ai_client=lambda: SimpleNamespace(chat_tools=chat_tools)),
    )))
    service = agent_module.AgentService(runtime)
    monkeypatch.setattr(agent_module.time, "sleep", sleep)
    binding = agent_module._SOURCE_CHECK.set(jobs.execution_context(identifier, claim.token).checkpoint)
    try:
        with pytest.raises(InterruptedError):
            service._agent_llm_call([], None)
    finally:
        agent_module._SOURCE_CHECK.reset(binding)
    assert calls == ["model"]
    assert not sleeps if stop_kind == "during_response" else sleeps and max(sleeps) <= 0.1


def test_quark_directory_cancellation_stops_before_recursive_request() -> None:
    service = QuarkCliService.__new__(QuarkCliService)
    stopped = threading.Event()
    calls: list[str] = []

    def listing(path: str) -> list[dict[str, Any]]:
        calls.append(path)
        stopped.set()
        return [{"filename": "child", "size": 0, "format_type": ""}]

    service._webdav_list_dir = listing
    with pytest.raises(InterruptedError):
        service._webdav_collect_videos("/root", stop=stopped)
    assert calls == ["/root"]


def test_quark_cli_cancellation_terminates_running_command(tmp_path: Path) -> None:
    import concurrent.futures
    import sys

    script_dir = tmp_path / "scripts"
    script_dir.mkdir()
    started = tmp_path / "started"
    finished = tmp_path / "finished"
    (script_dir / "quark-drive.cjs").write_text(
        "import pathlib,time\n" + f"pathlib.Path({str(started)!r}).touch()\n" + "time.sleep(20)\n" + f"pathlib.Path({str(finished)!r}).touch()\n"
    )
    service = QuarkCliService.__new__(QuarkCliService)
    service.settings = lambda: SimpleNamespace(enabled=True, skill_dir=str(tmp_path), node_path=sys.executable)
    stopped = threading.Event()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service._run_cli, [], timeout_seconds=60, stop=stopped)
        deadline = time.monotonic() + 3
        while not started.exists() and not future.done() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert started.exists()
        stopped.set()
        with pytest.raises(InterruptedError):
            future.result(timeout=3)
    assert not finished.exists()


def test_subscription_wait_queue_enters_commit_phase_before_persist(tmp_path: Path) -> None:
    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.subscriptions.queue import CacheSmartFollowStore, SmartFollowQueueService

    jobs, repository = setup_jobs(tmp_path)
    job_id = submit(jobs, "subscribe")
    claim = jobs.claim(job_id)
    legacy = load_legacy_module(ROOT / "ab_bangumi_monitor.py")
    monitor = legacy.Monitor.__new__(legacy.Monitor)
    observed: list[bool] = []

    class ObservedCache(SqliteCacheAdapter):
        def update(self, namespace, key, mutate):
            observed.append(bool(jobs.get(job_id).get("cancelable", True)))
            return super().update(namespace, key, mutate)

    monitor.follow_queue = SmartFollowQueueService(
        CacheSmartFollowStore(ObservedCache(repository)), subscribe=lambda payload: {},
        requirements=lambda: "", filters=lambda: [], begin_commit=legacy._begin_domain_commit,
        execution=legacy._RssFacadeExecution())
    context = jobs.execution_context(job_id, claim.token)
    with legacy._domain_execution_scope(context.checkpoint, lambda: jobs.enter_uncancelable_phase(job_id, token=claim.token, reason="正在保存待追番记录")):
        result = monitor.waiting_follow_response({"id": 1}, "", [], [], False, "wait")
    assert result["queued"] and observed == [False]
    assert repository.get_cache_entry("smart_follow", "queue")["value"]["1"]["mikan_bangumi_id"] == 1


@pytest.mark.parametrize("entry", ["intent", "json_retry"])
@pytest.mark.parametrize("outcome", ["response", "error", "wait"])
@pytest.mark.parametrize("loss", ["cancel", "recover"])
def test_agent_json_planning_stop_prevents_retry_and_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                         entry: str, outcome: str, loss: str) -> None:
    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.services import agent as agent_module

    jobs, repository = setup_jobs(tmp_path)
    identifier = submit(jobs, "agent_search")
    claim = jobs.claim(identifier)
    calls: list[str] = []
    waits: list[float] = []

    def stop() -> None:
        if loss == "cancel":
            jobs.job_action({"job_id": identifier, "action": "cancel"}, ACTOR)
        else:
            jobs.recover_after_restart(requeue=True)

    def chat_json(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append("model")
        if outcome != "wait":
            stop()
        if outcome != "response":
            raise TimeoutError("synthetic timeout")
        return {"search_terms": ["synthetic"]}

    def wait(seconds: float) -> None:
        waits.append(seconds)
        stop()

    model = SimpleNamespace(available=lambda: True, chat_json=chat_json)
    runtime = inject_agent_tool_ports(inject_netdisk_test_ports(SimpleNamespace(
        jobs=jobs.capabilities(), repository=repository, cache=SqliteCacheAdapter(repository),
        monitor=SimpleNamespace(ai_client=lambda: model))))
    service = agent_module.AgentService(runtime)
    monkeypatch.setattr(agent_module.time, "sleep", wait)
    binding = agent_module._SOURCE_CHECK.set(jobs.execution_context(identifier, claim.token).checkpoint)
    try:
        with pytest.raises(InterruptedError):
            if entry == "intent":
                service._intent("推荐一部测试作品")
            else:
                agent_module._chat_json_with_retry(model, [], max_tokens=500)
    finally:
        agent_module._SOURCE_CHECK.reset(binding)
    assert calls == ["model"]
    assert repository.iter_cache("agent_intent") == []
    assert not waits if outcome != "wait" else waits and max(waits) <= 0.1


@pytest.mark.parametrize("loss", ["cancel", "recover"])
def test_agent_download_retry_wait_stops_promptly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loss: str) -> None:
    from ab_monitor.services import agent as agent_module

    jobs, repository = setup_jobs(tmp_path)
    identifier = jobs.submit(JobSubmission("agent_download", "download", ACTOR,
                                          payload={"proposal_id": "proposal"})).job["id"]
    proposal = {"id": "proposal", "type": "external_qb_download", "title": "test", "owner_id": "owner",
                "source": {"kind": "torrent", "url": "https://example.com/synthetic.torrent"}}
    calls: list[str] = []
    waits: list[float] = []
    writes: list[Any] = []
    monitor = SimpleNamespace(cache=SimpleNamespace(get=lambda *args: dict(proposal), set=lambda *args: writes.append(args)),
                              default_downloader_path=lambda: str(tmp_path))
    runtime = inject_agent_tool_ports(inject_netdisk_test_ports(SimpleNamespace(jobs=jobs.capabilities(), repository=repository,
        monitor=monitor, legacy=SimpleNamespace(ab_safe_path_segment=lambda value: value))))
    service = agent_module.AgentService(runtime)
    service._duplicate_download_guard = lambda title: None

    def fetch(url: str, **kwargs: Any) -> Any:
        calls.append(url)
        raise TimeoutError("synthetic timed out")

    def wait(seconds: float) -> None:
        waits.append(seconds)
        if loss == "cancel":
            jobs.job_action({"job_id": identifier, "action": "cancel"}, ACTOR)
        else:
            jobs.recover_after_restart(requeue=True)

    monkeypatch.setattr(agent_module, "_fetch_public_bytes", fetch)
    monkeypatch.setattr(agent_module.time, "sleep", wait)
    service.run_action_job(identifier)
    assert len(calls) == 1
    assert waits and max(waits) <= 0.1
    assert writes == []
    assert jobs.get(identifier)["status"] == ("canceled" if loss == "cancel" else "queued")


@pytest.mark.parametrize("loss", ["cancel", "recover"])
@pytest.mark.parametrize("outcome", ["response", "error"])
def test_agent_web_model_stop_prevents_cache_and_fallback(tmp_path: Path, loss: str, outcome: str) -> None:
    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.services import agent as agent_module

    jobs, repository = setup_jobs(tmp_path)
    identifier = submit(jobs, "agent_search")
    claim = jobs.claim(identifier)

    def chat_json(*args: Any, **kwargs: Any) -> dict[str, Any]:
        if loss == "cancel":
            jobs.job_action({"job_id": identifier, "action": "cancel"}, ACTOR)
        else:
            jobs.recover_after_restart(requeue=True)
        if outcome == "error":
            raise TimeoutError("synthetic timeout")
        return {"items": []}

    runtime = inject_agent_tool_ports(inject_netdisk_test_ports(SimpleNamespace(jobs=jobs.capabilities(), repository=repository,
        cache=SqliteCacheAdapter(repository), monitor=SimpleNamespace(
            ai_client=lambda: SimpleNamespace(available=lambda: True, chat_json=chat_json)))))
    service = agent_module.AgentService(runtime)
    binding = agent_module._SOURCE_CHECK.set(jobs.execution_context(identifier, claim.token).checkpoint)
    try:
        with pytest.raises(InterruptedError):
            service._model_web_candidates({}, ["synthetic"], "synthetic")
    finally:
        agent_module._SOURCE_CHECK.reset(binding)
    assert repository.iter_cache("agent_web_search") == []


@pytest.mark.parametrize("consumer", ["agent", "media"])
@pytest.mark.parametrize("loss", ["cancel", "recover"])
@pytest.mark.parametrize("mode", ["empty_response", "failover", "stream"])
def test_real_model_internal_retry_and_stream_stop_with_current_execution(tmp_path: Path, mode: str, loss: str,
                                                                        consumer: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import json
    import urllib.error
    from dataclasses import replace

    from ab_monitor.config import AppConfig
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.services.agent import _SOURCE_CHECK
    from ab_monitor.services.media_library import _SCAN_STOP

    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db",
                     upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "app-releases",
                     legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    runtime = build_runtime(config, compatibility=False)
    calls: list[str] = []
    role = runtime.jobs.agent if consumer == "agent" else runtime.jobs.media
    job_type = "agent_search" if consumer == "agent" else "media_scan"
    row = role.submission.submit(JobSubmission(job_type, "model", JobActor("owner"))).job
    claim = role.execution.claim(row["id"])
    context = role.execution.execution_context(row["id"], claim.token)
    def stop() -> None:
        if loss == "cancel":
            runtime.jobs.web.control.job_action({"job_id": row["id"], "action": "cancel"}, JobActor("owner"))
        else:
            role.execution.invalidate_execution(row["id"], claim.token)
            runtime.jobs.maintenance.recover_stale()
            assert role.execution.claim(row["id"]).ok
    class Response(io.BytesIO):
        def read(self, *args: object, **kwargs: object) -> bytes:
            stop()
            return super().read()
        def __iter__(self):
            stop()
            return super().__iter__()
    class Opener:
        def open(self, request: object, **kwargs: object) -> Response:
            calls.append("request")
            if mode == "failover":
                stop()
                raise urllib.error.URLError("synthetic failure")
            if mode == "stream":
                return Response(b'data: {"choices":[{"delta":{"content":"late"}}]}\n\ndata: [DONE]\n')
            return Response(json.dumps({"choices": [{"message": {"content": ""}}]}).encode())
    from ab_monitor.integrations import model_client
    from ab_monitor.runtime import factory as composition

    monkeypatch.setattr(model_client, "build_outbound_opener", lambda *args, **kwargs: Opener())
    monkeypatch.setattr(composition, "build_purpose_opener", lambda *args, **kwargs: Opener())
    settings = runtime.configuration.private_payload()
    settings["ai"] = {"enabled": True, "api_key": "synthetic", "model": "synthetic", "base_url": "https://example.invalid/v1",
                      "fallback_enabled": True, "fallback_api_key": "synthetic", "fallback_model": "backup", "fallback_base_url": "https://backup.invalid/v1"}
    runtime.repository.save_settings(settings)
    binding = _SOURCE_CHECK.set(context.checkpoint) if consumer == "agent" else None
    scan_binding = _SCAN_STOP.set(context) if consumer == "media" else None
    deltas = []
    try:
        model = runtime.research.model()
        with pytest.raises(InterruptedError):
            def operation() -> dict:
                if mode == "stream":
                    return model.chat_tools_stream([], None, on_delta=deltas.append)
                return model.chat_json([])
            if consumer == "media":
                runtime.media_library._scan_external(operation)
            else:
                operation()
        assert calls == ["request"] and deltas == []
    finally:
        if binding is not None:
            _SOURCE_CHECK.reset(binding)
        if scan_binding is not None:
            _SCAN_STOP.reset(scan_binding)
        runtime.close()

@pytest.fixture
def reviewed_runtime(tmp_path: Path):
    from ab_monitor.config import AppConfig
    from ab_monitor.integrations.legacy import build_runtime
    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / 'state.db',
                     upload_dir=tmp_path / 'uploads', app_releases_dir=tmp_path / 'app-releases',
                     legacy_module=ROOT / 'ab_bangumi_monitor.py')
    runtime = build_runtime(config, compatibility=False)
    try:
        yield runtime
    finally:
        runtime.close()
        runtime.repository.engine.dispose()


def test_review_execution_port_hides_whole_task_engine(reviewed_runtime) -> None:
    assert not hasattr(reviewed_runtime.job_execution, 'jobs')
    assert not hasattr(reviewed_runtime.job_execution, '_engine')


def test_review_agent_cancel_finishes_both_records(reviewed_runtime) -> None:
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.services.agent import AgentService
    runtime = reviewed_runtime
    runtime.identity = None
    agent = AgentService(runtime)
    thread = runtime.repository.create_agent_thread('owner', 'test')
    run, _ = runtime.repository.create_agent_run(thread['id'], 'owner', 'test', 'once')
    row = runtime.jobs.agent.submission.submit(JobSubmission('agent_search', 'test', ACTOR, payload={'run_id': run['id']})).job
    runtime.repository.update_agent_run(run['id'], job_id=row['id'])
    def research(*args, **kwargs):
        runtime.jobs.web.control.job_action({'job_id': row['id'], 'action': 'cancel'}, ACTOR)
        raise ExecutionCanceled('synthetic cancellation')
    import dataclasses
    runtime.research = dataclasses.replace(
        runtime.research,
        model=lambda: SimpleNamespace(available=lambda: True),
    )
    agent._agentic_research = research
    agent.run_job(row['id'])
    assert runtime.jobs.agent.queries.get(row['id'])['status'] == 'canceled'
    assert runtime.repository.get_agent_run(run['id'])['status'] == 'canceled'


def test_review_agent_quark_submit_returns_public_job(reviewed_runtime) -> None:
    from ab_monitor.services.agent import AgentService
    runtime = reviewed_runtime
    runtime.configuration.patch_services({'quark_enabled': True})
    result = AgentService(runtime).submit_quark_fetch({'id': 'owner'}, 'https://pan.quark.cn/s/synthetic', 'test')
    assert result['ok'] and result['job']['type'] == 'quark_fetch'
    assert 'payload' not in result['job'] and 'action_key' not in result['job']
    assert len(runtime.jobs.quark.queries.find(lambda row: True)) == 1


@pytest.mark.parametrize('loss', ['cancel', 'recover'])
def test_review_bangumi_late_read_does_not_cache(reviewed_runtime, monkeypatch, loss) -> None:
    from ab_monitor.capabilities.external import external_execution
    runtime = reviewed_runtime
    role = runtime.jobs.media
    row = role.submission.submit(JobSubmission('media_scan', 'test', ACTOR)).job
    claim = role.execution.claim(row['id'])
    context = role.execution.execution_context(row['id'], claim.token)
    class Response(io.BytesIO):
        def read(self, *args):
            if loss == 'cancel':
                runtime.jobs.web.control.job_action({'job_id': row['id'], 'action': 'cancel'}, ACTOR)
            else:
                role.execution.invalidate_execution(row['id'], claim.token)
                runtime.jobs.maintenance.recover_stale()
                assert role.execution.claim(row['id']).ok
            return super().read(*args)
    opener = SimpleNamespace(open=lambda *args, **kwargs: Response(b'{"data":[{"id":42}]}'))
    install_metadata_transport(runtime, opener)
    with pytest.raises(InterruptedError), external_execution(context.checkpoint):
        runtime.media_catalog.bangumi.search_subject('late-read', True)
    assert runtime.repository.get_cache_entry('search', 'late-read') is None


def test_review_quark_late_open_preserves_unowned_partial(reviewed_runtime, tmp_path, monkeypatch) -> None:
    import urllib.request
    runtime = reviewed_runtime
    role = runtime.jobs.quark
    row = role.submission.submit(JobSubmission('quark_netdisk_fetch', 'test', ACTOR)).job
    claim = role.execution.claim(row['id'])
    context = role.execution.execution_context(row['id'], claim.token)
    runtime.configuration.patch_services({'quark_webdav_base': 'https://example.invalid/dav',
                                         'quark_webdav_user': 'synthetic', 'quark_webdav_password': 'synthetic'})
    target = tmp_path / 'one.mp4'
    partial = target.with_suffix('.mp4.part')
    partial.write_bytes(b'preserve existing partial')
    def open_response(*args, **kwargs):
        runtime.jobs.web.control.job_action({'job_id': row['id'], 'action': 'cancel'}, ACTOR)
        return io.BytesIO(b'late bytes')
    monkeypatch.setattr(urllib.request, 'build_opener', lambda *args: SimpleNamespace(open=open_response))
    with pytest.raises(InterruptedError):
        QuarkCliService(runtime)._webdav_download('/one.mp4', str(tmp_path), stop=context)
    assert not target.exists()
    assert partial.read_bytes() == b'preserve existing partial'


def test_review_public_projection_redacts_unicode_download_paths() -> None:
    value = BackgroundJobService.public_projection({'message': '已取回到 /downloads/quark/测试。'}, actor=ACTOR)
    assert '/downloads' not in value['message'] and '测试' not in value['message']

@pytest.mark.parametrize('kind', ['quark', 'pikpak'])
@pytest.mark.parametrize('loss', ['cancel', 'recover'])
def test_review_late_network_open_preserves_partial_media(reviewed_runtime, tmp_path, monkeypatch, kind, loss) -> None:
    import urllib.request
    runtime = reviewed_runtime
    role = runtime.jobs.quark if kind == 'quark' else runtime.jobs.pikpak
    row = role.submission.submit(JobSubmission('quark_netdisk_fetch' if kind == 'quark' else 'pikpak_retrieve', 'test', ACTOR)).job
    claim = role.execution.claim(row['id'])
    context = role.execution.execution_context(row['id'], claim.token)
    target = tmp_path / 'existing.mp4'
    partial = target.with_suffix('.mp4.part')
    partial.write_bytes(b'preserve existing partial')
    def open_response(*args, **kwargs):
        if loss == 'cancel':
            runtime.jobs.web.control.job_action({'job_id': row['id'], 'action': 'cancel'}, ACTOR)
        else:
            role.execution.invalidate_execution(row['id'], claim.token)
            runtime.jobs.maintenance.recover_stale()
            assert role.execution.claim(row['id']).ok
        return io.BytesIO(b'late bytes')
    if kind == 'quark':
        runtime.configuration.patch_services({'quark_webdav_base': 'https://example.invalid/dav'})
        monkeypatch.setattr(urllib.request, 'build_opener', lambda *args: SimpleNamespace(open=open_response))
        def operation():
            return QuarkCliService(runtime)._webdav_download('/existing.mp4', str(tmp_path), stop=context)
    else:
        service = PikPakService(runtime)
        monkeypatch.setattr(service, '_open', open_response)
        monkeypatch.setattr(service, 'quota_remaining', lambda: None)
        def operation():
            return service._download_to_file('https://example.invalid/file', target, stop=context)
    with pytest.raises(InterruptedError):
        operation()
    assert not target.exists()
    assert partial.read_bytes() == b'preserve existing partial'

@pytest.mark.parametrize('loss', ['cancel', 'recover'])
def test_review_metadata_commit_fences_stop_between_check_and_write(reviewed_runtime, loss) -> None:
    from ab_monitor.capabilities.external import external_execution
    runtime = reviewed_runtime
    role = runtime.jobs.media
    row = role.submission.submit(JobSubmission('media_scan', 'test', ACTOR)).job
    claim = role.execution.claim(row['id'])
    context = role.execution.execution_context(row['id'], claim.token)
    runtime.repository.set_cache('search', 'race', {'generation': 'newer'})
    def interleaved_commit(callback):
        if loss == 'cancel':
            runtime.jobs.web.control.job_action({'job_id': row['id'], 'action': 'cancel'}, ACTOR)
        else:
            role.execution.invalidate_execution(row['id'], claim.token)
            runtime.jobs.maintenance.recover_stale()
            assert role.execution.claim(row['id']).ok
        return context.commit(callback)
    with pytest.raises(InterruptedError), external_execution(context.checkpoint, interleaved_commit):
        runtime.cache.set('search', 'race', {'generation': 'late'})
    assert runtime.repository.get_cache_entry('search', 'race')['value'] == {'generation': 'newer'}


def test_review_real_quark_tool_reports_success_and_reuses_queued_task(reviewed_runtime) -> None:
    from ab_monitor.agents.builtin_tools import QuarkFetchDownloadTool
    from ab_monitor.agents.contracts import AgentToolContext
    from ab_monitor.services.agent import AgentService
    runtime = reviewed_runtime
    runtime.configuration.patch_services({'quark_enabled': True})
    service = AgentService(runtime)
    tool = QuarkFetchDownloadTool(clean_text=lambda value, limit: str(value or '')[:limit])
    context = AgentToolContext(runtime=runtime, service=service, seen={}, user_id='owner')
    first = tool.execute({'url': 'https://pan.quark.cn/s/synthetic', 'title': 'test'}, context)
    second = tool.execute({'url': 'https://pan.quark.cn/s/synthetic', 'title': 'test'}, context)
    assert first['ok'] and second['ok'] and first['job_id'] == second['job_id']
    assert len(runtime.jobs.quark.queries.find(lambda row: True)) == 1

@pytest.mark.parametrize('loss', ['cancel', 'recover'])
def test_review_real_subscription_mikan_stops_before_cache_and_prefetch(reviewed_runtime, tmp_path, monkeypatch, loss) -> None:
    runtime = reviewed_runtime
    graph_for(runtime).settings.ab_db = tmp_path / 'absent-ab.db'
    after_stop = []
    monkeypatch.setattr(runtime.subscription_browse, 'start_mikan_items_prefetch', lambda *args, **kwargs: after_stop.append('prefetch'))
    role = runtime.jobs.legacy
    row = role.submission.submit(JobSubmission('subscribe', 'test', ACTOR,
        payload={'mikan_bangumi_id': 42, 'dry_run': True, 'auto_select': True})).job
    class Response(io.BytesIO):
        def read(self, *args):
            if loss == 'cancel':
                runtime.jobs.web.control.job_action({'job_id': row['id'], 'action': 'cancel'}, ACTOR)
            else:
                token = role.queries.get(row['id'])['exec_token']
                role.execution.invalidate_execution(row['id'], token)
                runtime.jobs.maintenance.recover_stale()
                assert role.execution.claim(row['id']).ok
            return super().read(*args)
    install_catalog_transport(runtime, SimpleNamespace(open=lambda *args, **kwargs: Response(b'<p class="bangumi-title">late</p>')))
    runtime.job_execution.run_subscribe_job(row['id'])
    assert runtime.repository.get_cache_entry('mikan_detail', '42') is None
    assert after_stop == []
    assert role.queries.get(row['id'])['status'] == ('canceled' if loss == 'cancel' else 'running')

@pytest.mark.parametrize('operation', ['feed', 'torrent', 'cover'])
def test_review_legacy_read_clients_stop_before_retry_or_file_cache(reviewed_runtime, tmp_path, monkeypatch, operation) -> None:
    from ab_monitor.capabilities.external import external_execution
    runtime = reviewed_runtime
    role = runtime.jobs.legacy
    row = role.submission.submit(JobSubmission('subscribe', 'test', ACTOR)).job
    claim = role.execution.claim(row['id'])
    context = role.execution.execution_context(row['id'], claim.token)
    calls = []
    class Response(io.BytesIO):
        headers: ClassVar[dict[str, str]] = {'Content-Type': 'image/png'}
        def read(self, *args):
            runtime.jobs.web.control.job_action({'job_id': row['id'], 'action': 'cancel'}, ACTOR)
            return super().read(*args)
    def open_response(*args, **kwargs):
        calls.append('request')
        return Response(b'<rss><channel/></rss>')
    def open_public(*args, **kwargs):
        # SEC-P1-1(2026-11-05) 后 rss 链路统一走钉扎传输入口 open_public;
        # 测试桩与生产同形, 计数语义不变(仍记一次 request)。
        return open_response(*args)
    opener = SimpleNamespace(open=open_response, open_public=open_public)
    monkeypatch.setattr(graph_for(runtime).clients.rss, 'opener', opener)
    install_catalog_transport(runtime, opener)
    monkeypatch.setattr(graph_for(runtime).clients.catalog, '_throttle', lambda **kwargs: None)
    with pytest.raises(InterruptedError), external_execution(context.checkpoint, context.commit), _model_execution_scope(context.checkpoint):
        if operation == 'feed':
            graph_for(runtime).clients.rss.feed_items('https://example.invalid/rss', True)
        elif operation == 'torrent':
            graph_for(runtime).clients.rss.fetch_bytes('https://example.invalid/test.torrent')
        else:
            runtime.research.covers.prefetch('https://mikanani.me/test.png')
    assert calls == ['request']
    assert runtime.repository.get_cache_entry('rss', 'https://example.invalid/rss') is None
    assert not any((tmp_path / 'image-cache').rglob('*.png'))

@pytest.mark.parametrize('path', ['/volume1/Anime/测试', '/nas/动漫/测试.mkv', '/downloads/Anime With Spaces/Season 1', r'C:\Users\owner\Anime With Spaces\测试.mkv'])
def test_review_public_projection_redacts_arbitrary_roots_and_spaces(path) -> None:
    value = BackgroundJobService.public_projection({'message': f'已取回到 {path}。'}, actor=ACTOR)
    assert value['message'] == '已取回到 [本地路径]。'


def test_review_path_filter_preserves_public_url() -> None:
    value = BackgroundJobService.public_projection({'message': '详情 https://example.invalid/anime/42。'}, actor=ACTOR)
    assert value['message'] == '详情 https://example.invalid/anime/42。'

@pytest.mark.parametrize('loss', ['cancel', 'recover'])
def test_review_subscription_prefetch_child_keeps_execution_context(reviewed_runtime, tmp_path, monkeypatch, loss) -> None:
    runtime = reviewed_runtime
    graph_for(runtime).settings.ab_db = tmp_path / 'absent-ab.db'
    graph_for(runtime).settings.static_dir = tmp_path / 'static'
    role = runtime.jobs.legacy
    row = role.submission.submit(JobSubmission('subscribe', 'test', ACTOR,
        payload={'mikan_bangumi_id': 42, 'dry_run': True, 'auto_select': True})).job
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    original = graph_for(runtime).clients.catalog.prefetch_cards
    def tracked(*args, **kwargs):
        try:
            return original(*args, **kwargs)
        finally:
            finished.set()
    monkeypatch.setattr(graph_for(runtime).clients.catalog, 'prefetch_cards', tracked)
    monkeypatch.setattr(graph_for(runtime).clients.catalog, '_throttle', lambda **kwargs: None)
    cover = 'https://mikanani.me/synthetic.png'
    class Response(io.BytesIO):
        headers: ClassVar[dict[str, str]] = {'Content-Type': 'image/png'}
        def read(self, *args):
            entered.set()
            assert release.wait(3)
            return super().read(*args)
    def open_response(request, **kwargs):
        if request.full_url == cover:
            return Response(b'synthetic image')
        return io.BytesIO(b'<p class="bangumi-title">test</p><i style="background-image:url(https://mikanani.me/synthetic.png)">')
    install_catalog_transport(runtime, SimpleNamespace(open=open_response))
    def boundary():
        assert entered.wait(3)
        if loss == 'cancel':
            runtime.jobs.web.control.job_action({'job_id': row['id'], 'action': 'cancel'}, ACTOR)
        else:
            token = role.queries.get(row['id'])['exec_token']
            role.execution.invalidate_execution(row['id'], token)
            runtime.jobs.maintenance.recover_stale()
            assert role.execution.claim(row['id']).ok
        release.set()
        assert finished.wait(3)
        return {}
    monkeypatch.setattr(runtime.subscription_selection, 'existing_rss_by_url', boundary)
    try:
        runtime.job_execution.run_subscribe_job(row['id'])
        assert not graph_for(runtime).clients.covers.image_cache_path(cover).exists()
        deadline = time.monotonic() + 1
        while runtime.subscription_browse.prefetching_keys and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not runtime.subscription_browse.prefetching_keys
    finally:
        release.set()
