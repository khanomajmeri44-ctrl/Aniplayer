import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.integrations.legacy import build_runtime
from runtime_test_support import graph_for, identity_for, jobs_for
from test_metadata_callers import config_for
from upload_execution_parity_scenarios import HASH, SOURCE_HASH, SOURCE_INFO, expected_task_receipt, make


@pytest.mark.parametrize("method", ["upload_for_torrent", "upload_for_source", "upload_for_episode_file"])
def test_pre_revoked_entry_has_no_provider_or_filesystem_effect(tmp_path, method):
    import io

    root = tmp_path / "media"
    root.mkdir()
    owner, trace, _cache = make(root, {})
    active = [True]

    def check():
        if not active[0]:
            raise InterruptedError("execution lost")

    with external_execution(check):
        active[0] = False
        try:
            with pytest.raises(InterruptedError):
                common = dict(filename="01.mkv", content_length=10, stream=io.BytesIO(b"0123456789"))
                if method == "upload_for_torrent":
                    owner.upload_for_torrent(HASH, **common)
                elif method == "upload_for_source":
                    owner.upload_for_source({"bangumi_id": 7, "episode": 1}, **common)
                else:
                    owner.upload_for_episode_file(7, 1, **common)
        finally:
            active[0] = True
    assert trace == []
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("boundary", ["qb", "rss"])
@pytest.mark.parametrize("error", [False, True])
def test_late_external_entry_result_does_not_continue_into_new_actions(tmp_path, boundary, error):
    import io

    root = tmp_path / "media"
    root.mkdir()
    owner, trace, _cache = make(root, {})
    active = [True]

    def check():
        if not active[0]:
            raise InterruptedError("execution lost")

    original = owner._qb().torrents if boundary == "qb" else owner._rss().fetch_bytes

    def response(*args, **kwargs):
        value = original(*args, **kwargs)
        active[0] = False
        if error:
            raise OSError("late ordinary exception")
        return value

    if boundary == "qb":
        owner._qb().torrents = response
    else:
        owner._rss().fetch_bytes = response
    with external_execution(check):
        try:
            with pytest.raises(InterruptedError):
                common = dict(filename="01.mkv", content_length=10, stream=io.BytesIO(b"0123456789"))
                if boundary == "qb":
                    owner.upload_for_torrent(HASH, **common)
                else:
                    owner.upload_for_source({"bangumi_id": 7, "episode": 1}, **common)
        finally:
            active[0] = True
    assert list(root.iterdir()) == []
    if boundary == "rss":
        assert not any(row[0] == "torrents" for row in trace)


def test_torrent_single_file_target_rejects_subtitle_replacement(tmp_path):
    import io

    root = tmp_path / "media"
    root.mkdir()
    owner, trace, _cache = make(root, {})
    with pytest.raises(ValueError, match="字幕文件不能覆盖视频"):
        owner.upload_for_torrent(HASH, "01.srt", 10, io.BytesIO(b"0123456789"), confirm_size_mismatch=True)
    assert not (root / "Show/01.mkv").exists()
    assert not any(row[0] in {"add_torrent", "pause", "resume"} for row in trace)


def test_torrent_subtitle_target_rejects_video_replacement(tmp_path):
    import io

    root = tmp_path / "media"
    root.mkdir()
    owner, _trace, _cache = make(root, {"content_path": str(root / "Show/01.srt")})
    with pytest.raises(ValueError, match="视频文件不能覆盖字幕"):
        owner.upload_for_torrent(HASH, "01.mkv", 10, io.BytesIO(b"0123456789"), confirm_size_mismatch=True)
    assert not (root / "Show/01.srt").exists()


def test_upload_source_qb_rejection_is_not_reported_as_success(tmp_path):
    import io

    root = tmp_path / "media"
    root.mkdir()
    owner, _trace, _cache = make(root, {"missing_qb": True})

    def rejected(content, name, path, *, tag=None):
        del content, name, path, tag
        return "Fails."

    owner._qb().add_torrent_bytes = rejected
    with pytest.raises(ValueError, match="qB 拒绝"):
        owner.upload_for_source({"bangumi_id": 7, "episode": 1}, "01.mkv", 10, io.BytesIO(b"0123456789"))


def test_upload_source_qb_rejection_survives_runtime_port(tmp_path):
    """生产装配经 UploadEntryOperations 中转, 端口必须回传 qB 响应。"""
    import io

    from ab_monitor.runtime.provider_ports import UploadEntryOperations

    root = tmp_path / "media"
    root.mkdir()
    owner, _trace, _cache = make(root, {"missing_qb": True})
    base = owner._qb()
    base.add_torrent_bytes = lambda *_args, **_kw: "Fails."
    owner._qb = lambda: UploadEntryOperations(base)  # type: ignore[method-assign]
    with pytest.raises(ValueError, match="qB 拒绝"):
        owner.upload_for_source({"bangumi_id": 7, "episode": 1}, "01.mkv", 10, io.BytesIO(b"0123456789"))


@pytest.mark.parametrize("owned", [False, True])
def test_new_source_finalization_requires_its_registration_tag(tmp_path, owned):
    import io

    root = tmp_path / "media"
    root.mkdir()
    owner, _trace, _cache = make(root, {"missing_qb": True})
    qb = owner._qb()
    tasks = []
    removed = []

    def attach(content, name, path, *, tag=None):
        assert tag
        tasks.append({
            "hash": SOURCE_HASH, "added_on": 101, "save_path": path,
            "tags": f"another-tag, {tag}" if owned else "another-tag",
        })
        return "Ok."

    qb.add_torrent_bytes = attach
    qb.torrents = lambda: tasks
    qb.delete_tag_definition = removed.append
    result = owner.upload_for_source({"bangumi_id": 7, "episode": 1}, "01.mkv", 10, io.BytesIO(b"0123456789"))
    receipt = {SOURCE_HASH: expected_task_receipt(Path(result["target"]), has_content=False)} if owned else {}
    assert result["_qb_finalize"]["expected_tasks"] == receipt
    assert len(removed) == int(owned)


def test_sixty_seven_original_observations(tmp_path):
    import json

    from upload_execution_parity_scenarios import observations

    expected = json.loads((Path(__file__).parent / "fixtures/upload_execution_original.json").read_text())
    assert observations(tmp_path) == expected


def test_runtime_owns_upload_execution_and_conflicts(tmp_path):
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert getattr(runtime, "upload_execution", None) is not None
        assert getattr(runtime, "upload_conflicts", None) is not None
    finally:
        runtime.close()


ROOT = Path(__file__).resolve().parents[1]
gate = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))


@pytest.mark.parametrize(
    "source",
    [
        "def build_runtime():\n return monitor.upload_for_torrent",
        "def build_runtime():\n alias=monitor\n return alias.upload_for_source",
        'def build_runtime():\n return getattr(monitor,"upload_for_episode_file")',
        'from operator import attrgetter\ndef build_runtime():\n return attrgetter("monitor.ensure_upload_targets_available")',
        "class ModernMonitor:\n def upload_for_torrent(self,*args):\n  return {}",
        "class ModernMonitor:\n upload_for_source=lambda self,*args: {}",
    ],
)
def test_old_upload_execution_rules_are_rejected_in_composition(tmp_path, source):
    path = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    path.parent.mkdir(parents=True)
    path.write_text(source)
    assert any("old upload execution" in x for x in gate["find_violations"](path, tmp_path))


def test_root_and_bridge_cannot_duplicate_upload_conflict_rules(tmp_path):
    (tmp_path / "ab_bangumi_monitor.py").write_text(
        'class Monitor:\n def ensure_upload_targets_available(self,hashes):\n  return self.cache.get_any("background_jobs","items")\n'
    )
    inspect = gate.get("upload_execution_ownership_violations", lambda root: [])
    assert any("duplicate upload execution" in x for x in inspect(tmp_path))


def test_bridge_cannot_duplicate_conflict_predicate(tmp_path):
    p = tmp_path / "backend/ab_monitor/jobs/legacy_bridge.py"
    p.parent.mkdir(parents=True)
    p.write_text(
        'class MonitorJobsBridgeMixin:\n def ensure_upload_targets_available(self, hashes):\n  return self.background_jobs.find(lambda job:job["status"]=="running")\n'
    )
    inspect = gate.get("upload_execution_ownership_violations", lambda root: [])
    assert any("duplicate upload execution" in x for x in inspect(tmp_path))


def prepare_runtime_media(tmp_path, runtime=None, *, source=False):
    from test_metadata_callers import config_for

    if runtime is None:
        runtime = build_runtime(config_for(tmp_path), compatibility=False)
    root = (tmp_path / "media").resolve()
    (root / "Show").mkdir(parents=True)
    target = root / "Show/01.mkv"
    target.write_bytes(b"old-original")
    store = runtime.subscription_store
    store.upsert_bangumi({"id": 7, "deleted": 0, "save_path": "/downloads/Show"})
    store.upsert_rss({"id": 8, "url": "https://fixture.invalid/feed"})
    store.upsert_torrent({
        "id": 23, "bangumi_id": 7, "name": "Show 01",
        "url": "https://fixture.invalid/" + SOURCE_HASH + ".torrent",
    })
    graph_for(runtime).settings.downloads_host = root
    graph_for(runtime).settings.upload_max_bytes = 100000000
    effects = []

    class QB:
        def torrents(self):
            effects.append(["torrents"])
            return [{
                "hash": SOURCE_HASH if source else HASH, "name": "Show 01", "content_path": str(target),
                "save_path": "/downloads/Show", "added_on": 101, "size": 10, "state": "pausedDL",
                "upspeed": 0, "dlspeed": 0,
            }]

        def pause(self, value):
            effects.append(["pause", value])

        def resume(self, value):
            effects.append(["resume", value])

        def add_torrent_bytes(self, *args, **kwargs):
            effects.append(["add", *args])

    from upload_planning_parity_scenarios import encode

    class RSS:
        def registered_purpose(self, url):
            return "general"

        def fetch_bytes(self, url, **kwargs):
            effects.append(["rss", url, kwargs])
            return encode({b"info": SOURCE_INFO})

    from dataclasses import replace

    graph = graph_for(runtime)
    graph.clients = replace(graph.clients, qb=QB(), rss=RSS())
    return runtime, root, target, effects


@pytest.mark.parametrize("boundary", ["qb", "rss", "stream"])
@pytest.mark.parametrize("outcome", ["success", "error"])
@pytest.mark.parametrize("interruption", ["cancel", "reclaim"])
def test_real_runtime_execution_rejects_late_io_without_locking_task_queries(tmp_path, boundary, outcome, interruption):
    import io
    import threading

    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost

    runtime, root, target, effects = prepare_runtime_media(tmp_path)
    jobs = jobs_for(runtime)
    actor = JobActor(user_id="owner")
    identifier = jobs.submit(JobSubmission(job_type="agent_search", title="upload fixture", actor=actor)).job["id"]
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    results, errors = [], []

    def blocked(value):
        entered.set()
        assert release.wait(5)
        if outcome == "error":
            raise OSError("late IO failure")
        return value

    provider = graph_for(runtime).clients.qb if boundary == "qb" else graph_for(runtime).clients.rss
    attribute = "torrents" if boundary == "qb" else "fetch_bytes"
    if boundary != "stream":
        original = getattr(provider, attribute)
        setattr(provider, attribute, lambda *args, **kwargs: blocked(original(*args, **kwargs)))

    class Stream(io.BytesIO):
        def read(self, *args):
            return blocked(super().read(*args))

    stream = Stream(b"0123456789") if boundary == "stream" else io.BytesIO(b"0123456789")

    def execute():
        try:
            with external_execution(context.checkpoint, context.commit):
                owner = runtime.upload_execution
                common = dict(filename="01.mkv", content_length=10, stream=stream)
                results.append(
                    owner.upload_for_source({"torrent_id": 23}, **common)
                    if boundary == "rss"
                    else owner.upload_for_torrent(HASH, **common)
                )
        except Exception as error:
            errors.append(error)

    from sqlalchemy import event

    statements = []
    event.listen(
        runtime.repository.engine,
        "before_cursor_execute",
        lambda connection, cursor, statement, parameters, context, many: statements.append(statement),
    )
    writes = []
    write = jobs._store.replace_all

    def track_writes(rows, *, changed_job=None):
        writes.append(True)
        return write(rows, changed_job=changed_job)

    jobs._store.replace_all = track_writes
    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(3)
        # The directory creation commit may renew the task before blocking.
        # Measure only the read-only polling interval.
        writes.clear()
        statements.clear()
        records = []

        def queries():
            for _ in range(100):
                records.append(jobs.get(identifier))
                runtime.upload_conflicts.ensure_available(["b" * 40])

        reader = threading.Thread(target=queries)
        reader.start()
        reader.join(2)
        assert not reader.is_alive(), "External IO held the task persistence lock"
        assert len(records) == 100 and all(row["exec_token"] == claim.token for row in records)
        assert writes == []
        assert statements and all(statement.lstrip().upper().startswith("SELECT") for statement in statements)
        if interruption == "cancel":
            jobs.job_action({"job_id": identifier, "action": "cancel"}, actor)
            token = claim.token
        else:
            jobs.recover_after_restart(requeue=True)
            renewed = jobs.claim(identifier)
            assert renewed.ok and renewed.token != claim.token
            token = renewed.token
        frozen = list(effects)
    finally:
        release.set()
        worker.join(5)
    try:
        assert not worker.is_alive() and not results and len(errors) == 1
        assert isinstance(errors[0], ExecutionCanceled if interruption == "cancel" else ExecutionLost)
        assert effects == frozen, "Old executor continued or resumed the new executor task"
        assert target.read_bytes() == b"old-original"
        assert not list(root.rglob("*.part"))
        assert runtime.upload_installation.manual_uploads() == {}
        record = jobs.get(identifier)
        assert record["exec_token"] == token and not record.get("result") and not record.get("completed_at")
    finally:
        runtime.close()


def test_actual_runtime_source_context_and_conflict_read_uses_single_job_service(tmp_path):
    import io

    from ab_monitor.jobs import JobActor, JobSubmission

    runtime, root, target, effects = prepare_runtime_media(tmp_path, source=True)
    try:
        assert runtime.upload_execution.planning is runtime.upload_planning
        assert runtime.upload_execution.conflicts is runtime.upload_conflicts
        assert runtime.upload_conflicts._find.__self__ is jobs_for(runtime)
        job = jobs_for(runtime).submit(
            JobSubmission(
                job_type="upload_finalize",
                title="conflict",
                actor=JobActor(user_id="foreign"),
                payload={"torrent_hashes": [SOURCE_HASH]},
            )
        ).job
        before = target.read_bytes()
        with pytest.raises(ValueError, match="请等待当前上传任务"):
            runtime.upload_execution.upload_for_source({"torrent_id": 23}, "01.mkv", 10, io.BytesIO(b"0123456789"))
        assert target.read_bytes() == before and not list(root.rglob("*.part"))
        assert not any(row[0] in {"pause", "resume", "add"} for row in effects)
        # Caller ownership does not exempt a target occupied by another upload.
        assert job["owner_id"] == "foreign"
    finally:
        runtime.close()


def test_standalone_job_query_is_readonly_and_returns_detached_records(tmp_path):
    import threading

    from ab_monitor.jobs.store import CacheJobQuery
    from upload_installation_parity_scenarios import ManualCache

    cache = ManualCache()
    before = dict(cache.value)
    row = {"id": "x", "type": "upload_finalize", "status": "running", "payload": {"torrent_hashes": [HASH]}}
    cache.get_any = lambda namespace, key: {"x": row}
    query = CacheJobQuery(cache, threading.RLock())
    for _ in range(100):
        records = query.find(lambda job: True)
        records[0]["payload"]["torrent_hashes"].append("foreign")
    assert row["payload"]["torrent_hashes"] == [HASH]
    assert cache.value == before


def test_actual_runtime_entry_follows_rebuilt_qb_limit_and_root(tmp_path, monkeypatch):
    import io
    import json

    from qb_parity_scenarios import Transport
    from test_metadata_callers import config_for

    monkeypatch.setenv("AB_MONITOR_AB_CONFIG", str(tmp_path / "absent.json"))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        monitor, owner = graph_for(runtime), runtime.upload_execution
        monitor.settings.qb_username = "fixture-user"
        monitor.settings.qb_password = "fixture-password"
        for name in ["first", "second"]:
            if name == "second":
                original = monitor.clients.qb
                runtime.configuration.patch_services({
                    "qb_url": "http://rebuilt.example.test",
                    "qb_username": "fixture-user", "qb_password": "fixture-password",
                })
                runtime.refresh_clients()
                assert monitor.clients.qb is not original
            root = (tmp_path / name).resolve()
            root.mkdir()
            monitor.settings.downloads_host = root
            body = json.dumps(
                [
                    {
                        "hash": HASH,
                        "name": "Show 01",
                        "content_path": "/downloads/Show/01.mkv",
                        "size": 10,
                        "state": "pausedDL", "save_path": "/downloads/Show", "added_on": 101,
                        "upspeed": 0, "dlspeed": 0,
                    }
                ]
            ).encode()
            transport = Transport([b"Ok.", body, body, body])
            monitor.clients.qb.opener = transport
            result = owner.upload_for_torrent(HASH, "01.mkv", 10, io.BytesIO(b"0123456789"))
            assert Path(result["target"]) == root / "Show/01.mkv"
            assert Path(result["target"]).read_bytes() == b"0123456789"
            assert runtime.upload_execution is owner
            paths = [
                __import__("urllib.parse", fromlist=["urlparse"]).urlparse(call["url"]).path for call in transport.calls
            ]
            assert paths == [
                "/api/v2/auth/login",
                "/api/v2/torrents/info",
                "/api/v2/torrents/info",
                "/api/v2/torrents/info",
            ]
            if name == "second":
                assert all(call["url"].startswith("http://rebuilt.example.test/") for call in transport.calls)
        monitor.settings.upload_max_bytes = 1
        with pytest.raises(ValueError, match="超过限制"):
            owner.upload_for_torrent(HASH, "01.mkv", 10, io.BytesIO(b"0123456789"))
        assert len(transport.calls) == 4
    finally:
        runtime.close()


def test_entry_record_failure_retains_backup_and_real_recovery_never_resumes_changed_media(tmp_path):
    import io

    runtime, _root, target, effects = prepare_runtime_media(tmp_path)
    installation = runtime.upload_installation
    update = installation.cache.update
    fail = [True]

    def failing(namespace, key, mutation):
        if namespace == "manual_uploads" and fail[0]:
            fail[0] = False
            raise OSError("fixture record write failed")
        return update(namespace, key, mutation)

    installation.cache.update = failing
    try:
        with pytest.raises(OSError, match="record write failed"):
            runtime.upload_execution.upload_for_torrent(HASH, "01.mkv", 10, io.BytesIO(b"0123456789"))
        assert target.read_bytes() == b"0123456789"
        backups = list(target.parent.glob(".01.mkv.abupl-backup-*"))
        assert len(backups) == 1 and backups[0].read_bytes() == b"old-original"
        assert list(installation.media_upload_journal_dir.glob("*.json"))
        assert not any(row[0] == "resume" for row in effects)
        before = effects.copy()
        assert installation.recover_interrupted_media_uploads() == 1
        assert effects == before
        assert target.read_bytes() == b"0123456789" and installation.manual_uploads()[str(target)]["size"] == 10
        assert not list(installation.media_upload_journal_dir.glob("*.json")) and not list(
            target.parent.glob(".01.mkv.abupl-backup-*")
        )
    finally:
        runtime.close()


def test_shared_entry_service_keeps_two_threads_configuration_and_cancellation_separate(tmp_path):
    import io
    import threading

    from ab_monitor.uploads.conflicts import UploadConflictService
    from ab_monitor.uploads.execution import UploadExecutionService
    from ab_monitor.uploads.finalization import UploadFinalizationService
    from ab_monitor.uploads.installation import UploadInstallationService
    from upload_installation_parity_scenarios import ManualCache

    barrier = threading.Barrier(2)
    active = {"lost": True, "healthy": True}
    results, errors = {}, {}
    roots = {name: (tmp_path / name).resolve() for name in active}
    for root in roots.values():
        root.mkdir()

    def name():
        return threading.current_thread().name

    def torrents():
        barrier.wait(3)
        if name() == "lost":
            active[name()] = False
        return [{"hash": HASH, "content_path": "/downloads/01.mkv", "size": 10, "state": "pausedDL"}]

    qb = SimpleNamespace(torrents=torrents, pause=lambda value: None)
    finalization = UploadFinalizationService(qb=lambda: qb)
    # The test synchronizes the first read only.
    finalization.pause_qb_tasks_for_media_replace = lambda hashes, **kwargs: list(hashes)
    installation = UploadInstallationService(
        cache=ManualCache(), root=lambda: roots[name()], verify_publication_tasks=lambda expected: None,
    )
    owner = UploadExecutionService(
        configuration=lambda: SimpleNamespace(downloads_host=roots[name()], path_aliases={}, upload_max_bytes=100),
        qb=lambda: qb,
        rss=lambda: None,
        planning=SimpleNamespace(),
        installation=installation,
        finalization=finalization,
        conflicts=UploadConflictService(lambda predicate: []),
        status=lambda n: None,
        ab_row=lambda n: {},
        candidates=lambda item, episode, episode_kind: [],
    )

    def check():
        if not active[name()]:
            raise InterruptedError("lost thread")

    def run():
        try:
            with external_execution(check):
                results[name()] = owner.upload_for_torrent(HASH, "01.mkv", 10, io.BytesIO(b"0123456789"))
        except Exception as error:
            errors[name()] = error

    threads = [threading.Thread(target=run, name=name) for name in active]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert all(not thread.is_alive() for thread in threads)
    assert set(errors) == {"lost"} and isinstance(errors["lost"], InterruptedError)
    assert set(results) == {"healthy"} and Path(results["healthy"]["target"]) == roots["healthy"] / "01.mkv"
    assert (roots["healthy"] / "01.mkv").read_bytes() == b"0123456789" and list(roots["lost"].iterdir()) == []


def test_isolated_child_executes_all_original_observations_without_old_imports(tmp_path):
    import os
    import subprocess

    root = Path(__file__).resolve().parents[1]
    script = """
import json,sys,tempfile
from pathlib import Path
from upload_execution_parity_scenarios import observations
import ab_monitor.uploads.execution as actual
assert Path(actual.__file__).resolve()==Path(sys.argv[1])/'backend/ab_monitor/uploads/execution.py'
with tempfile.TemporaryDirectory() as directory:result=observations(Path(directory))
assert result==json.loads((Path(sys.argv[1])/'tests/fixtures/upload_execution_original.json').read_text())
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
print('67 observations actual new owner; no old core')
"""
    child = subprocess.run(
        [sys.executable, "-c", script, str(root)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(root / "backend"), str(root / "tests")])},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    assert "67 observations actual new owner; no old core" in child.stdout


def test_actual_runtime_source_entry_uses_readonly_ab_context_and_real_installation(tmp_path):
    import io

    runtime, _root, target, effects = prepare_runtime_media(tmp_path, source=True)
    try:
        result = runtime.upload_execution.upload_for_source(
            {"torrent_id": 23}, "different-name.mkv", 10, io.BytesIO(b"0123456789")
        )
        assert (
            result["hash"] == SOURCE_HASH
            and result["source_type"] == "subscription"
            and result["_qb_finalize"]["torrent_hashes"] == [SOURCE_HASH]
        )
        assert Path(result["target"]) == target and target.read_bytes() == b"0123456789"
        assert runtime.upload_installation.manual_uploads()[str(target)]["filename"] == "different-name.mkv"
        assert [row[0] for row in effects] == ["rss", "torrents", "torrents", "torrents"]
    finally:
        runtime.close()


def test_concurrent_runtime_entries_serialize_installation_and_preserve_records(tmp_path):
    import io
    import threading

    runtime, root, target, effects = prepare_runtime_media(tmp_path)
    results, errors = [], []
    barrier = threading.Barrier(2)

    class Stream(io.BytesIO):
        def read(self, *args):
            barrier.wait(3)
            return super().read(*args)

    def run(data):
        try:
            results.append(
                runtime.upload_execution.upload_for_torrent(
                    HASH, "01.mkv", 10, Stream(data), overwrite=True, validation={"accepted_replace": True}
                )
            )
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=run, args=(data,)) for data in [b"1111111111", b"2222222222"]]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    try:
        assert all(not thread.is_alive() for thread in threads)
        assert len(results) == 1 and len(errors) == 1 and "发生变化" in str(errors[0])
        assert target.read_bytes() in {b"1111111111", b"2222222222"}
        assert runtime.upload_installation.manual_uploads()[str(target)]["validation"] == {"accepted_replace": True}
        assert all(result["_qb_finalize"]["torrent_hashes"] == [HASH] for result in results)
        assert not list(root.rglob("*.part")) and not list(
            runtime.upload_installation.media_upload_journal_dir.glob("*.json")
        )
        assert not list(target.parent.glob(".01.mkv.abupl-backup-*"))
        assert not any(row[0] in {"resume", "add"} for row in effects)
    finally:
        runtime.close()


def test_parent_commit_rejection_prevents_creation_of_upload_directory(tmp_path):
    import io

    from ab_monitor.capabilities.external import external_execution

    runtime, root, target, effects = prepare_runtime_media(tmp_path)
    # Force a new, absent target directory so mkdir is a visible effect.
    graph_for(runtime).clients.qb.torrents = lambda: [
        {"hash": HASH, "content_path": str(root / "New/01.mkv"), "size": 10, "state": "pausedDL"}
    ]
    commits = []

    def reject(callback):
        commits.append(callback)
        raise InterruptedError("parent commit rejected")

    try:
        with external_execution(lambda: None, reject), pytest.raises(InterruptedError, match="parent commit rejected"):
            runtime.upload_execution.upload_for_torrent(HASH, "01.mkv", 10, io.BytesIO(b"0123456789"))
        assert len(commits) == 1 and not (root / "New").exists()
        assert target.read_bytes() == b"old-original" and runtime.upload_installation.manual_uploads() == {}
        assert effects == []
    finally:
        runtime.close()


@pytest.mark.parametrize("route", ["/api/upload", "/api/upload-source", "/api/upload-episode"])
def test_authenticated_http_upload_reaches_new_owner_and_preserves_job_permissions(tmp_path, route):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.post(route, content=b"0123456789").status_code == 401
        assert (
            client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-password"}).status_code
            == 200
        )
        runtime, _root, target, effects = prepare_runtime_media(
            tmp_path, client.app.state.runtime, source=route == "/api/upload-source"
        )
        owner = client.get("/api/v1/auth/state").json()["user"]
        identity_for(runtime).create_user("viewer", "fixture-viewer-password", ["monitor.view"])
        item = {
            "id": 7,
            "title": "Show",
            "local": {
                "paths": [str(target.parent)],
                "files": [{"kind": "video", "completed": True, "episode": 1, "relative": "01.mkv", "name": "01.mkv"}],
            },
            "episode_statuses": [{"episode": 1, "status": "landed", "qb_tasks": [{"hash": HASH}]}],
        }
        runtime.repository.save_status({"items": [item]}, 1000)
        expected_hash = SOURCE_HASH if route == "/api/upload-source" else HASH
        params = {"hash": expected_hash, "filename": "01.mkv", "torrent_id": "23", "bangumi_id": "7", "episode": "1"}
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert (
            client.post(
                "/api/auth/login", json={"username": "viewer", "password": "fixture-viewer-password"}
            ).status_code
            == 200
        )
        refused = client.post(route, params={**params, "is_admin": "true"}, content=b"0123456789")
        assert refused.status_code == 403 and "权限不足" in refused.text
        assert effects == [] and target.read_bytes() == b"old-original"
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert (
            client.post("/api/auth/login", json={"username": "owner", "password": "fixture-password"}).status_code
            == 200
        )
        response = client.post(route, params=params, content=b"0123456789")
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["ok"] and result["background"] and "_qb_finalize" not in result
        assert target.read_bytes() == b"0123456789"
        job = jobs_for(runtime).get(result["job"]["id"])
        assert job["type"] == "upload_finalize" and job["owner_id"] == owner["id"] and job["cancelable"] is False
        assert job["payload"]["torrent_hashes"] == [expected_hash]
        assert job["payload"]["expected_tasks"] == {expected_hash: expected_task_receipt(target)}
        assert not any(row[0] == "resume" for row in effects)



def test_source_upload_rejects_same_torrent_in_a_padded_sibling_directory(tmp_path):
    import io

    root = tmp_path / "media"
    root.mkdir()
    owner, trace, _cache = make(root, {})
    qb = owner._qb()
    original_torrents = qb.torrents

    def torrents():
        rows = original_torrents()
        rows[0]["save_path"] = "/downloads/Show "
        rows[0]["content_path"] = "/downloads/Show /01.mkv"
        return rows

    qb.torrents = torrents
    with pytest.raises(ValueError, match="另一个保存目录"):
        owner.upload_for_source(
            {"bangumi_id": 7, "episode": 1}, "01.mkv", 10, io.BytesIO(b"0123456789")
        )
    assert not list(root.iterdir())
    assert not any(row[0] in {"add_torrent", "pause", "resume"} for row in trace)


def test_source_upload_refuses_metadata_for_different_torrent_before_touching_media(tmp_path):
    import io

    root = tmp_path / "media"
    show = root / "Show"
    show.mkdir(parents=True)
    old_media = show / "01.mkv"
    old_media.write_bytes(b"keep me")
    from upload_planning_parity_scenarios import encode

    torrent = encode({b"info": {b"name": b"01.mkv", b"length": 10, b"private": 1}})
    owner, trace, _ = make(root, {"torrent_bytes": torrent, "save_path": str(show)})
    with pytest.raises(ValueError, match="种子标识"):
        owner.upload_for_source({"torrent_id": 7}, "01.mkv", 10, stream=io.BytesIO(b"0123456789"))
    assert old_media.read_bytes() == b"keep me"
    assert not {"torrents", "pause", "add_torrent"}.intersection(row[0] for row in trace)



@pytest.mark.parametrize("linked_file", ["symbolic", "hard"])
def test_source_upload_validates_unselected_torrent_files_before_seeding(tmp_path, linked_file):
    import hashlib
    import io
    import os

    from upload_planning_parity_scenarios import encode

    root = tmp_path / "media"
    season = root / "Show" / "Season"
    season.mkdir(parents=True)
    other = root / "Other"
    other.mkdir()
    other_file = other / "02.mkv"
    other_file.write_bytes(b"other library")
    linked_path = season / "02.mkv"
    if linked_file == "symbolic":
        linked_path.symlink_to(other_file)
    else:
        os.link(other_file, linked_path)
    info = {b"name": b"Season", b"files": [
        {b"path": [b"01.mkv"], b"length": 10},
        {b"path": [b"02.mkv"], b"length": 10},
    ]}
    digest = hashlib.sha1(encode(info), usedforsecurity=False).hexdigest()
    owner, trace, _ = make(root, {
        "save_path": "/downloads/Show", "torrent_bytes": encode({b"info": info}), "source_hash": digest,
    })
    with pytest.raises(ValueError, match="链接"):
        owner.upload_for_source({"torrent_id": 7}, "01.mkv", 10, stream=io.BytesIO(b"0123456789"))
    assert other_file.read_bytes() == b"other library"
    assert not (season / "01.mkv").exists()
    assert not {"torrents", "pause", "add_torrent"}.intersection(row[0] for row in trace)


def test_source_registration_checks_that_the_installed_file_still_owns_the_path(tmp_path, monkeypatch):
    import io

    root = tmp_path / "media"
    show = root / "Show"
    show.mkdir(parents=True)
    target = show / "01.mkv"
    owner, trace, _ = make(root, {"save_path": str(show), "missing_qb": True})
    install = owner.installation.install_uploaded_media

    def replace_after_install(*args, **kwargs):
        install(*args, **kwargs)
        foreign = show / "other-video.mkv"
        foreign.write_bytes(b"someone else's file")
        foreign.replace(target)

    monkeypatch.setattr(owner.installation, "install_uploaded_media", replace_after_install)
    with pytest.raises(ValueError, match="目标文件在提交做种前已改变"):
        owner.upload_for_source({"torrent_id": 7}, "01.mkv", 10, stream=io.BytesIO(b"0123456789"))
    assert target.read_bytes() == b"someone else's file"
    assert not any(row[0] == "add_torrent" for row in trace)


@pytest.mark.parametrize("recover", [False, True])
def test_episode_upload_retains_canonical_subscription_and_episode_in_recovery(tmp_path, monkeypatch, recover):
    import io

    root = tmp_path / "media"
    root.mkdir()
    owner, _trace, cache = make(root, {})
    owner._ab_row = lambda _: {"id": 7, "save_path": "/downloads/Show"}
    if recover:
        original = owner.installation.record_manual_upload

        def interrupt(*_args, **_kwargs):
            raise RuntimeError("simulated record write failure")

        monkeypatch.setattr(owner.installation, "record_manual_upload", interrupt)
    kwargs = {
        "bangumi_id": 1_000_000_005, "episode": 1.5, "episode_kind": "sp",
        "filename": "manual.mkv", "content_length": 10, "stream": io.BytesIO(b"0123456789"),
        "conflict_policy": "keep_both",
    }
    if recover:
        with pytest.raises(RuntimeError, match="record write failure"):
            owner.upload_for_episode_file(**kwargs)
        monkeypatch.setattr(owner.installation, "record_manual_upload", original)
        owner.installation.recover_interrupted_media_uploads()
    else:
        owner.upload_for_episode_file(**kwargs)
    [media] = (root / "Show").glob("*.mkv")
    record = cache.value[str(media)]
    assert (record["binding"]["subscription_id"], record["binding"]["episode"], record["binding"]["episode_kind"]) == (7, 1.5, "sp")


@pytest.mark.parametrize("change", ["before_pause", "before_publication", "restarted", "before_rollback", "already_stopped", "none"])
def test_replacement_only_controls_the_original_qb_task(tmp_path, monkeypatch, change):
    import io

    root = tmp_path / "media"
    show = root / "Show"
    show.mkdir(parents=True)
    target = show / "01.mkv"
    target.write_bytes(b"original!!")
    owner, trace, _cache = make(root, {})
    qb = owner._qb()
    task = {
        "hash": HASH, "name": "Show", "added_on": 101, "save_path": "/downloads/Show",
        "content_path": "/downloads/Show/01.mkv", "size": 10,
        "state": "pausedUP" if change == "already_stopped" else "uploading",
        "upspeed": 0, "dlspeed": 0,
    }

    def pause(digest):
        trace.append(["pause", digest, task["added_on"]])
        task["state"] = "pausedUP"

    def resume(digest):
        trace.append(["resume", digest, task["added_on"]])

    def read():
        return [task.copy()]

    monkeypatch.setattr(qb, "torrents", read)
    monkeypatch.setattr(qb, "pause", pause)
    monkeypatch.setattr(qb, "resume", resume)
    original_write = owner._write_input

    def write(*args):
        written = original_write(*args)
        if change == "before_pause":
            task["added_on"] = 102
        return written

    monkeypatch.setattr(owner, "_write_input", write)
    sync = owner.installation.files.sync_file

    def before_publish(path):
        sync(path)
        if change == "before_publication":
            task["added_on"] = 102
        elif change == "restarted":
            task["state"] = "uploading"
        elif change in {"before_rollback", "already_stopped", "none"}:
            if change == "before_rollback":
                task["added_on"] = 102
            raise OSError("staging failed")

    monkeypatch.setattr(owner.installation.files, "sync_file", before_publish)

    with pytest.raises(ValueError if change in {"before_pause", "before_publication", "restarted"} else OSError):
        owner.upload_for_torrent(HASH, target.name, 10, io.BytesIO(b"0123456789"))

    assert target.read_bytes() == b"original!!"
    effects = [row for row in trace if row[0] in {"pause", "resume"}]
    expected = [] if change in {"before_pause", "already_stopped"} else [["pause", HASH, 101]]
    if change == "none":
        expected.append(["resume", HASH, 101])
    assert effects == expected


@pytest.mark.parametrize("same_file", [False, True])
def test_episode_replacement_controls_only_qb_tasks_using_the_target(tmp_path, same_file):
    import io

    root = tmp_path / "media"
    show = root / "Show"
    show.mkdir(parents=True)
    target = show / "existing.mkv"
    target.write_bytes(b"original!!")
    opts = {"existing": True, "qb_state": "uploading"}
    if same_file:
        opts["content_path"] = str(target)
    owner, trace, _cache = make(root, opts)
    result = owner.upload_for_episode_file(7, 1, "01.mkv", 10, stream=io.BytesIO(b"0123456789"))

    assert target.read_bytes() == b"0123456789"
    assert [row for row in trace if row[0] in {"pause", "resume"}] == ([["pause", HASH]] if same_file else [])
    assert result["_qb_finalize"]["torrent_hashes"] == ([HASH] if same_file else [])


@pytest.mark.parametrize("failure", ["backup", "enqueue", "commit"])
def test_http_upload_recovery_submits_owned_finalization_once(tmp_path, monkeypatch, failure):
    import threading

    from ab_monitor.main import create_app
    from ab_monitor.worker import Worker
    from ab_monitor.worker_scheduling.periodic import MaintenanceLane, PeriodicSpec
    from fastapi.testclient import TestClient

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        user = client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-password"})
        assert user.status_code == 200
        actor = client.get("/api/v1/auth/state").json()["user"]
        runtime, _root, target, _effects = prepare_runtime_media(tmp_path, client.app.state.runtime)
        installation = runtime.upload_installation
        publish = installation.files.publish_exclusive

        write_journal = installation.write_media_upload_journal
        submit = installation._submit_finalization

        def fail_backup(source, destination):
            if failure == "backup" and source == target:
                raise OSError("backup interrupted")
            publish(source, destination)

        def fail_enqueue(receipt):
            if failure == "enqueue":
                raise OSError("queue temporarily unavailable")
            return submit(receipt)

        def fail_commit(path, journal):
            if failure == "commit" and journal["phase"] == "committed":
                raise OSError("journal commit interrupted")
            write_journal(path, journal)

        monkeypatch.setattr(installation.files, "publish_exclusive", fail_backup)
        monkeypatch.setattr(installation, "_submit_finalization", fail_enqueue)
        monkeypatch.setattr(installation, "write_media_upload_journal", fail_commit)
        response = client.post("/api/upload", params={"hash": HASH, "filename": "01.mkv"}, content=b"0123456789")
        assert response.status_code == 400
        assert target.read_bytes() == (b"old-original" if failure == "backup" else b"0123456789")
        before = client.get("/api/v1/jobs").json()["jobs"]
        finals = [job for job in before if job["type"] == "upload_finalize"]
        jobs = jobs_for(runtime)
        if failure == "commit":
            assert len(finals) == 1
            identifier = finals[0]["id"]
            claim = jobs.claim(identifier, "upload_finalize")
            assert claim is not None
            jobs.complete(identifier, token=claim.token, message="verification completed")
        else:
            assert not finals

        monkeypatch.setattr(installation.files, "publish_exclusive", publish)
        monkeypatch.setattr(installation, "_submit_finalization", submit)
        monkeypatch.setattr(installation, "write_media_upload_journal", write_journal)
        worker = Worker.__new__(Worker)
        worker.runtime = runtime
        worker._next_upload_recovery = 0.0
        worker._upload_recovery_cursor = ""
        lane = MaintenanceLane(
            runtime.repository, "upload-recovery-test", threading.Event(),
            (PeriodicSpec("upload_recovery", worker.recover_pending_upload),),
        )
        try:
            assert lane.tick()
            lane.join(3)
            assert lane.snapshot()["errors"] == {}
        finally:
            lane.stop()
            lane.join(1)
        assert not list(installation.media_upload_journal_dir.glob("*.json"))
        assert target.read_bytes() == b"0123456789"

        finals = [job for job in client.get("/api/v1/jobs").json()["jobs"] if job["type"] == "upload_finalize"]
        assert len(finals) == 1
        if failure == "commit":
            assert finals[0]["id"] == identifier and finals[0]["status"] == "succeeded"
        stored = jobs.get(finals[0]["id"])
        assert stored["owner_id"] == actor["id"]
        assert stored["payload"]["expected_tasks"] == {HASH: expected_task_receipt(target)}


@pytest.mark.parametrize("failure", ["not_added", "added_before_timeout", "foreign", "enqueue", "metadata", "delayed_visibility"])
def test_http_source_upload_recovers_registration_and_verification(tmp_path, monkeypatch, failure):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-password"}).status_code == 200
        runtime, _root, target, _effects = prepare_runtime_media(tmp_path, client.app.state.runtime, source=True)
        qb = graph_for(runtime).clients.qb
        tasks = [{
            "hash": SOURCE_HASH, "save_path": "/downloads/Show", "content_path": "",
            "state": "pausedDL", "added_on": 101, "size": 0, "upspeed": 0, "dlspeed": 0,
        }] if failure == "metadata" else []
        attempts = []
        removed = []
        hidden_reads = 0
        installer = runtime.upload_installation
        submit = installer._submit_finalization

        def attach(data, name, path, *, tag=None):
            nonlocal hidden_reads
            assert bool(tag) == (failure != "metadata")
            attempts.append(tag)
            if failure in {"added_before_timeout", "enqueue", "metadata", "delayed_visibility"} or len(attempts) > 1:
                tasks[:] = [{
                    "hash": SOURCE_HASH, "save_path": path, "content_path": str(target),
                    "state": "pausedUP", "added_on": 101, "tags": tag, "size": 10,
                }]
            if failure == "delayed_visibility":
                hidden_reads = 2
            elif len(attempts) == 1 and failure != "enqueue":
                raise OSError("qB add interrupted")
            return "Ok."

        def inventory():
            nonlocal hidden_reads
            if hidden_reads:
                hidden_reads -= 1
                return []
            return [row.copy() for row in tasks]

        def queue_unavailable(receipt):
            assert receipt["expected_tasks"] == {SOURCE_HASH: expected_task_receipt(target)}
            raise OSError("queue unavailable")

        if failure == "enqueue":
            monkeypatch.setattr(installer, "_submit_finalization", queue_unavailable)

        monkeypatch.setattr(qb, "torrents", inventory)
        monkeypatch.setattr(qb, "add_torrent_bytes", attach)
        monkeypatch.setattr(qb, "delete_tag_definition", removed.append, raising=False)
        reply = client.post("/api/upload-source", params={"torrent_id": 23, "filename": "01.mkv"}, content=b"0123456789")
        assert reply.status_code == (200 if failure == "delayed_visibility" else 400), reply.text
        assert target.read_bytes() == b"0123456789"
        if failure == "enqueue":
            assert not removed and len(attempts) == 1
            # Proof is already journaled. Recovery can finish if the tag is gone.
            tasks[0]["tags"] = ""
            monkeypatch.setattr(installer, "_submit_finalization", submit)
        if failure == "foreign":
            tasks.append({
                "hash": SOURCE_HASH, "save_path": "/downloads/Show", "content_path": str(target),
                "state": "pausedUP", "added_on": 102, "tags": "other",
            })
            assert installer.recover_interrupted_media_uploads() == 0
            assert list(installer.media_upload_journal_dir.glob("*.json"))
            assert len(attempts) == 1 and not removed
            assert not client.get("/api/v1/jobs").json()["jobs"]
            tasks.clear()
        assert installer.recover_interrupted_media_uploads() == (0 if failure == "delayed_visibility" else 1)
        assert installer.recover_interrupted_media_uploads() == 0
        assert len(attempts) == (2 if failure in {"not_added", "foreign"} else 1)
        assert len(set(attempts)) == 1
        assert removed == ([] if failure == "metadata" else [attempts[0]])
        jobs = client.get("/api/v1/jobs").json()["jobs"]
        assert len(jobs) == 1
        job = jobs_for(runtime).get(jobs[0]["id"])
        assert job["payload"]["expected_tasks"] == {SOURCE_HASH: expected_task_receipt(target)}


def test_http_source_upload_refuses_task_that_appears_before_publication(tmp_path, monkeypatch):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-password"}).status_code == 200
        runtime, _root, target, effects = prepare_runtime_media(tmp_path, client.app.state.runtime, source=True)
        qb = graph_for(runtime).clients.qb
        installer = runtime.upload_installation
        active = []
        sync_file = installer.files.sync_file

        def sync_and_insert(path):
            sync_file(path)
            active.append({
                "hash": SOURCE_HASH, "save_path": "/downloads/Show", "content_path": str(target),
                "state": "uploading", "added_on": 102, "size": 10,
            })

        monkeypatch.setattr(qb, "torrents", lambda: active.copy())
        monkeypatch.setattr(installer.files, "sync_file", sync_and_insert)
        reply = client.post("/api/upload-source", params={"torrent_id": 23, "filename": "01.mkv"}, content=b"0123456789")
        assert reply.status_code == 400 and "qB 任务已出现" in reply.json()["error"]
        assert target.read_bytes() == b"old-original"
        assert not list(installer.media_upload_journal_dir.glob("*.json"))
        assert not any(effect[0] in {"pause", "add", "resume"} for effect in effects)


@pytest.mark.parametrize("interruption", ["none", "expired", "unlink_failed"])
def test_resumable_source_background_recovery_uses_the_upload_session_job(tmp_path, monkeypatch, interruption):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver", raise_server_exceptions=False) as client:
        origin = {"Origin": "http://testserver"}
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "fixture-password",
        }).status_code == 200
        runtime, _root, target, _effects = prepare_runtime_media(tmp_path, client.app.state.runtime, source=True)
        qb = graph_for(runtime).clients.qb
        attempts = []
        tasks = []

        def attach(data, name, path, *, tag=None):
            attempts.append(tag)
            tasks.append({
                "hash": SOURCE_HASH, "save_path": path, "content_path": str(target),
                "state": "pausedUP", "added_on": 101, "tags": tag, "size": 10,
            })
            raise OSError("qB accepted the registration but the response was lost")

        monkeypatch.setattr(qb, "torrents", lambda: [task.copy() for task in tasks])
        monkeypatch.setattr(qb, "add_torrent_bytes", attach)
        monkeypatch.setattr(qb, "delete_tag_definition", lambda tag: tasks[0].update(tags=""), raising=False)
        pre = client.post("/api/upload-preflight", headers=origin, json={
            "mode": "source", "torrent_id": 23, "filename": "01.mkv", "content_length": 10,
        })
        assert pre.status_code == 200, pre.text
        created = client.post(
            "/api/v1/uploads",
            headers=origin,
            json={"filename": "01.mkv", "total_size": 10, "metadata": {
                "mode": "source", "torrent_id": 23, "target_version": pre.json()["target_version"],
            }},
        )
        upload_id = created.json()["upload"]["id"]
        endpoint = f"/api/v1/uploads/{upload_id}"
        assert client.put(f"{endpoint}/chunks?index=0", content=b"0123456789", headers=origin).status_code == 200
        body = {"metadata": {"mode": "source", "torrent_id": 23}}
        assert client.post(f"{endpoint}/complete", headers=origin, json=body).status_code == 500
        inode = target.stat().st_ino
        owner_id = client.get("/api/v1/auth/state").json()["user"]["id"]
        row = runtime.repository.get_upload(upload_id, owner_id)
        part = Path(row["temp_path"])
        assert part.exists() and runtime.repository.active_upload_stats(owner_id) == (1, 10)
        if interruption == "expired":
            assert client.app.state.uploads.cleanup_stale_uploads(max_age_seconds=-1) == 1
            assert runtime.repository.get_upload(upload_id, owner_id)["state"] == "expired"
            assert not part.exists()
        if interruption == "unlink_failed":
            unlink = Path.unlink

            def unavailable(path, *args, **kwargs):
                if path == part:
                    raise OSError("temporary part cleanup failure")
                return unlink(path, *args, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(Path, "unlink", unavailable)
                assert runtime.upload_installation.recover_interrupted_media_uploads() == 0
            assert part.exists()
            assert runtime.repository.get_upload(upload_id, owner_id)["state"] == "completed"
            assert list(runtime.upload_installation.media_upload_journal_dir.glob("*.json"))
        assert runtime.upload_installation.recover_interrupted_media_uploads() == 1
        assert runtime.repository.get_upload(upload_id, owner_id)["state"] == "completed"
        assert runtime.repository.active_upload_stats(owner_id) == (0, 0)
        assert not part.exists()
        assert len(attempts) == 1 and tasks[0]["tags"] == ""
        before = client.get("/api/v1/jobs").json()["jobs"]
        assert len(before) == 1
        job = jobs_for(runtime).get(before[0]["id"])
        assert job["payload"]["upload_session_id"] == upload_id
        assert job["payload"]["expected_tasks"] == {SOURCE_HASH: expected_task_receipt(target)}
        reply = client.post(f"{endpoint}/complete", headers=origin, json=body)
        assert reply.status_code == 200, reply.text
        assert reply.json()["result"]["job"]["id"] == before[0]["id"]
        assert target.stat().st_ino == inode and len(attempts) == 1
        assert client.post(f"{endpoint}/complete", headers=origin, json=body).json() == reply.json()


def test_upload_keeps_a_staging_path_replaced_while_pausing_qb(tmp_path, monkeypatch):
    import io

    root = (tmp_path / "media").resolve()
    target = root / "Show/01.mkv"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"original!!")
    owner, _trace, _cache = make(root, {})
    pause = owner.finalization.pause_qb_tasks_for_media_replace
    changed_paths = []

    def change_after_pause(*args, **kwargs):
        result = pause(*args, **kwargs)
        stage, = target.parent.glob("*.part")
        replacement = target.with_name(".external")
        replacement.write_bytes(b"other-file")
        replacement.replace(stage)
        changed_paths.append(stage)
        return result

    monkeypatch.setattr(owner.finalization, "pause_qb_tasks_for_media_replace", change_after_pause)
    with pytest.raises(RuntimeError, match="temporary changed"):
        owner.upload_for_torrent(HASH, target.name, 10, io.BytesIO(b"0123456789"))
    assert target.read_bytes() == b"original!!"
    assert changed_paths[0].read_bytes() == b"other-file"
    assert not list(owner.installation.media_upload_journal_dir.glob("*.json"))


@pytest.mark.parametrize("interruption", ["interrupted", "path_replaced", "already_exists", "after_sync"])
def test_upload_only_cleans_partial_files_owned_by_this_request(tmp_path, monkeypatch, interruption):
    import io

    root = (tmp_path / "media").resolve()
    target = root / "Show/01.mkv"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"original!!")
    owner, _trace, _cache = make(root, {})
    path = target.with_name(".fixture.part")
    monkeypatch.setattr(owner, "_temporary", lambda _target: path)

    def replace_stage():
        foreign = target.with_name(".external")
        foreign.write_bytes(b"foreign")
        foreign.replace(path)

    class Stream(io.BytesIO):
        def read(self, *args):
            if interruption == "path_replaced":
                replace_stage()
                raise OSError("request interrupted")
            return super().read(*args)

    if interruption == "already_exists":
        path.write_bytes(b"foreign")
    if interruption == "after_sync":
        original_sync = owner.installation.files.sync_stream

        def sync_after_change(handle):
            original_sync(handle)
            replace_stage()

        monkeypatch.setattr(owner.installation.files, "sync_stream", sync_after_change)

    exception = RuntimeError if interruption == "after_sync" else OSError
    stream = Stream(b"short" if interruption == "interrupted" else b"0123456789")
    with pytest.raises(exception):
        owner.upload_for_torrent(HASH, target.name, 10, stream)

    assert target.read_bytes() == b"original!!"
    if interruption == "interrupted":
        assert not path.exists()
    else:
        assert path.read_bytes() == b"foreign"
    assert not list(owner.installation.media_upload_journal_dir.glob("*.json"))
