from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution, external_execution
from runtime_test_support import graph_for, jobs_for
from upload_finalization_parity_scenarios import HASH, OTHER, Clock, Qb

ROOT = Path(__file__).resolve().parents[1]


class ControlledExecution(ContextExternalExecution):
    def __init__(self, clock):
        self.clock = clock

    def wait(self, seconds):
        self.checkpoint()
        self.clock.wait(seconds)
        self.checkpoint()


def old_or_new(qb, clock):
    if importlib.util.find_spec("ab_monitor.uploads.finalization") is not None:
        from ab_monitor.uploads.finalization import UploadFinalizationService

        return UploadFinalizationService(qb=lambda: qb, monotonic=clock.monotonic, execution=ControlledExecution(clock))
    import ab_bangumi_monitor as core

    owner = core.Monitor.__new__(core.Monitor)
    owner.qb = qb
    core.time = SimpleNamespace(monotonic=clock.monotonic, sleep=clock.wait)
    return owner


def check_for(active):
    def check():
        if not active[0]:
            raise InterruptedError("upload execution lost")

    return check


def test_revoked_pause_cannot_stop_downloader_tasks():
    trace = []
    clock = Clock()
    owner = old_or_new(Qb("pause-ready", trace), clock)
    active = [True]
    with pytest.raises(InterruptedError), external_execution(check_for(active)):
        active[0] = False
        owner.pause_qb_tasks_for_media_replace([HASH])
    assert trace == []


def test_late_verification_response_cannot_resume_or_force_start():
    trace = []
    clock = Clock()
    qb = Qb("finish-ready", trace)
    active = [True]
    read = qb.torrents

    def late():
        value = read()
        active[0] = False
        return value

    qb.torrents = late
    owner = old_or_new(qb, clock)
    with pytest.raises(InterruptedError), external_execution(check_for(active)):
        owner.finish_qb_media_replace([HASH])
    assert trace == [["recheck", HASH], ["torrents"]]


def test_failed_pause_after_lost_execution_cannot_run_compensating_resume():
    trace = []
    clock = Clock()
    qb = Qb("pause-ready", trace)
    active = [True]
    pause = qb.pause

    def late(torrent_hash):
        pause(torrent_hash)
        if torrent_hash == OTHER:
            active[0] = False
            raise OSError("late pause failure")

    qb.pause = late
    owner = old_or_new(qb, clock)
    with pytest.raises(InterruptedError), external_execution(check_for(active)):
        owner.pause_qb_tasks_for_media_replace([HASH, OTHER])
    assert trace == [["pause", HASH], ["pause", OTHER]]


def test_revoked_unchanged_file_cleanup_cannot_resume_task(tmp_path):
    trace = []
    clock = Clock()
    owner = old_or_new(Qb("finish-ready", trace), clock)
    active = [True]
    with pytest.raises(InterruptedError), external_execution(check_for(active)):
        active[0] = False
        owner.resume_qb_if_media_unchanged([HASH], tmp_path / "absent.mkv", False, None)
    assert trace == []


def test_thirty_original_qb_and_media_effects_are_preserved(tmp_path):
    import json

    from upload_finalization_parity_scenarios import observations

    expected = json.loads((ROOT / "tests/fixtures/upload_finalization_original.json").read_text())
    assert observations(old_or_new, tmp_path) == expected


@pytest.mark.parametrize("added_on", [None, 100, 101])
def test_actual_runtime_upload_worker_binds_new_finalization_owner(tmp_path, added_on):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        owner = runtime.upload_finalization
        adapter = runtime.job_execution._upload_finalize.__self__
        assert adapter._finalize.__self__ is owner
        trace = []
        clock = Clock()
        owner._qb = lambda: Qb("finalize-ready", trace)
        owner._monotonic = clock.monotonic
        owner.execution = ControlledExecution(clock)
        refreshes = []
        adapter._refresh = lambda **options: refreshes.append(options)
        jobs = jobs_for(runtime)
        payload = {"torrent_hashes": [HASH], "save_path": "/downloads/Show", "reannounce": True}
        if added_on is not None:
            payload["expected_tasks"] = {HASH: {"added_on": added_on, "save_path": "/downloads/Show"}}
        identifier = jobs.submit(
            JobSubmission(
                job_type="upload_finalize",
                title="Show",
                actor=JobActor(user_id="owner"),
                payload=payload,
                extra={"cancelable": False},
            )
        ).job["id"]
        runtime.job_execution.run_upload_finalize_job(identifier)
        result = jobs.get(identifier)
        if added_on == 100:
            assert result["status"] == "failed"
            assert "qB task generation" in result["result"]["warnings"][0]
            assert trace == [["torrents"]]
            assert refreshes == [{"force_refresh": False}]
            return
        assert result["status"] == "succeeded" and result["percent"] == 100
        assert result["result"]["message"] == "文件已落盘，qB 校验完成并恢复做种。"
        assert trace == [
            ["torrents"],
            ["torrents"],
            ["recheck", HASH],
            ["torrents"],
            ["resume", HASH],
            ["torrents"],
            ["force_start", HASH, True],
            ["torrents"],
            ["reannounce", HASH],
        ]
        assert refreshes == [{"force_refresh": False}]
    finally:
        runtime.close()


@pytest.mark.parametrize(
    "source",
    [
        "def build_runtime():\n return monitor.finalize_uploaded_qb_media",
        "def build_runtime():\n alias=monitor\n return alias.finish_qb_media_replace",
        'def build_runtime():\n return getattr(monitor,"pause_qb_tasks_for_media_replace")',
        'from operator import attrgetter\ndef build_runtime():\n return attrgetter("monitor.resume_qb_if_media_unchanged")',
        "class ModernMonitor:\n def _finalize_uploaded_qb_media_impl(self, hashes):\n  return []",
        "class ModernMonitor:\n finish_qb_media_replace=lambda self,hashes: []",
    ],
)
def test_gate_rejects_old_finalization_owner_even_in_composition(tmp_path, source):
    import runpy

    gate = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    path = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    path.parent.mkdir(parents=True)
    path.write_text(source)
    violations = gate["find_violations"](path, tmp_path)
    assert any("upload" in row for row in violations), violations


def test_gate_verifies_compatibility_finalizer_is_only_a_fixed_forwarder(tmp_path):
    import runpy

    gate = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    inspect = gate["upload_finalization_ownership_violations"]
    assert inspect(ROOT) == []
    source = (ROOT / "ab_bangumi_monitor.py").read_text()
    assert "return self.upload_finalization.finish_qb_media_replace(torrent_hashes)" in source
    (tmp_path / "ab_bangumi_monitor.py").write_text(
        source.replace(
            "return self.upload_finalization.finish_qb_media_replace(torrent_hashes)",
            "return self.qb.resume(list(torrent_hashes)[0])",
        )
    )
    assert any("duplicate upload finalization owner" in row for row in inspect(tmp_path))


@pytest.mark.parametrize("outcome", ["success", "error"])
@pytest.mark.parametrize("point", ["torrents", "pre_recheck_inventory", "recheck", "resume", "force_start", "reannounce"])
def test_actual_worker_cannot_act_on_late_qb_result_after_reclaim_and_query_is_responsive(tmp_path, point, outcome):
    import threading

    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    owner = runtime.upload_finalization
    trace = []
    clock = Clock()
    qb = Qb("finalize-ready", trace)
    owner._qb = lambda: qb
    owner._monotonic = clock.monotonic
    owner.execution = ControlledExecution(clock)
    refreshes = []
    adapter = runtime.job_execution._upload_finalize.__self__
    adapter._refresh = lambda **options: refreshes.append(options)
    jobs = jobs_for(runtime)
    identifier = jobs.submit(
        JobSubmission(
            job_type="upload_finalize",
            title="Show",
            actor=JobActor(user_id="owner"),
            payload={"torrent_hashes": [HASH], "save_path": "/downloads/Show", "reannounce": True},
            extra={"cancelable": False},
        )
    ).job["id"]
    entered = threading.Event()
    release = threading.Event()
    errors = []
    observed = []
    method = "torrents" if point == "pre_recheck_inventory" else point
    operation = getattr(qb, method)

    def blocked(*args, **options):
        value = operation(*args, **options)
        if point == "pre_recheck_inventory" and qb.reads == 1:
            return value
        entered.set()
        assert release.wait(5)
        if outcome == "error":
            raise OSError("late qB failure")
        return value

    setattr(qb, method, blocked)

    def run():
        try:
            runtime.job_execution.run_upload_finalize_job(identifier)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    query = threading.Thread(target=lambda: observed.append(jobs.get(identifier)))
    thread.start()
    try:
        assert entered.wait(3)
        query.start()
        query.join(1)
        assert not query.is_alive(), "qB I/O held the task-store lock"
        assert observed[0]["status"] == "running" and observed[0]["percent"] == 74
        with pytest.raises(ValueError, match="qB 校验阶段不可取消"):
            jobs.job_action({"job_id": identifier, "action": "cancel"}, JobActor(user_id="owner"))
        old = observed[0]["exec_token"]
        jobs.recover_after_restart(requeue=True)
        new = jobs.claim(identifier)
        assert new.ok and new.token != old
        before = list(trace)
    finally:
        release.set()
        thread.join(5)
        if query.ident:
            query.join(2)
    try:
        assert not thread.is_alive() and errors == []
        assert trace == before and refreshes == [], "lost executor continued qB action/refresh"
        result = jobs.get(identifier)
        assert result["status"] == "running" and result["exec_token"] == new.token
        assert not result.get("result") and not result.get("completed_at")
    finally:
        runtime.close()


def test_scoped_checks_are_isolated_between_actual_threads_and_restore_after_failure():
    import threading

    from ab_monitor.uploads.finalization import UploadFinalizationService

    barrier = threading.Barrier(2)
    clocks = {name: Clock() for name in ["lost", "healthy"]}
    traces = {name: [] for name in clocks}
    providers = {name: Qb("finalize-ready", traces[name]) for name in clocks}
    active = {"lost": True, "healthy": True}
    errors = {}
    results = {}
    for name, qb in providers.items():
        original = qb.torrents

        def read(name=name, original=original):
            value = original()
            if providers[name].reads == 1:
                barrier.wait(3)
                if name == "lost":
                    active[name] = False
            return value

        qb.torrents = read

    def current():
        return threading.current_thread().name

    class Execution(ContextExternalExecution):
        def wait(self, seconds):
            clocks[current()].wait(seconds)

    owner = UploadFinalizationService(
        qb=lambda: providers[current()], monotonic=lambda: clocks[current()].value, execution=Execution()
    )

    def run(name):
        def check():
            if not active[name]:
                raise InterruptedError(name)

        try:
            results[name] = owner.finalize_uploaded_qb_media([HASH], execution_check=check)
        except Exception as exc:
            errors[name] = exc
        # The failed call must release its own scoped check as well.
        if name == "lost":
            results["restored"] = owner.finalize_uploaded_qb_media([])

    threads = [threading.Thread(target=run, args=(name,), name=name) for name in clocks]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert all(not thread.is_alive() for thread in threads)
    assert set(errors) == {"lost"} and isinstance(errors["lost"], InterruptedError)
    assert results == {"healthy": [], "restored": []}
    assert traces["lost"] == [["torrents"]]
    assert traces["healthy"] == [
        ["torrents"],
        ["torrents"],
        ["recheck", HASH],
        ["torrents"],
        ["resume", HASH],
        ["torrents"],
        ["force_start", HASH, True],
    ]


def test_service_is_independent_in_child_process_and_uses_real_media_identity(tmp_path):
    import os
    import subprocess
    import sys

    program = """
import sys
from pathlib import Path
from upload_finalization_parity_scenarios import Clock,Qb,HASH
from test_upload_finalization_domain import old_or_new
root=Path(sys.argv[1]).resolve();media=Path(sys.argv[2]);media.write_bytes(b'actual-media')
trace=[];owner=old_or_new(Qb('finalize-ready',trace),Clock())
assert owner.finalize_uploaded_qb_media([HASH])==[]
identity=owner.media_file_identity(media)
owner.resume_qb_if_media_unchanged([HASH],media,True,identity)
assert media.read_bytes()==b'actual-media' and trace[-1]==['resume',HASH]
assert Path(sys.modules['ab_monitor.uploads.finalization'].__file__).resolve()==root/'backend/ab_monitor/uploads/finalization.py'
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
"""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "backend"), str(ROOT / "tests")])}
    result = subprocess.run(
        [sys.executable, "-c", program, str(ROOT), str(tmp_path / "Show.mkv")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_actual_runtime_finalizer_follows_rebuilt_qb_and_configuration(tmp_path, monkeypatch):
    import json

    from ab_monitor.integrations.legacy import build_runtime
    from qb_parity_scenarios import Transport
    from test_metadata_callers import config_for

    monkeypatch.setenv("AB_MONITOR_AB_CONFIG", str(tmp_path / "absent-config.json"))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        graph_for(runtime).settings.qb_username = "fixture-user"
        graph_for(runtime).settings.qb_password = "fixture-password"
        owner = runtime.upload_finalization
        original = graph_for(runtime).clients.qb
        paused = json.dumps([{"hash": HASH, "state": "pausedUP", "upspeed": 0, "dlspeed": 0}]).encode()
        first = Transport([b"Ok.", b"", paused])
        original.opener = first
        assert owner.pause_qb_tasks_for_media_replace([HASH]) == [HASH]
        assert len(first.calls) == 3
        runtime.configuration.patch_services({
            "qb_url": "http://rebuilt.example.test",
            "qb_username": "fixture-user", "qb_password": "fixture-password",
        })
        runtime.refresh_clients()
        rebuilt = graph_for(runtime).clients.qb
        assert rebuilt is not original and runtime.upload_finalization is owner
        second = Transport([b"Ok.", b"", paused])
        rebuilt.opener = second
        assert owner.pause_qb_tasks_for_media_replace([HASH]) == [HASH]
        assert len(first.calls) == 3 and len(second.calls) == 3
        assert all(call["url"].startswith("http://rebuilt.example.test/") for call in second.calls)
    finally:
        runtime.close()


@pytest.mark.parametrize("change", ["initial_foreign", "moved_after_recheck", "recreated_after_recheck"])
def test_upload_finalize_preserves_foreign_or_replaced_qb_task(change):
    trace = []
    clock = Clock()
    qb = Qb("finalize-ready", trace)
    task = {
        "hash": HASH, "name": "Show", "added_on": 101, "save_path": "/downloads/Show",
        "content_path": "/downloads/Show/01.mkv", "state": "stoppedUP", "progress": 1,
    }
    if change == "initial_foreign":
        task.update(save_path="/downloads/Other", content_path="/downloads/Other/01.mkv")

    def torrents():
        trace.append(["torrents"])
        return [dict(task)]

    recheck = qb.recheck

    def mutate_after_recheck(digest):
        recheck(digest)
        if change == "moved_after_recheck":
            task.update(save_path="/downloads/Other", content_path="/downloads/Other/01.mkv")
        elif change == "recreated_after_recheck":
            task["added_on"] = 102

    qb.torrents = torrents
    qb.recheck = mutate_after_recheck
    warnings = old_or_new(qb, clock).finalize_uploaded_qb_media([HASH], save_path="/downloads/Show", reannounce=True)

    assert warnings
    actions = [call[0] for call in trace if call[0] != "torrents"]
    assert actions == ([] if change == "initial_foreign" else ["recheck"])


def test_upload_finalize_rechecks_task_generation_before_first_mutation():
    trace = []
    clock = Clock()
    qb = Qb("finalize-ready", trace)
    read = qb.torrents

    def torrents():
        rows = read()
        if qb.reads >= 2:
            rows[0]["added_on"] = 102
        return rows

    qb.torrents = torrents
    warnings = old_or_new(qb, clock).finalize_uploaded_qb_media([HASH], save_path="/downloads/Show", reannounce=True)
    assert warnings and "changed" in warnings[0]
    assert trace == [["torrents"], ["torrents"]]


def test_queued_upload_finalization_rejects_replacement_that_exists_before_worker_starts():
    trace = []
    clock = Clock()
    qb = Qb("finalize-ready", trace)
    owner = old_or_new(qb, clock)
    warnings = owner.finalize_uploaded_qb_media(
        [HASH], save_path="/downloads/Show", reannounce=True,
        expected_tasks={HASH: {"added_on": 100, "save_path": "/downloads/Show"}},
    )
    assert warnings and "generation" in warnings[0]
    assert trace == [["torrents"]]


@pytest.mark.parametrize("first_replaced", [False, True])
def test_partial_replacement_pause_rollback_checks_current_task(first_replaced):
    trace = []
    clock = Clock()
    qb = Qb("pause-ready", trace)
    tasks = {
        digest: {
            "hash": digest, "name": digest[:8], "added_on": 100,
            "save_path": "/downloads/Show", "content_path": f"/downloads/Show/{digest}.mkv",
            "state": "uploading", "dlspeed": 0, "upspeed": 0,
        }
        for digest in [HASH, OTHER]
    }
    original = {digest: row.copy() for digest, row in tasks.items()}

    def pause(digest):
        trace.append(["pause", digest])
        tasks[digest]["state"] = "stoppedUP"
        if digest == HASH:
            tasks[OTHER]["added_on"] = 200
            if first_replaced:
                tasks[HASH]["added_on"] = 200

    qb.pause = pause
    qb.torrents = lambda: [row.copy() for row in tasks.values()]
    owner = old_or_new(qb, clock)
    changed = {}
    with pytest.raises(ValueError, match="qB 任务"):
        owner.pause_qb_tasks_for_media_replace(original, expected=original, changed=changed)

    assert trace == [["pause", HASH]] + ([] if first_replaced else [["resume", HASH]])
    assert changed == {}


@pytest.mark.parametrize("changed", ["qb_path", "local_file", "during_recheck", "unchanged"])
def test_runtime_worker_finalizes_only_the_published_media(tmp_path, changed):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        root = (tmp_path / "downloads").resolve()
        root.mkdir()
        graph_for(runtime).settings.downloads_host = root
        target = root / "Show/01.mkv"
        target.parent.mkdir()
        target.write_bytes(b"original")
        owner = runtime.upload_finalization
        identity = list(owner.media_file_identity(target))
        trace = []
        clock = Clock()
        owner._monotonic = clock.monotonic
        owner.execution = ControlledExecution(clock)
        qb = Qb("finalize-ready", trace)
        owner._qb = lambda: qb
        runtime.job_execution._upload_finalize.__self__._refresh = lambda **options: None
        task = {
            "hash": HASH, "name": "Show", "added_on": 101, "save_path": "/downloads/Show",
            "content_path": "/downloads/Show/other.mkv" if changed == "qb_path" else "/downloads/Show/01.mkv",
            "state": "pausedUP", "progress": 1.0,
        }

        def inventory():
            trace.append(["torrents"])
            return [task.copy()]

        def replace_target():
            sibling = target.with_name("replacement.mkv")
            sibling.write_bytes(b"external")
            sibling.replace(target)

        recheck = qb.recheck

        def check(digest):
            recheck(digest)
            if changed == "during_recheck":
                replace_target()

        qb.torrents = inventory
        qb.recheck = check
        jobs = jobs_for(runtime)
        identifier = jobs.submit(JobSubmission(
            job_type="upload_finalize", title="Show", actor=JobActor(user_id="owner"),
            payload={
                "torrent_hashes": [HASH], "save_path": "/downloads/Show", "reannounce": True,
                "expected_tasks": {HASH: {
                    "added_on": 101, "save_path": "/downloads/Show", "content_path": "/downloads/Show/01.mkv",
                    "media": {"path": str(target), "identity": identity},
                }},
            },
        )).job["id"]
        if changed == "local_file":
            replace_target()
        runtime.job_execution.run_upload_finalize_job(identifier)
        assert jobs.get(identifier)["status"] == ("succeeded" if changed == "unchanged" else "failed")
        writes = [entry for entry in trace if entry[0] != "torrents"]
        if changed == "unchanged":
            assert writes == [["recheck", HASH], ["resume", HASH], ["force_start", HASH, True], ["reannounce", HASH]]
        else:
            assert writes == ([["recheck", HASH]] if changed == "during_recheck" else [])
        assert target.read_bytes() == (b"original" if changed in {"qb_path", "unchanged"} else b"external")
    finally:
        runtime.close()


@pytest.mark.parametrize(("reported", "recorded"), [
    ("missing", False), ("delayed_alias", False), ("alias", True),
    ("root_alias_single", True), ("root_alias_bundle", True),
    *[(scenario, recorded) for scenario in (
        "foreign", "listed", "unlisted", "duplicate_alias", "member_renamed", "file_replaced_on_read", "task_replaced_on_read",
    ) for recorded in (False, True)],
])
def test_runtime_worker_requires_qb_content_to_include_published_file(tmp_path, reported, recorded):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        settings = graph_for(runtime).settings
        settings.downloads_host = (tmp_path / "downloads").resolve()
        settings.path_aliases = {"/mapped": "/downloads/Show"}
        target = settings.downloads_host / "Show/01.mkv"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"uploaded")
        if reported in {"root_alias_single", "root_alias_bundle"}:
            symlink_root = tmp_path / "download-mount"
            symlink_root.symlink_to(settings.downloads_host, target_is_directory=True)
            settings.downloads_host = symlink_root
        owner = runtime.upload_finalization
        trace = []
        clock = Clock()
        owner._monotonic = clock.monotonic
        owner.execution = ControlledExecution(clock)
        qb = Qb("finalize-ready", trace)
        owner._qb = lambda: qb
        runtime.job_execution._upload_finalize.__self__._refresh = lambda **options: None
        task = {"hash": HASH, "name": "Show", "added_on": 101, "save_path": "/downloads/Show",
                "state": "pausedUP", "progress": 1.0}
        files = [{"name": "01.mkv"}, {"name": "02.mkv"}]
        if reported == "unlisted":
            files = [{"name": "02.mkv"}, {"name": "batch/../01.mkv"}, {"name": "/downloads/Show/01.mkv"}]
        if reported == "duplicate_alias":
            files.append({"name": "./01.mkv"})

        def inventory():
            trace.append(["torrents"])
            qb.reads += 1
            content = "/downloads/Show"
            if reported == "missing" or (reported == "delayed_alias" and qb.reads < 3):
                content = ""
            elif reported == "foreign":
                content = "/downloads/Show/02.mkv"
            elif reported == "root_alias_single":
                content = "/downloads/Show/01.mkv"
            elif reported in {"alias", "delayed_alias"}:
                content = "/mapped/01.mkv"
            return [{**task, "content_path": content}]

        def recheck(digest):
            trace.append(["recheck", digest])
            if reported == "member_renamed":
                files[0]["name"] = "02.mkv"

        def members(digest):
            if reported == "file_replaced_on_read":
                replacement = target.with_suffix(".new")
                replacement.write_bytes(b"unrelated")
                replacement.replace(target)
            elif reported == "task_replaced_on_read":
                task["added_on"] = 102
            return [row.copy() for row in files]

        qb.torrents = inventory
        qb.torrent_files = members
        qb.recheck = recheck
        jobs = jobs_for(runtime)
        identifier = jobs.submit(JobSubmission(
            job_type="upload_finalize", title="Show", actor=JobActor(user_id="owner"),
            payload={
                "torrent_hashes": [HASH], "reannounce": True,
                "expected_tasks": {HASH: {
                    "added_on": 101, "save_path": "/downloads/Show",
                    **({"content_path": inventory()[0]["content_path"]} if recorded else {}),
                    "media": {"path": str(target), "identity": list(owner.media_file_identity(target))},
                }},
            },
        )).job["id"]
        runtime.job_execution.run_upload_finalize_job(identifier)
        job = jobs.get(identifier)
        writes = [entry for entry in trace if entry[0] != "torrents"]
        if reported in {"delayed_alias", "alias", "listed", "root_alias_single", "root_alias_bundle"}:
            assert job["status"] == "succeeded"
            assert writes == [["recheck", HASH], ["resume", HASH], ["force_start", HASH, True], ["reannounce", HASH]]
            if reported == "delayed_alias":
                assert trace.index(["recheck", HASH]) > 2
        else:
            assert job["status"] == "failed"
            assert writes == ([["recheck", HASH]] if reported == "member_renamed" else [])
        assert target.read_bytes() == (b"unrelated" if reported == "file_replaced_on_read" else b"uploaded")
    finally:
        runtime.close()
