from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from download_execution_parity_scenarios import HASH, MAGNET, SAVE, SOURCE, TORRENT_BYTES, URL, Inputs, observations
from runtime_test_support import graph_for, jobs_for

ROOT = Path(__file__).resolve().parents[1]


def make(inputs):
    from ab_monitor.downloads.execution import DownloadExecutionService

    return DownloadExecutionService(
        qb=lambda: inputs.qb,
        rss=lambda: inputs.rss,
        read_model=inputs.ab,
        detail=lambda *a, **k: {
            "title": "Show",
            "groups": [{"id": 2, "rss_url": "https://mikanani.me/rss", "name": "Group"}],
        },
        filters=lambda: [],
        history_sources=lambda row: [],
        record_history=lambda *a: None,
        cached_status=lambda: inputs.case.get("cached_status"),
        refresh=inputs.refresh,
        downloader_path=inputs.path,
        clock=inputs.clock,
        execution=inputs,
        begin_commit=inputs.begin,
    )


def old_or_new(inputs):
    try:
        importlib.import_module("ab_monitor.downloads.execution")
    except ModuleNotFoundError:
        import ab_bangumi_monitor as core

        owner = core.Monitor.__new__(core.Monitor)
        (owner.qb, owner.rss, owner.read_model) = (inputs.qb, inputs.rss, inputs.ab)
        owner.catalog_snapshot = SimpleNamespace(latest_status=inputs.case.get("cached_status"))
        owner._load_status_cache = lambda: None
        owner.replacement_history_sources = lambda row: []
        return owner
    return make(inputs)


def test_initial_plan_keeps_decimal_and_normal_identity_separate():
    owner = old_or_new(Inputs())
    result = owner.ensure_initial_downloads([SOURCE, {**SOURCE, "episode": 1.5, "hash": "b" * 40}], SAVE, dry_run=True)
    assert [entry["episode"] for entry in result["submitted"]] == [1, 1.5]
    assert result["deduped_source_count"] == 0


def test_replacement_sources_can_require_tv_kind() -> None:
    """补全自动路径只允许 TV 正片, 不能把同集号的 SP 当成目标。"""
    tv = {**SOURCE, "episode": 4, "episode_kind": "tv", "name": "Show - 04 [1080p]"}
    sp = {**SOURCE, "episode": 4, "episode_kind": "sp", "name": "Show - SP04", "hash": "b" * 40,
          "url": "https://example.test/" + "b" * 40 + ".torrent"}
    owner = make(Inputs({"sources": [sp, tv]}))
    group = {"id": 2, "rss_url": "https://mikanani.me/rss"}

    matched, _ = owner.replacement_sources(
        {"id": 7}, group, [4], [], total_episodes=12, episode_kind="tv"
    )
    assert matched[4]["episode_kind"] == "tv"

    # 未指定 kind 的原 UI 换源行为保持不变。
    unchanged, _ = owner.replacement_sources({"id": 7}, group, [4], [])
    assert unchanged[4]["episode_kind"] == "sp"


def test_cache_lookup_cannot_treat_normal_episode_as_decimal_source():
    cached = {"items": [{"id": 7, "episode_statuses": [{"episode": 1, "retry_source_url": URL}]}]}
    owner = old_or_new(Inputs({"cached_status": cached}))
    assert owner.cached_retry_source(7, 1.5, URL, None) is None


def test_rss_cancellation_cannot_return_cached_success():
    cached = {"items": [{"id": 7, "episode_statuses": [{"episode": 1, "retry_source_url": URL}]}]}
    inputs = Inputs({"cached_status": cached})

    def cancelled(*a, **kw):
        raise InterruptedError("revoked")

    inputs.rss.episode_sources = cancelled
    owner = old_or_new(inputs)
    with pytest.raises(InterruptedError, match="revoked"):
        owner.rss_source_context(7, 1, URL, None)


def test_baseline_result_and_io_transcripts_except_explicit_decimal_fix():
    expected = json.loads((ROOT / "tests/fixtures/download_execution_original.json").read_text())
    actual = observations(make)
    assert len(expected) == 47
    for name, want in expected.items():
        if name.startswith("initial-decimal-"):
            continue
        for record in (want, actual[name]):
            record["trace"] = [row for row in record["trace"] if row[0] not in {"sleep", "begin_phase"}]
        assert actual[name] == want, name


@pytest.mark.parametrize(
    "operation",
    [
        "torrents",
        "add_url",
        "fetch_bytes",
        "add_torrent_bytes",
        "resume",
        "force_start",
        "reannounce",
        "top_priority",
        "delete",
        "episode_sources",
        "feed_items",
    ],
)
@pytest.mark.parametrize("error", [False, True])
def test_late_result_or_error_stops_before_following_side_effects(operation, error):
    inputs = Inputs(
        {
            "torrents": [
                {
                    "hash": HASH,
                    "content_path": SAVE + "/Show.mkv",
                    "save_path": SAVE,
                    "state": "downloading",
                    "size": 100,
                }
            ]
        }
    )
    owner = make(inputs)
    target = inputs.rss if operation in {"fetch_bytes", "episode_sources", "feed_items"} else inputs.qb

    def revoke(*a, **kw):
        inputs.revoked = True
        if error:
            raise OSError("late remote error")
        return [] if operation in {"torrents", "episode_sources", "feed_items"} else b"torrent"

    setattr(target, operation, revoke)
    with pytest.raises(InterruptedError, match="revoked"):
        if operation == "episode_sources":
            owner.rss_source_context(7, 1, URL, None)
        elif operation == "feed_items":
            owner.replacement_sources({"id": 7}, {"rss_url": "https://mikanani.me/rss"}, [1], [])
        elif operation == "fetch_bytes":
            owner.add_download_source_to_qb(source_url=URL, magnet=None, title="Show", info_hash=HASH, save_path=SAVE)
        elif operation == "add_url":
            owner.add_download_source_to_qb(
                source_url=URL, magnet=MAGNET, title="Show", info_hash=HASH, save_path=SAVE
            )
        elif operation == "add_torrent_bytes":
            owner.add_download_source_to_qb(source_url=URL, magnet=None, title="Show", info_hash=HASH, save_path=SAVE)
        elif operation == "top_priority":
            owner.ensure_initial_downloads([SOURCE], SAVE)
        elif operation == "delete":
            inputs.state[0].pop("content_path")
            owner.prepare_existing_qb_retry(HASH, SAVE, before_remove=lambda: None)
        else:
            owner.finalize_qb_download(HASH, SAVE, force_start=True)
    assert not any(row[0] == "refresh" for row in inputs.trace)


def test_missing_files_retry_deletes_task_so_caller_readds_from_source():
    """生产回归: 迁移残留的 missingFiles 任务, 旧逻辑走 set_location+resume 复用分支,
    qB 永远停在 missingFiles 0%——用户点「刷新下载」无效。修复后必须删除任务
    (保留磁盘文件)交由调用方从订阅源重加。"""
    inputs = Inputs({"torrents": [{"hash": HASH, "state": "missingFiles", "content_path": SAVE + "/Show.mkv", "save_path": SAVE, "size": 100}]})
    owner = make(inputs)
    result = owner.prepare_existing_qb_retry(HASH, SAVE, before_remove=lambda: None)
    assert result["found"] is True and result["reused"] is False and result["removed"] is True
    calls = [row[0] for row in inputs.trace]
    assert "delete" in calls and "set_location" not in calls and "resume" not in calls
    delete = next(row for row in inputs.trace if row[0] == "delete")
    assert delete[2] == {"delete_files": False}


def test_errored_file_task_is_deleted_so_caller_readds_from_source():
    """生产回归: qB file_open 失败(断链别名软链)后任务停在 error 0%, 旧逻辑走
    set_location+resume 复用分支并回报「任务状态正常」, 重加又被 qB 判重复——
    卡死任务永远无法恢复。修复后 error 与 missingFiles 同路径删除重建。"""
    inputs = Inputs({"torrents": [{"hash": HASH, "state": "error", "content_path": SAVE + "/Show.mkv", "save_path": SAVE, "size": 100}]})
    owner = make(inputs)
    result = owner.prepare_existing_qb_retry(HASH, SAVE, before_remove=lambda: None)
    assert result["found"] is True and result["reused"] is False and result["removed"] is True
    calls = [row[0] for row in inputs.trace]
    assert "delete" in calls and "set_location" not in calls and "resume" not in calls
    delete = next(row for row in inputs.trace if row[0] == "delete")
    assert delete[2] == {"delete_files": False}


def test_healthy_download_task_resumes_without_relocating():
    inputs = Inputs({"torrents": [{"hash": HASH, "state": "pausedUP", "content_path": SAVE + "/Show.mkv", "save_path": SAVE, "size": 100}]})
    owner = make(inputs)
    result = owner.prepare_existing_qb_retry(HASH, SAVE, before_remove=lambda: None)
    assert result["reused"] is True
    calls = [row[0] for row in inputs.trace]
    assert "set_location" not in calls and "resume" in calls and "force_start" in calls
    assert "delete" not in calls


def test_stuck_metadata_retry_never_readds_or_deletes_files():
    inputs = Inputs({"delete_stuck": True, "torrents": [{"hash": HASH, "state": "metaDL", "save_path": SAVE}]})
    owner = make(inputs)
    with pytest.raises(RuntimeError, match="without adding a duplicate"):
        owner.submit_replacement_source(SOURCE, SAVE, False)
    calls = [row[0] for row in inputs.trace]
    assert "add_url" not in calls and "add_torrent_bytes" not in calls
    delete = next(row for row in inputs.trace if row[0] == "delete")
    assert delete[2] == {"delete_files": False}


def test_decimal_targets_and_replacement_matching_preserve_resource_numbers():
    owner = make(Inputs({"sources": [SOURCE, {**SOURCE, "episode": 1.5, "hash": "b" * 40}]}))
    from ab_monitor.downloads.execution import target_episode_list

    assert target_episode_list([1, "1.5", 1.5, 0, "nan", "inf", True]) == [1, 1.5]
    (matched, _) = owner.replacement_sources({"id": 7}, {"id": 2, "rss_url": "https://mikanani.me/rss"}, [1, 1.5], [])
    assert set(matched) == {1, 1.5}
    assert matched[1.5]["hash"] == "b" * 40


def test_qb_add_rejected_magnet_is_not_reported_as_success():
    inputs = Inputs()
    inputs.qb.add_url = lambda *a, **k: "Fails."
    owner = make(inputs)
    with pytest.raises(ValueError, match="qB 拒绝"):
        owner.add_download_source_to_qb(
            source_url=None, magnet=MAGNET, title="Show", info_hash=HASH, save_path=SAVE
        )


def test_qb_add_rejected_duplicate_at_target_is_idempotent():
    inputs = Inputs({"torrents": [{"hash": HASH, "save_path": SAVE, "state": "downloading"}]})
    inputs.qb.add_url = lambda *a, **k: "Fails."
    owner = make(inputs)
    result = owner.add_download_source_to_qb(
        source_url=None, magnet=MAGNET, title="Show", info_hash=HASH, save_path=SAVE
    )
    assert result["submit_source_type"] == "existing"
    assert result["add_rejected_duplicate"] is True


def test_qb_add_rejected_torrent_is_not_reported_as_success():
    inputs = Inputs()
    inputs.qb.add_torrent_bytes = lambda *a, **k: "Fails."
    owner = make(inputs)
    with pytest.raises(ValueError, match="qB 拒绝"):
        owner.add_download_source_to_qb(
            source_url=URL, magnet=None, title="Show", info_hash=HASH, save_path=SAVE
        )


def test_rejected_replacement_add_never_deletes_old_task():
    inputs = Inputs({"sources": [SOURCE]}, state=[_stalled_old_task("b" * 40)])
    inputs.qb.add_url = lambda *a, **k: "Fails."
    inputs.qb.add_torrent_bytes = lambda *a, **k: "Fails."
    owner = make(inputs)
    with pytest.raises(ValueError, match="qB 拒绝"):
        owner.submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert all(entry[0] != "delete" for entry in inputs.trace)


def test_retry_payload_does_not_truncate_decimal_episode():
    owner = make(Inputs({"sources": [{**SOURCE, "episode": 1.5}]}))
    result = owner.retry_download_payload({"bangumi_id": 7, "episode": 1.5, "source_url": URL, "dry_run": True})
    assert result["episode"] == 1.5 and result["hash"] == HASH
    assert result["dry_run"] is True


def test_download_service_is_independent_of_old_core(tmp_path):
    import os
    import subprocess
    import sys

    script = "import sys\nfrom pathlib import Path\nfrom download_execution_parity_scenarios import Inputs, SOURCE, SAVE\nfrom test_download_execution_domain import make\nowner=make(Inputs())\nassert owner.ensure_initial_downloads([SOURCE],SAVE,dry_run=True)['submitted_count']==1\nassert Path(sys.modules['ab_monitor.downloads.execution'].__file__).resolve()==Path(sys.argv[1]).resolve()\nassert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules\n"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "backend"), str(ROOT / "tests")])}
    result = subprocess.run(
        [sys.executable, "-c", script, str(ROOT / "backend/ab_monitor/downloads/execution.py")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_agent_confirm_passes_decimal_resource_identity_to_actual_download_owner():
    from ab_monitor.agents.actions import AgentActionContext, RetryDownloadAction

    owner = make(Inputs({"sources": [{**SOURCE, "episode": 1.5}]}))

    def retry(*a, **kw):
        return owner.retry_download_from_source(*a, **{**kw, "dry_run": True})

    action = RetryDownloadAction(lambda value, limit: str(value)[:limit])
    context = AgentActionContext(
        runtime=SimpleNamespace(downloads=SimpleNamespace(retry=retry)),
        repository=SimpleNamespace(),
        proposal={"bangumi_id": 7, "episode": 1.5, "retry_source_url": URL},
        user={},
        queue_external_download=lambda *a: {},
    )
    result = action.confirm(context)
    assert result["retry"]["episode"] == 1.5 and result["retry"]["hash"] == HASH


def test_agent_proposals_cannot_bind_decimal_fix_to_normal_source(tmp_path, monkeypatch):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.catalog_snapshot.latest_status = {
            "items": [
                {
                    "id": 7,
                    "title": "Show",
                    "episode_statuses": [
                        {
                            "episode": 1,
                            "status": "missing",
                            "can_retry_download": True,
                            "retry_source_url": "https://example.test/normal.torrent",
                        },
                        {"episode": 1.5, "status": "missing", "can_retry_download": True, "retry_source_url": URL},
                    ],
                }
            ]
        }
        result = {"fixes": [{"bangumi_id": 7, "episode": 1.5, "title": "Show"}]}
        from ab_monitor.services.agent import AgentService

        service = AgentService(runtime)
        assert service._prepare_fix_proposals(result, run_id="test", owner_id="owner") == 1
        stored = runtime.cache.get_any("agent_proposal", result["fixes"][0]["action"]["id"])
        assert stored["episode"] == 1.5 and stored["retry_source_url"] == URL
    finally:
        runtime.close()


@pytest.mark.parametrize(
    "source",
    [
        'monitor.ensure_initial_downloads([],"/downloads")',
        "alias=monitor\nalias.retry_download_payload({})",
        'getattr(monitor,"retry_download_from_source")',
        'from operator import attrgetter\nattrgetter("retry_download_payload")(monitor)',
        "from ab_bangumi_monitor import matching_episode_source",
        "class ModernMonitor(legacy.Monitor):\n def retry_download(self,*args): return {}",
    ],
)
def test_architecture_rejects_modern_download_facade_escape(source):
    import runpy

    gate = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    found = gate["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)
    assert found, source


@pytest.mark.parametrize("point", ["add_url", "fetch_bytes", "delete"])
@pytest.mark.parametrize("outcome", ["return", "error"])
@pytest.mark.parametrize("interruption", ["reclaim", "cancel"])
def test_actual_runtime_network_never_locks_jobs_and_old_executor_stops(
    tmp_path, monkeypatch, point, outcome, interruption
):
    import threading

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    jobs = jobs_for(runtime)
    identifier = jobs.submit(
        JobSubmission(job_type="subscribe", title="Show", actor=JobActor(user_id="owner"), payload={})
    ).job["id"]
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    owner = runtime.download_service
    inputs = Inputs(
        {"becomes_visible": True, "torrents": [{"hash": HASH, "state": "metaDL", "save_path": SAVE}] if point == "delete" else []}
    )
    owner._qb = lambda: inputs.qb
    owner._rss = lambda: inputs.rss
    owner._phase = lambda: None
    entered = threading.Event()
    release = threading.Event()
    errors = []

    def blocked(*a, **kw):
        entered.set()
        assert release.wait(5)
        if outcome == "error":
            raise OSError("late network error")
        return b"torrent" if point == "fetch_bytes" else None

    setattr(inputs.rss if point == "fetch_bytes" else inputs.qb, point, blocked)

    def run():
        try:
            with external_execution(context.checkpoint, context.commit):
                if point == "delete":
                    owner.prepare_existing_qb_retry(HASH, SAVE, before_remove=lambda: None)
                else:
                    owner.add_download_source_to_qb(
                        source_url=URL,
                        magnet=None if point == "fetch_bytes" else MAGNET,
                        title="Show",
                        info_hash=HASH,
                        save_path=SAVE,
                    )
        except InterruptedError as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    observed = []
    query = threading.Thread(target=lambda: observed.append(jobs.get(identifier)))
    try:
        assert entered.wait(3)
        query.start()
        query.join(1)
        assert not query.is_alive(), "network operation held task-store lock"
        assert observed[0]["status"] == "running"
        if interruption == "reclaim":
            jobs.recover_after_restart(requeue=True)
            new = jobs.claim(identifier)
            assert new.ok and new.token != claim.token
        else:
            action = jobs.job_action({"job_id": identifier, "action": "cancel"}, JobActor(user_id="owner"))
            assert action["ok"]
    finally:
        release.set()
        thread.join(5)
        if query.ident:
            query.join(2)
        runtime.close()
    assert not thread.is_alive() and len(errors) == 1
    assert all(row[0] in {"registered_purpose", "torrents"} for row in inputs.trace), (
        "late response must not cause another mutation or fetch"
    )
    assert sum(row[0] == "torrents" for row in inputs.trace) == (2 if point == "delete" else 0)
    if interruption == "reclaim":
        assert jobs.get(identifier)["exec_token"] == new.token
    else:
        assert jobs.get(identifier)["cancel_requested"] is True


def test_actual_runtime_rebuild_updates_fixed_qb_and_rss_ports(tmp_path, monkeypatch):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        owner = runtime.download_service
        assert owner is graph_for(runtime).download_service
        assert runtime.subscription_service.initial_downloads.__self__ is owner
        (old_qb, old_rss) = (owner._qb(), owner._rss())
        runtime.refresh_clients()
        assert owner._qb() is graph_for(runtime).clients.qb and owner._qb() is not old_qb
        assert owner._rss().provider is graph_for(runtime).clients.rss and owner._rss().provider is not old_rss.provider
        inputs = Inputs({"sources": [{**SOURCE, "episode": 1.5}]})
        owner.read_model = inputs.ab
        owner._rss = lambda: inputs.rss
        assert not hasattr(runtime, "_monitor")
        assert owner.retry_download_from_source.__module__ == "ab_monitor.downloads.execution"
        result = runtime.downloads.retry(7, 1.5, source_url=URL, dry_run=True)
        assert result["episode"] == 1.5
    finally:
        runtime.close()


def test_snapshot_source_read_returns_detached_copy(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.catalog_snapshot.latest_status = {
            "items": [{"id": 7, "episode_statuses": []}],
            "unrelated": {"keep": True},
        }
        copied = runtime.download_service.cached_status()
        copied["unrelated"]["keep"] = False
        assert runtime.catalog_snapshot.latest_status["unrelated"]["keep"] is True
    finally:
        runtime.close()


def test_arbitrary_source_cannot_escape_owned_feed_history_or_snapshot():
    owner = make(Inputs({"sources": [SOURCE]}))
    with pytest.raises(ValueError, match="does not belong"):
        owner.rss_source_context(7, 1.5, "https://unrelated.test/arbitrary.torrent", None)


def test_torrent_context_owns_readonly_rss_fallback_and_no_row_errors():
    inputs = Inputs()
    inputs.ab.torrent_by_id = lambda value: [{"id": value, "rss_id": 3}]
    inputs.ab.rss_by_id = lambda value: [{"url": "https://mikanani.me/rss"}]
    inputs.ab.bangumi_by_rss = lambda value: [{"id": 7, "save_path": SAVE}]
    owner = make(inputs)
    (row, ab) = owner.torrent_context(81)
    assert row == {"id": 81, "rss_id": 3} and ab == {"id": 7, "save_path": SAVE}
    inputs.ab.torrent_by_id = lambda value: []
    with pytest.raises(ValueError, match="torrent"):
        owner.torrent_context(81)


def _stalled_old_task(
    hash_value: str, *, name: str = "[Group] Show - 01 [1080p]", save_path: str = SAVE,
    progress: float = 0.104, content_path: str | None = None,
):
    return {
        "hash": hash_value,
        "name": name,
        "save_path": save_path,
        "content_path": content_path or f"{save_path.rstrip('/')}/Show - 01.mkv",
        "state": "stalledDL",
        "progress": progress,
        "size": 100,
    }


def test_replacement_deletes_superseded_old_task_and_residual_files():
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[_stalled_old_task("b" * 40)])
    owner = make(inputs)
    result = owner.submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert result["deleted_old_tasks"] == [{"hash": "b" * 40, "name": "[Group] Show - 01 [1080p]"}]
    deletes = [entry for entry in inputs.trace if entry[0] == "delete"]
    assert deletes == [["delete", ("b" * 40,), {"delete_files": True}]]


def test_replacement_deletion_spares_completed_other_episode_and_foreign_path_tasks():
    inputs = Inputs(
        {"sources": [SOURCE]},
        state=[
            _stalled_old_task("c" * 40, progress=1.0),
            _stalled_old_task("d" * 40, name="[Group] Show - 02 [1080p]"),
            _stalled_old_task("e" * 40, save_path="/downloads/Other"),
        ],
    )
    owner = make(inputs)
    result = owner.submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    # 无可删任务时不写键, 保持 API 载荷与冻结转录零漂移。
    assert "deleted_old_tasks" not in result
    assert all(entry[0] != "delete" for entry in inputs.trace)


def test_replacement_deletion_never_touches_collection_or_multifile_tasks():
    collection = _stalled_old_task("b" * 40, name="[Group] Show 01-12 [1080p]", content_path=SAVE)
    multifile = _stalled_old_task("c" * 40, name="[Group] Show - 01 [1080p]", content_path=SAVE)
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[collection, multifile])
    owner = make(inputs)
    result = owner.submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert "deleted_old_tasks" not in result
    assert all(entry[0] != "delete" for entry in inputs.trace)


def test_replacement_deletion_never_crosses_sp_and_tv_kind():
    special = _stalled_old_task("b" * 40, name="Show OVA 01 [1080p]")
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[special])
    owner = make(inputs)
    result = owner.submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert "deleted_old_tasks" not in result
    assert all(entry[0] != "delete" for entry in inputs.trace)


def test_replacement_deletion_requires_exact_save_path():
    nested = _stalled_old_task("b" * 40, save_path=SAVE + "/Season 2")
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[nested])
    owner = make(inputs)
    result = owner.submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert "deleted_old_tasks" not in result
    assert all(entry[0] != "delete" for entry in inputs.trace)


def test_prepare_existing_qb_retry_reuses_checking_resume_data_without_rebuild():
    inputs = Inputs(
        {},
        state=[
            {
                "hash": HASH,
                "save_path": SAVE,
                "name": "Show - 01",
                "state": "checkingResumeData",
            }
        ],
    )
    owner = make(inputs)

    result = owner.prepare_existing_qb_retry(HASH, SAVE, before_remove=lambda: None)

    assert result["reused"] is True and result["checking"] is True
    calls = [entry[0] for entry in inputs.trace]
    # 删除/改路径会让 qB 重新开始校验, 换源后的长延迟正是这样复现的。
    assert "delete" not in calls
    assert "set_location" not in calls and "resume" not in calls


def test_metadata_fallback_skips_checking_resume_data_task():
    inputs = Inputs(
        {"becomes_visible": True},
        state=[
            {
                "hash": HASH,
                "save_path": SAVE,
                "name": "Show - 01",
                "state": "checkingResumeData",
                "size": 0,
                "progress": 0,
            }
        ],
    )
    owner = make(inputs)

    result = owner.fallback_metadata_download_with_torrent(
        source_url=URL, title="Show - 01", info_hash=HASH, save_path=SAVE
    )

    assert result == {}
    calls = [entry[0] for entry in inputs.trace]
    assert "fetch_bytes" not in calls and "add_torrent_bytes" not in calls


def _hashless_source() -> dict:
    # enclosure 文件名不是 40 位十六进制: 无 hash、无磁力, 只能走 .torrent 字节提交。
    return {
        "name": "Show - 01",
        "episode": 1,
        "url": "https://example.test/Show-01.torrent",
        "bangumi_id": 7,
        "group_id": 2,
        "group_name": "Group",
    }


def test_hashless_replacement_uses_the_hash_of_the_downloaded_torrent():
    source = _hashless_source()
    old = _stalled_old_task("b" * 40)
    inputs = Inputs({"sources": [source], "becomes_visible": True}, state=[old])
    result = make(inputs).submit_replacement_source(source, SAVE, dry_run=False)

    assert result["hash"] == HASH
    assert result["deleted_old_tasks"][0]["hash"] == old["hash"]
    assert {task["hash"] for task in inputs.state} == {HASH}
    calls = [entry[0] for entry in inputs.trace]
    assert {"add_torrent_bytes", "resume", "force_start", "delete"}.issubset(calls)
    assert "set_location" not in calls


def test_hashless_replacement_skips_old_task_cleanup_when_new_hash_unconfirmed():
    source = _hashless_source()
    inputs = Inputs({"sources": [source]}, state=[_stalled_old_task("b" * 40)])
    owner = make(inputs)
    result = owner.submit_replacement_source(source, SAVE, dry_run=False)
    assert result["hash"] == HASH
    assert result["finalize_warning"]
    assert "deleted_old_tasks" not in result
    assert all(entry[0] != "delete" for entry in inputs.trace)
    assert inputs.state and inputs.state[0]["hash"] == "b" * 40


def test_replacement_payload_defaults_to_replace_and_cleans_old_tasks():
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[_stalled_old_task("b" * 40)])
    owner = make(inputs)
    result = owner.replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [1]})
    assert result["mode"] == "replace"
    assert result["submitted"][0]["deleted_old_tasks"] == [{"hash": "b" * 40, "name": "[Group] Show - 01 [1080p]"}]
    assert "已清理 1 个旧任务及残留文件" in result["message"]
    refreshes = [entry for entry in inputs.trace if entry[0] == "refresh"]
    assert refreshes and refreshes[-1][1] == {"force_refresh": True}


def test_replacement_payload_fast_return_defers_metadata_fallback(monkeypatch):
    inputs = Inputs({"sources": [SOURCE]}, state=[])
    owner = make(inputs)
    finalized = []
    scheduled = []

    def finalize(*args, **kwargs):
        finalized.append({"args": args, "kwargs": kwargs})
        return {}

    monkeypatch.setattr(owner, "finalize_qb_download", finalize)
    monkeypatch.setattr(owner, "schedule_metadata_fallback", lambda **kwargs: scheduled.append(kwargs))
    result = owner.replacement_download_payload(
        {"bangumi_id": 7, "subgroup_id": 2, "episodes": [1], "fast_return": True}
    )

    assert result["submitted"][0]["hash"] == HASH
    # 用户请求只等 1s 的 finalize; metaDL 补种不再同步阻塞。
    assert finalized[0]["kwargs"] == {"force_start": True, "wait_timeout": 1.0}
    assert scheduled == [
        {
            "source_url": URL,
            "title": SOURCE["name"],
            "info_hash": HASH,
            "save_path": SAVE,
        }
    ]


def test_replacement_payload_append_mode_keeps_old_tasks_untouched():
    inputs = Inputs({"sources": [SOURCE]}, state=[_stalled_old_task("b" * 40)])
    owner = make(inputs)
    result = owner.replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [1], "append": True})
    assert result["mode"] == "append"
    assert "旧任务保持不变" in result["message"]
    assert all(entry[0] != "delete" for entry in inputs.trace)
    assert inputs.state and inputs.state[0]["hash"] == "b" * 40


def test_replacement_explicit_empty_filters_does_not_reapply_defaults():
    source_720 = {
        **SOURCE,
        "name": "[黒ネズミたち] 学生会也有洞！ / Seitokai ni mo Ana wa Aru! - 08 (ABEMA 1280x720 AVC AAC MKV)",
        "episode": 8,
    }
    inputs = Inputs({"sources": [source_720]})
    owner = make(inputs)
    owner.filters = lambda: ["720"]
    # 省略 filters 仍沿用默认排除词 -> 720 被过滤。
    with_default = owner.replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [8], "dry_run": True})
    assert with_default["submitted"] == []
    assert len(with_default["debug"]["skipped_by_filter"]) == 1
    # 显式传入 filters=[] 表示用户清空了排除词, 不应再偷偷回退默认排除词。
    cleared = owner.replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [8], "filters": [], "dry_run": True})
    assert len(cleared["submitted"]) == 1
    assert cleared["submitted"][0]["episode"] == 8


def test_replacement_preview_reuses_short_rss_cache_on_filter_and_subgroup_switches():
    inputs = Inputs({"sources": [SOURCE]})
    owner = make(inputs)
    feed_calls = 0
    original = owner._rss().feed_items

    def counting_feed_items(*args, **kwargs):
        nonlocal feed_calls
        feed_calls += 1
        return original(*args, **kwargs)

    owner._rss().feed_items = counting_feed_items
    first = owner.replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [1], "filters": [], "dry_run": True})
    second = owner.replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [1], "filters": ["720"], "dry_run": True})
    assert len(first["submitted"]) == 1
    assert len(second["submitted"]) == 1
    assert feed_calls == 1
    # 真正提交 (dry_run=False) 必须绕过预览短缓存, 重新拉取最新 RSS。
    owner.replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [1], "filters": [], "dry_run": False})
    assert feed_calls == 2


def test_replacement_sources_picks_highest_quality_over_first_rss_item():
    source_720 = {
        **SOURCE,
        "name": "[黒ネズミたち] 学生会也有洞！ / Seitokai ni mo Ana wa Aru! - 08 (ABEMA 1280x720 AVC AAC MKV)",
        "episode": 8,
        "hash": "1" * 40,
    }
    source_1080 = {
        **SOURCE,
        "name": "[黒ネズミたち] 学生会也有洞！ / Seitokai ni mo Ana wa Aru! - 08 (B-Global 1920x1080 HEVC AAC MKV)",
        "episode": 8,
        "hash": "2" * 40,
    }
    inputs = Inputs({"sources": [source_720, source_1080]})
    owner = make(inputs)
    result = owner.replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [8], "filters": [], "dry_run": True})
    assert len(result["submitted"]) == 1
    assert "1920x1080" in result["submitted"][0]["title"]
    assert result["submitted"][0]["hash"] == "2" * 40


def test_replacement_deletion_matches_sp_episode_number():
    sp_old = {
        "hash": "c" * 40,
        "name": "[Group] Show OVA1 [1080p].mkv",
        "save_path": SAVE,
        "content_path": f"{SAVE}/Show OVA1.mkv",
        "progress": 0.1,
    }
    keep = {**sp_old, "hash": "d" * 40, "content_path": f"{SAVE}/replacement.mkv"}
    inputs = Inputs({"sources": [SOURCE]}, state=[sp_old, keep])
    owner = make(inputs)
    deleted = owner.delete_superseded_episode_tasks(SAVE, 1, "d" * 40, episode_kind="sp", bangumi_id=7)
    assert [row["hash"] for row in deleted] == ["c" * 40]


def test_ab_bangumi_row_resolves_media_virtual_id_via_subject(tmp_path):
    """媒体库虚拟条目(1e9+媒体 id)经同一 Bangumi 条目的订阅条目解析出订阅 id。"""
    from types import SimpleNamespace

    from ab_monitor.downloads.execution import DownloadExecutionService

    engine_row = {"id": 4054, "title": "学生会也有洞！"}
    service = DownloadExecutionService(
        qb=lambda: None,
        rss=lambda: None,
        read_model=SimpleNamespace(bangumi_by_id=lambda identifier: [engine_row] if identifier == 4054 else []),
        detail=lambda *a, **k: {},
        filters=lambda: [],
        history_sources=lambda ab: [],
        record_history=lambda ab, group, submitted: None,
        cached_status=lambda: {"items": [
            {"id": 10000004058, "bangumi_tv": {"subject": {"id": 554779, "name": "学生会也有洞！"}}},
            {"id": 4054, "bangumi_tv": {"subject": {"id": 554779}}},
        ]},
        refresh=lambda **options: None,
        downloader_path=lambda: "/downloads",
        status_item=lambda identifier: {"id": identifier, "bangumi_tv": {"subject": {"id": 554779}}},
    )
    row = service.ab_bangumi_row(10000004058)
    assert row["id"] == 4054


def test_replacement_preserves_old_task_until_new_task_is_visible():
    inputs = Inputs({"sources": [SOURCE]}, state=[_stalled_old_task("b" * 40)])
    result = make(inputs).submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert "deleted_old_tasks" not in result
    assert all(entry[0] != "delete" for entry in inputs.trace)


def test_replacement_does_not_delete_files_referenced_by_new_task():
    old = _stalled_old_task("b" * 40, content_path=SAVE + "/Show.mkv")
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[old])
    result = make(inputs).submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert "deleted_old_tasks" not in result
    assert all(entry[0] != "delete" for entry in inputs.trace)


def test_replacement_preserves_unverified_old_file_metadata():
    old = _stalled_old_task("b" * 40)
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[old])
    inputs.qb.torrent_files = lambda value: [{"name": "one.mkv"}, {"name": "two.mkv"}]
    result = make(inputs).submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert "deleted_old_tasks" not in result
    assert all(entry[0] != "delete" for entry in inputs.trace)


def test_replacement_keeps_task_that_completed_while_checking_its_files():
    old = _stalled_old_task("b" * 40)
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[old])
    files = inputs.qb.torrent_files

    def completed_during_lookup(value):
        old["progress"] = 1.0
        return files(value)

    inputs.qb.torrent_files = completed_during_lookup
    result = make(inputs).submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert "deleted_old_tasks" not in result
    assert all(entry[0] != "delete" for entry in inputs.trace)


def test_replacement_reports_failed_cleanup_instead_of_deleted_files():
    old = _stalled_old_task("b" * 40)
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True, "fail": "delete"}, state=[old])
    result = make(inputs).replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [1]})
    assert "旧任务清理失败 1 个" in result["message"]
    assert "已清理" not in result["message"]
    assert result["submitted"][0]["deleted_old_tasks"][0]["error"]
    assert old in inputs.state


@pytest.mark.parametrize("state", ["pausedUP", "checkingResumeData", "error", "missingFiles"])
def test_retry_refuses_to_move_or_delete_same_hash_in_another_directory(state):
    foreign = "/downloads/Other Show"
    inputs = Inputs({"torrents": [{
        "hash": HASH, "state": state, "content_path": f"{foreign}/Show.mkv", "save_path": foreign, "size": 100,
    }]})
    owner = make(inputs)
    with pytest.raises(ValueError, match="另一个保存目录"):
        owner.prepare_existing_qb_retry(HASH, SAVE, before_remove=lambda: None)
    assert [row[0] for row in inputs.trace] == ["torrents"]


@pytest.mark.parametrize("actual_path", ["/downloads/Other", None, f"{SAVE} "])
@pytest.mark.parametrize("entry_point", ["finalize", "metadata", "retry", "replacement", "initial"])
def test_submission_requires_confirmed_qb_save_path(tmp_path, actual_path, entry_point):
    inputs = Inputs()
    from ab_monitor.rules.paths import save_path_matches

    config = SimpleNamespace(downloads_host=tmp_path, path_aliases={})
    owner = make(inputs)
    owner.save_paths_match = lambda actual, expected: save_path_matches(config, actual, expected)
    task = {"hash": HASH, "save_path": actual_path, "state": "metaDL"}

    def concurrent_add(*args):
        inputs.state.append(task)
        return "Ok."

    inputs.qb.add_url = concurrent_add
    if entry_point in {"finalize", "metadata", "retry"}:
        inputs.state.append(task)
    if entry_point == "metadata":
        result = owner.fallback_metadata_download_with_torrent(
            source_url=URL, title="Show", info_hash=HASH, save_path=SAVE
        )
        assert result.get("metadata_fallback_warning")
    elif entry_point == "initial":
        result = owner.ensure_initial_downloads([SOURCE], SAVE)
        assert result["submitted_count"] == 0
        assert result["error_count"] == 1
    else:
        with pytest.raises(ValueError, match=r"qB.*保存目录|保存目录.*qB"):
            if entry_point == "finalize":
                owner.finalize_qb_download(HASH, SAVE, force_start=True)
            elif entry_point == "retry":
                owner.prepare_existing_qb_retry(HASH, SAVE, before_remove=lambda: None)
            else:
                owner.submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert not any(
        step[0] in {"set_location", "resume", "force_start", "reannounce", "top_priority", "add_torrent_bytes", "delete"}
        for step in inputs.trace
    )


def test_metadata_fallback_rechecks_ownership_after_fetch():
    inputs = Inputs({"torrents": [{"hash": HASH, "state": "metaDL", "save_path": SAVE}]})
    owner = make(inputs)

    def fetch(*args, **kwargs):
        inputs.state[0]["save_path"] = "/downloads/Other"
        return TORRENT_BYTES

    inputs.rss.fetch_bytes = fetch
    result = owner.fallback_metadata_download_with_torrent(
        source_url=URL, title="Show", info_hash=HASH, save_path=SAVE
    )
    assert "另一个保存目录" in result["metadata_fallback_warning"]
    assert not any(step[0] == "add_torrent_bytes" for step in inputs.trace)


def test_configured_qb_alias_matches_the_subscription_but_not_its_sibling(tmp_path):
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from ab_monitor.rules.paths import save_path_matches

    configuration = SimpleNamespace(downloads_host=tmp_path, path_aliases={})
    logical_save = "/downloads/番剧/Season 1"
    alias = QbPathAliases(configuration).resolve(logical_save)
    assert alias and alias.startswith("/downloads/.qb-aliases/")
    task = {"hash": HASH, "save_path": alias, "state": "downloading"}
    inputs = Inputs({"torrents": [task]})
    owner = make(inputs)
    owner.save_paths_match = lambda actual, expected: save_path_matches(configuration, actual, expected)

    assert owner.finalize_qb_download(HASH, logical_save, force_start=True) == {}
    with pytest.raises(ValueError, match="另一个保存目录"):
        owner.finalize_qb_download(HASH, "/downloads/番剧/Season 2", force_start=True)
    calls = [entry[0] for entry in inputs.trace]
    assert calls.count("force_start") == 1
    assert "set_location" not in calls


def test_hashless_replacement_cannot_claim_a_concurrently_added_unrelated_task():
    source = _hashless_source()
    old = _stalled_old_task("b" * 40)
    concurrent = _stalled_old_task("c" * 40)
    inputs = Inputs(state=[old])
    owner = make(inputs)

    def add(*args):
        inputs.state.append(concurrent)
        return "Ok."

    inputs.qb.add_torrent_bytes = add
    result = owner.submit_replacement_source(source, SAVE, dry_run=False)
    assert result["hash"] == HASH
    assert result["finalize_warning"]
    assert not any(entry[0] in {"resume", "force_start", "delete"} for entry in inputs.trace)


def test_initial_download_rechecks_default_directory_before_intentional_move():
    task = _stalled_old_task(HASH, save_path="/downloads")
    inputs = Inputs(state=[task])
    original_torrents = inputs.qb.torrents

    def torrents():
        sample = original_torrents()
        inputs.state[0]["save_path"] = "/downloads/Other"
        return sample

    inputs.qb.torrents = torrents
    result = make(inputs).ensure_initial_downloads([SOURCE], SAVE)
    assert result["submitted"][0]["location_unchanged"]
    assert not any(entry[0] in {"set_location", "resume", "top_priority"} for entry in inputs.trace)


def test_source_download_rejects_a_different_valid_torrent_before_qb_add():
    inputs = Inputs()
    inputs.rss.fetch_bytes = lambda *args, **kwargs: b"d4:infod6:lengthi1e4:name9:Other.mkvee"
    owner = make(inputs)

    with pytest.raises(ValueError, match="种子标识"):
        owner.add_download_source_to_qb(
            source_url=URL, magnet=None, title="Show", info_hash=HASH, save_path=SAVE
        )
    assert not any(entry[0] == "add_torrent_bytes" for entry in inputs.trace)


def test_metadata_fallback_does_not_submit_a_different_valid_torrent():
    inputs = Inputs({"torrents": [{"hash": HASH, "state": "metaDL", "save_path": SAVE}]})
    inputs.rss.fetch_bytes = lambda *args, **kwargs: b"d4:infod6:lengthi1e4:name9:Other.mkvee"
    owner = make(inputs)

    result = owner.fallback_metadata_download_with_torrent(
        source_url=URL, title="Show", info_hash=HASH, save_path=SAVE
    )
    assert "种子标识" in result["metadata_fallback_warning"]
    assert not any(entry[0] in {"add_torrent_bytes", "resume", "force_start"} for entry in inputs.trace)


def test_replacement_cleanup_keeps_a_concurrent_same_episode_download():
    old = _stalled_old_task("b" * 40)
    concurrent = _stalled_old_task("c" * 40, content_path=SAVE + "/Other Release - 01.mkv")
    inputs = Inputs({"becomes_visible": True}, state=[old])
    original_add = inputs.qb.add_torrent_bytes

    def add(*args):
        response = original_add(*args)
        inputs.state.append(concurrent)
        return response

    inputs.qb.add_torrent_bytes = add
    result = make(inputs).submit_replacement_source(_hashless_source(), SAVE, dry_run=False)
    assert [item["hash"] for item in result["deleted_old_tasks"]] == [old["hash"]]
    assert {task["hash"] for task in inputs.state} == {HASH, concurrent["hash"]}


def test_magnet_with_mismatched_declared_hash_is_never_sent_to_qb():
    inputs = Inputs({"becomes_visible": True})
    result = make(inputs).add_download_source_to_qb(
        source_url=URL, magnet="magnet:?xt=urn:btih:" + "b" * 40,
        title="Show", info_hash=HASH, save_path=SAVE,
    )
    assert result["submit_source_type"] == "torrent"
    assert "种子标识" in result["magnet_submit_warning"]
    assert "add_url" not in [event[0] for event in inputs.trace]
    assert "add_torrent_bytes" in [event[0] for event in inputs.trace]


def test_magnet_hash_handles_base32_and_pure_v2_and_rejects_ambiguous_magnets():
    import base64

    from ab_monitor.rules.sources import magnet_from_source
    from ab_monitor.rules.torrent_metadata import verify_magnet_source

    base32_hash = base64.b32encode(bytes.fromhex(HASH)).decode()
    assert verify_magnet_source(f"magnet:?xt=urn:btih:{base32_hash}", HASH) == HASH
    v2_hash = "e" * 64
    v2_url = magnet_from_source("Show", None, v2_hash)
    assert v2_url and verify_magnet_source(v2_url, v2_hash) == v2_hash[:40]
    with pytest.raises(ValueError, match="唯一"):
        verify_magnet_source(MAGNET + "&xt=urn:btih:" + "b" * 40)


@pytest.mark.parametrize("entry", ["torrent_id", "rss_source", "replacement"])
@pytest.mark.parametrize("failure", ["network", "wrong_hash"])
def test_rebuild_preserves_existing_qb_task_when_replacement_seed_is_unusable(entry, failure):
    old = {"hash": HASH, "save_path": SAVE, "state": "metaDL", "added_on": 1}
    inputs = Inputs({"fail": "add_url", "torrents": [old]})
    owner = make(inputs)

    def fetch(*args, **kwargs):
        if failure == "network":
            raise OSError("source unavailable")
        return b"d4:infod6:lengthi1e4:name9:Other.mkvee"

    inputs.rss.fetch_bytes = fetch
    with pytest.raises((OSError, ValueError), match=r"source unavailable|种子标识"):
        if entry == "torrent_id":
            owner.retry_download(81)
        elif entry == "rss_source":
            owner.retry_download_from_source(7, 1, source_url=URL)
        else:
            owner.submit_replacement_source({**SOURCE, "bangumi_id": 7}, SAVE, dry_run=False)
    assert inputs.state == [old]
    assert not any(step[0] in {"delete", "add_url", "add_torrent_bytes"} for step in inputs.trace)


@pytest.mark.parametrize("field,value", [
    ("save_path", "/downloads/Other"), ("added_on", 2), ("state", "downloading"), ("downloaded", 1024),
])
def test_rebuild_preserves_qb_task_changed_while_loading_replacement(field, value):
    inputs = Inputs({"torrents": [{"hash": HASH, "save_path": SAVE, "state": "metaDL", "added_on": 1}]})

    def fetch(*args, **kwargs):
        inputs.state[0][field] = value
        return TORRENT_BYTES

    inputs.rss.fetch_bytes = fetch
    with pytest.raises(ValueError, match="原任务已变化"):
        make(inputs).retry_download(81)
    assert inputs.state[0][field] == value
    assert not any(step[0] in {"delete", "add_torrent_bytes", "add_url"} for step in inputs.trace)


def test_rebuild_submits_the_same_verified_bytes_after_removing_only_task():
    inputs = Inputs({
        "torrents": [{"hash": HASH, "save_path": SAVE, "state": "metaDL", "added_on": 1}],
        "becomes_visible": True,
    })
    result = make(inputs).retry_download(81)
    actions = [event for event in inputs.trace if event[0] in {"fetch_bytes", "delete", "add_torrent_bytes", "add_url"}]
    assert [event[0] for event in actions] == ["fetch_bytes", "delete", "add_torrent_bytes"]
    assert actions[1][2] == {"delete_files": False}
    assert actions[2][1][0] == TORRENT_BYTES
    assert result["removed_existing"] and result["source_type"] == "torrent"


def test_rebuild_rejects_mismatched_magnet_only_source_before_removal():
    old = {"hash": HASH, "save_path": SAVE, "state": "metaDL", "added_on": 1}
    inputs = Inputs({"torrents": [old]})
    source = {**SOURCE, "url": None, "magnet": "magnet:?xt=urn:btih:" + "b" * 40}
    with pytest.raises(ValueError, match="种子标识"):
        make(inputs).submit_replacement_source(source, SAVE, dry_run=False)
    assert inputs.state == [old]
    assert not any(step[0] in {"delete", "add_url"} for step in inputs.trace)


@pytest.mark.parametrize("foreign_owner_ids", [[8], [7, 8], [], [None]])
def test_cloud_replacement_requires_ownership_in_shared_download_directory(foreign_owner_ids):
    owned = _stalled_old_task("b" * 40)
    foreign = _stalled_old_task("c" * 40, content_path=SAVE + "/Other Series - 01.mkv")
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[owned, foreign])
    inputs.ab.torrent_items = lambda: [
        {"qb_hash": owned["hash"], "bangumi_id": 7},
        *({"qb_hash": foreign["hash"], "bangumi_id": owner} for owner in foreign_owner_ids),
    ]
    result = make(inputs).replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [1]})

    assert [row["hash"] for row in result["submitted"][0]["deleted_old_tasks"]] == [owned["hash"]]
    assert {item["hash"] for item in inputs.state} == {foreign["hash"], HASH}


def test_cloud_replacement_keeps_task_when_subscription_ownership_changes_during_file_check():
    owned = _stalled_old_task("b" * 40)
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[owned])
    record = {"qb_hash": owned["hash"], "bangumi_id": 7}
    inputs.ab.torrent_items = lambda: [dict(record)]
    files = inputs.qb.torrent_files

    def change_subscription(value):
        record["bangumi_id"] = 8
        return files(value)

    inputs.qb.torrent_files = change_subscription
    result = make(inputs).replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [1]})

    assert "deleted_old_tasks" not in result["submitted"][0]
    assert {item["hash"] for item in inputs.state} == {owned["hash"], HASH}


def test_actual_runtime_replacement_reads_sqlite_subscription_ownership(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    owned = _stalled_old_task("b" * 40)
    foreign = _stalled_old_task("c" * 40, content_path=SAVE + "/Other Series - 01.mkv")
    inputs = Inputs({"sources": [SOURCE], "becomes_visible": True}, state=[owned, foreign])
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        store = graph_for(runtime).subscription_store
        for identifier, torrent in [(7, owned), (8, foreign)]:
            store.upsert_bangumi({
                "id": identifier, "save_path": SAVE,
                "rss_link": f"https://mikanani.me/RSS/Bangumi?bangumiId={identifier}&subgroupid=2",
            })
            store.upsert_torrent({"id": identifier + 100, "bangumi_id": identifier, "qb_hash": torrent["hash"]})
        owner = runtime.download_service
        assert owner.read_model is store
        owner._qb, owner._rss = lambda: inputs.qb, lambda: inputs.rss
        owner.clock, owner.refresh = inputs.clock, inputs.refresh
        owner.detail = make(inputs).detail
        result = owner.replacement_download_payload({"bangumi_id": 7, "subgroup_id": 2, "episodes": [1]})

        assert [row["hash"] for row in result["submitted"][0]["deleted_old_tasks"]] == [owned["hash"]]
        assert {item["hash"] for item in inputs.state} == {foreign["hash"], HASH}
    finally:
        runtime.close()


@pytest.mark.parametrize("topic_key", ["XT", "xt.2", "x%74.2"])
def test_download_source_falls_back_when_magnet_topics_disagree(topic_key):
    conflicting_hash = "b" * 40
    magnet = MAGNET + f"&{topic_key}=urn:btih:{conflicting_hash}"
    inputs = Inputs({"becomes_visible": True})
    result = make(inputs).add_download_source_to_qb(
        source_url=URL, magnet=magnet, title="Show", info_hash=HASH, save_path=SAVE,
    )

    assert result["submit_source_type"] == "torrent"
    assert "add_url" not in [event[0] for event in inputs.trace]


def _resolved_hybrid_task(save_path=SAVE):
    v2 = "c" * 64
    return {
        "hash": v2[:40], "save_path": save_path, "name": "Show - 01",
        "state": "stalledDL", "content_path": save_path + "/Show.mkv",
        "magnet_uri": f"{MAGNET}&xt=urn:btmh:1220{v2}",
    }


def test_retry_uses_qb_id_after_a_v1_magnet_resolves_to_a_hybrid():
    task = _resolved_hybrid_task()
    inputs = Inputs(state=[task])
    result = make(inputs).retry_download(18)
    assert result["reused_existing"] and result["hash"] == task["hash"]
    assert [call[1][0] for call in inputs.trace if call[0] == "resume"] == [task["hash"]]
    assert not any(call[0] in {"add_url", "add_torrent_bytes", "delete"} for call in inputs.trace)


def test_finalize_checks_save_path_even_when_qb_id_changed():
    inputs = Inputs(state=[_resolved_hybrid_task("/downloads/Other")])
    with pytest.raises(ValueError, match="另一个保存目录"):
        make(inputs).finalize_qb_download(HASH, SAVE)
    assert all(call[0] != "resume" for call in inputs.trace)


def test_qb_alias_conflicts_do_not_select_a_task_to_resume():
    inputs = Inputs(state=[_resolved_hybrid_task(), {"hash": HASH, "save_path": SAVE}])
    with pytest.raises(ValueError, match="多个 qB 任务"):
        make(inputs).finalize_qb_download(HASH, SAVE)
    assert all(call[0] != "resume" for call in inputs.trace)


def test_initial_download_resumes_resolved_task_with_the_current_qb_id():
    task = _resolved_hybrid_task()
    inputs = Inputs(state=[task])
    result = make(inputs).ensure_initial_downloads([SOURCE], SAVE)

    [entry] = result["submitted"]
    assert entry["already_in_qb"] and entry["hash"] == task["hash"]
    assert [call[1][0] for call in inputs.trace if call[0] in {"resume", "top_priority"}] == [task["hash"]] * 2
    assert not any(call[0] in {"add_url", "add_torrent_bytes"} for call in inputs.trace)


@pytest.mark.parametrize("outcome", ["confirmed", "pending", "recreated", "stale_content", "foreign"])
def test_initial_download_waits_for_qb_relocation_and_same_task(outcome):
    root = "/downloads"
    task = _stalled_old_task(HASH, save_path=root)
    task["added_on"] = 101
    inputs = Inputs(state=[task])
    read = inputs.qb.torrents
    requests = []

    def move(digest, directory):
        requests.append((digest, directory))
        task["state"] = "moving"

    def torrents():
        snapshot = read()
        if len(requests) == 1 and task["state"] == "moving" and outcome != "pending":
            task.update(save_path=SAVE, state="stalledDL")
            if outcome != "stale_content":
                task["content_path"] = SAVE + "/episode.mkv"
            if outcome == "foreign":
                task.update(save_path="/downloads/Other", content_path="/downloads/Other/episode.mkv")
            if outcome == "recreated":
                task["added_on"] = 102
        return snapshot

    inputs.qb.set_location = move
    inputs.qb.torrents = torrents
    result = make(inputs).ensure_initial_downloads([SOURCE], SAVE)
    [entry] = result["submitted"]

    assert requests == [(HASH, SAVE)]
    calls = [call[0] for call in inputs.trace]
    if outcome == "confirmed":
        assert result["submitted_count"] == 1
        assert entry["relocated_from_root"]
        assert "resume" in calls and "top_priority" in calls
        assert calls.count("torrents") >= 4
    else:
        assert result["submitted_count"] == 0 and result["relocation_pending_count"] == 1
        assert not entry.get("relocated_from_root")
        assert entry.get("relocate_warning")
        assert not any(action in calls for action in ("resume", "reannounce", "top_priority"))


@pytest.mark.parametrize("blocking_reason", ["shared_media", "other_subscription", "content_outside"])
def test_initial_relocation_preserves_existing_shared_or_foreign_media(blocking_reason):
    task = _stalled_old_task(HASH, save_path="/downloads")
    task["added_on"] = 101
    inputs = Inputs(state=[task])
    if blocking_reason == "shared_media":
        inputs.state.append({**task, "hash": "b" * 40})
    elif blocking_reason == "content_outside":
        task["content_path"] = "/external/episode.mkv"
    else:
        inputs.ab.torrent_items = lambda: [{"qb_hash": HASH, "bangumi_id": 8}]
        inputs.ab.bangumi_by_id = lambda _: [{"id": 8, "save_path": "/downloads/Other"}]

    [entry] = make(inputs).ensure_initial_downloads([SOURCE], SAVE)["submitted"]

    assert entry["location_unchanged"] and entry["relocate_warning"]
    assert all(call[0] not in {"set_location", "resume", "reannounce", "top_priority"} for call in inputs.trace)
