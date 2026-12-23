import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import external_execution
from runtime_test_support import graph_for, jobs_for

HASH = "a" * 40


@pytest.mark.parametrize(
    "method", ["upload_filename_check_payload", "bulk_upload_plan_payload", "upload_preflight_payload"]
)
@pytest.mark.parametrize("error", [False, True])
def test_late_external_success_or_exception_cannot_become_upload_acceptance(tmp_path, method, error):
    active = [True]
    effects = []

    def check():
        if not active[0]:
            raise InterruptedError("execution lost")

    def response(*args, **kwargs):
        effects.append("response")
        active[0] = False
        if error:
            raise OSError("late error")
        return (
            [{"hash": HASH, "name": "Show 01.mkv", "content_path": "/downloads/Show/01.mkv", "size": 50000000}]
            if method == "upload_preflight_payload"
            else {"judgement": "wrong_file", "warn": True, "confidence": 0.9}
        )

    settings = SimpleNamespace(upload_max_bytes=1024**3, downloads_host=tmp_path, path_aliases={})
    model = SimpleNamespace(available=lambda: True, chat_json=response)
    qb = SimpleNamespace(torrents=response)
    item = {
        "title": "Show",
        "episode_statuses": [
            {
                "episode": n,
                "status": "downloading",
                "qb_tasks": [{"hash": HASH, "name": f"Show {n:02}.mkv", "size": 50000000}],
            }
            for n in (1, 2)
        ],
        "local": {"files": []},
    }

    def ensure(hashes):
        effects.append("ensure")

    if importlib.util.find_spec("ab_monitor.uploads.planning") is None:
        import ab_bangumi_monitor as core

        owner = core.Monitor.__new__(core.Monitor)
        owner.settings = settings
        owner.ai_client = lambda: model
        owner.qb = qb
        owner.status_item_by_id = lambda n: item
        owner.ensure_upload_targets_available = ensure
    else:
        from ab_monitor.uploads.planning import UploadPlanningService

        owner = UploadPlanningService(
            configuration=lambda: settings,
            model=lambda: model,
            qb=lambda: qb,
            rss=lambda: None,
            status=lambda n: item,
            torrent_context=lambda n: ({}, None),
            rss_context=lambda **k: ({}, {}),
            ensure_targets=ensure,
        )
    payload = {
        "filename": "Show 01.mkv",
        "title": "Show",
        "episode": 1,
        "mode": "hash",
        "hash": HASH,
        "content_length": 50000000,
        "bangumi_id": 1,
        "files": [{"name": "Show 01.mkv", "size": 50000000, "index": 0}],
    }
    with external_execution(check):
        try:
            with pytest.raises(InterruptedError, match="execution lost"):
                getattr(owner, method)(payload)
        finally:
            active[0] = True
    assert effects == ["response"]


def make_planning(inputs):
    from ab_monitor.uploads.planning import UploadPlanningService

    owner = UploadPlanningService(
        configuration=lambda: inputs.settings,
        model=lambda: inputs,
        qb=lambda: SimpleNamespace(torrents=lambda: inputs.call("torrents")),
        rss=lambda: SimpleNamespace(
            registered_purpose=lambda u: inputs.call("purpose", u),
            fetch_bytes=lambda u, **k: inputs.call("fetch_bytes", u, **k),
        ),
        status=lambda n: inputs.call("status", n),
        torrent_context=lambda n: inputs.call("torrent_context", n),
        rss_context=lambda **k: inputs.call("source", **k),
        ensure_targets=lambda h: inputs.call("ensure", h),
    )
    # Preflight context is characterized as its own dependency; the seven
    # source-context observations separately call the real class method.
    owner.source_upload_context = lambda p: inputs.call("source", p)
    return owner


def test_seventy_source_proven_original_upload_planning_observations(tmp_path):
    import json

    from ab_monitor.uploads import rules
    from upload_planning_parity_scenarios import observations

    root = Path(__file__).resolve().parents[1]
    expected = json.loads((root / "tests/fixtures/upload_planning_original.json").read_text())
    assert observations(tmp_path, make_planning, rules) == expected


def test_actual_runtime_preflight_uses_current_qb_and_new_planning_owner(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from qb_parity_scenarios import Transport
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        owner = getattr(runtime, "upload_planning", None)
        assert owner is not None, "Runtime still exposes no independent upload planning owner"
        graph_for(runtime).settings.qb_username = "fixture-user"
        graph_for(runtime).settings.qb_password = "fixture-password"
        transport = Transport(
            [
                b"Ok.",
                (
                    '[{"hash":"'
                    + HASH
                    + '","name":"Show 01.mkv","content_path":"/downloads/Show/01.mkv","size":50000000}]'
                ).encode(),
            ]
        )
        graph_for(runtime).clients.qb.opener = transport
        result = owner.upload_preflight_payload(
            {"mode": "hash", "hash": HASH, "filename": "Show 01.mkv", "episode": 1, "content_length": 50000000}
        )
        assert result["ok"] and result["target_name"] == "01.mkv" and result["hash"] == HASH
        assert result["warnings"] == [] and result["validation_method"] == "metadata_preflight"
        assert [call["url"].split("/api/")[1] for call in transport.calls] == ["v2/auth/login", "v2/torrents/info"]
    finally:
        runtime.close()


@pytest.mark.parametrize(
    "source",
    [
        "def build_runtime():\n return monitor.upload_preflight_payload",
        "def build_runtime():\n alias=monitor\n return alias.bulk_upload_plan_payload",
        'def build_runtime():\n return getattr(monitor,"upload_filename_check_payload")',
        'from operator import attrgetter\ndef build_runtime():\n return attrgetter("monitor.source_upload_context")',
        "def build_runtime():\n return legacy.upload_size_mismatch",
        'def build_runtime():\n return getattr(legacy,"torrent_content_entries")',
        "class ModernMonitor:\n def upload_preflight_payload(self,payload):\n  return {}",
        "class ModernMonitor:\n bulk_upload_plan_payload=lambda self,payload: {}",
    ],
)
def test_gate_rejects_old_upload_planning_rules_in_composition(tmp_path, source):
    import runpy

    root = Path(__file__).resolve().parents[1]
    gate = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    path = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    path.parent.mkdir(parents=True)
    path.write_text(source)
    assert any("old upload planning" in x for x in gate["find_violations"](path, tmp_path))


def test_gate_rejects_duplicate_planning_implementation_in_root(tmp_path):
    import runpy

    root = Path(__file__).resolve().parents[1]
    gate = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    (tmp_path / "ab_bangumi_monitor.py").write_text(
        "class Monitor:\n def upload_preflight_payload(self,payload):\n  return self.qb.torrents()\n"
    )
    checker = gate.get("upload_planning_ownership_violations", lambda root: [])
    assert any("duplicate upload planning" in x for x in checker(tmp_path))


def test_independent_child_runs_planning_and_actual_torrent_decoder(tmp_path):
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    program = """
import json,sys
from pathlib import Path
from ab_monitor.uploads import rules
from upload_planning_parity_scenarios import observations
from test_upload_planning_domain import make_planning
root=Path(sys.argv[1]).resolve()
expected=json.loads((root/'tests/fixtures/upload_planning_original.json').read_text())
assert observations(Path(sys.argv[2]),make_planning,rules)==expected
for name in ['planning','rules']:
 assert Path(sys.modules['ab_monitor.uploads.'+name].__file__).resolve()==root/'backend/ab_monitor/uploads'/ (name+'.py')
assert not any(name.startswith(('ab_bangumi_monitor','ab_monitor_legacy_core')) for name in sys.modules)
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(root), str(tmp_path)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(root / "backend"), str(root / "tests")])},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("outcome", ["success", "error"])
@pytest.mark.parametrize("boundary", ["model", "qb", "rss"])
@pytest.mark.parametrize("interruption", ["cancel", "reclaim"])
def test_real_job_tokens_reject_blocked_planning_results_without_holding_store_lock(
    tmp_path, boundary, outcome, interruption
):
    import threading

    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from test_metadata_callers import config_for
    from upload_planning_parity_scenarios import Inputs

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    inputs = Inputs(tmp_path, {})
    owner = make_planning(inputs)
    jobs = jobs_for(runtime)
    actor = JobActor(user_id="fixture-owner")
    identifier = jobs.submit(JobSubmission(job_type="agent_search", title="fixture", actor=actor)).job["id"]
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    errors, results = [], []
    payload = {
        "filename": "Show 01.mkv",
        "title": "Show",
        "episode": 1,
        "content_length": 50000000,
        "mode": "source" if boundary == "rss" else "hash",
        "hash": HASH,
    }
    original = inputs.chat_json if boundary == "model" else inputs.call

    def blocked(*args, **kwargs):
        value = original(*args, **kwargs)
        selected = boundary == "model" or args[0] == ("torrents" if boundary == "qb" else "fetch_bytes")
        if selected:
            entered.set()
            assert release.wait(5)
            if outcome == "error":
                raise OSError("late external response")
        return value

    if boundary == "model":
        inputs.chat_json = blocked
    else:
        inputs.call = blocked

    def run():
        try:
            with external_execution(context.checkpoint, context.commit):
                result = (
                    owner.upload_filename_check_payload(payload)
                    if boundary == "model"
                    else owner.upload_preflight_payload(payload)
                )
                results.append(result)
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    reads, writes = [], []
    original_write = jobs._store.replace_all

    def replace(rows, *, changed_job=None):
        writes.append(True)
        return original_write(rows, changed_job=changed_job)

    jobs._store.replace_all = replace
    thread.start()
    try:
        assert entered.wait(3)
        query = threading.Thread(target=lambda: reads.extend(jobs.get(identifier) for _ in range(100)))
        query.start()
        query.join(2)
        assert not query.is_alive(), "Planning external call held the task-store lock"
        assert len(reads) == 100 and all(row["exec_token"] == claim.token for row in reads)
        assert writes == [], "Read-only polling wrote task persistence"
        if interruption == "cancel":
            jobs.job_action({"job_id": identifier, "action": "cancel"}, actor)
            token = claim.token
        else:
            jobs.recover_after_restart(requeue=True)
            renewed = jobs.claim(identifier)
            assert renewed.ok and renewed.token != claim.token
            token = renewed.token
        effects = list(inputs.trace)
    finally:
        release.set()
        thread.join(5)
    try:
        assert not thread.is_alive() and results == [] and len(errors) == 1
        assert isinstance(errors[0], ExecutionCanceled if interruption == "cancel" else ExecutionLost)
        assert inputs.trace == effects, "Lost planning executor continued into conflict check or accepted result"
        record = jobs.get(identifier)
        assert record["exec_token"] == token and not record.get("result") and not record.get("completed_at")
        assert record["status"] == ("canceling" if interruption == "cancel" else "running")
    finally:
        runtime.close()


def test_actual_runtime_planner_follows_rebuilt_qb_and_current_upload_limit(tmp_path, monkeypatch):
    import json

    from ab_monitor.integrations.legacy import build_runtime
    from qb_parity_scenarios import Transport
    from test_metadata_callers import config_for

    monkeypatch.setenv("AB_MONITOR_AB_CONFIG", str(tmp_path / "absent.json"))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        monitor, owner = graph_for(runtime), runtime.upload_planning
        monitor.settings.qb_username, monitor.settings.qb_password = "fixture-user", "fixture-password"
        body = json.dumps(
            [{"hash": HASH, "name": "Show 01", "content_path": "/downloads/Show/01.mkv", "size": 50000000}]
        ).encode()
        first = Transport([b"Ok.", body])
        original = monitor.clients.qb
        original.opener = first
        payload = {"mode": "hash", "hash": HASH, "filename": "Show 01.mkv", "content_length": 50000000}
        assert owner.upload_preflight_payload(payload)["target_name"] == "01.mkv"
        runtime.configuration.patch_services({
            "qb_url": "http://rebuilt.example.test",
            "qb_username": "fixture-user", "qb_password": "fixture-password",
        })
        runtime.refresh_clients()
        assert monitor.clients.qb is not original and runtime.upload_planning is owner
        second = Transport([b"Ok.", body])
        monitor.clients.qb.opener = second
        assert owner.upload_preflight_payload(payload)["target_name"] == "01.mkv"
        assert len(first.calls) == len(second.calls) == 2
        assert all(call["url"].startswith("http://rebuilt.example.test/") for call in second.calls)
        monitor.settings.upload_max_bytes = 1
        with pytest.raises(ValueError, match="超过限制"):
            owner.upload_preflight_payload(payload)
        assert len(second.calls) == 2
    finally:
        runtime.close()


def test_shared_planner_keeps_real_threads_configuration_and_cancellation_separate(tmp_path):
    import threading

    from ab_monitor.uploads.planning import UploadPlanningService

    barrier = threading.Barrier(2)
    active = {"lost": True, "healthy": True}
    results, errors = {}, {}
    configurations = {
        name: SimpleNamespace(downloads_host=tmp_path / name, path_aliases={}, upload_max_bytes=10**9)
        for name in active
    }

    def current():
        return threading.current_thread().name

    def reply(messages, **options):
        barrier.wait(3)
        if current() == "lost":
            active["lost"] = False
        return {"judgement": "match", "confidence": 0.9, "reason": current()}

    model = SimpleNamespace(available=lambda: True, chat_json=reply)
    owner = UploadPlanningService(
        configuration=lambda: configurations[current()],
        model=lambda: model,
        qb=lambda: None,
        rss=lambda: None,
        status=lambda n: None,
        torrent_context=lambda n: ({}, None),
        rss_context=lambda **k: ({}, {}),
        ensure_targets=lambda h: None,
    )

    def run(name):
        def check():
            if not active[name]:
                raise InterruptedError(name)

        try:
            with external_execution(check):
                assert owner.settings.downloads_host.name == name
                results[name] = owner.upload_filename_check_payload(
                    {"filename": "Show 01.mkv", "title": "Show", "episode": 1}
                )
        except Exception as error:
            errors[name] = error
        # No execution binding leaks out of a failed call in this actual thread.
        assert owner.settings.downloads_host.name == name

    threads = [threading.Thread(target=run, args=(name,), name=name) for name in active]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert all(not thread.is_alive() for thread in threads)
    assert set(errors) == {"lost"} and isinstance(errors["lost"], InterruptedError)
    assert set(results) == {"healthy"} and results["healthy"]["reason"] == "healthy"


def test_actual_runtime_planner_reads_new_persisted_model_configuration(tmp_path, monkeypatch):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    observed = []

    def request(client, body):
        observed.append((client.base_url, body["model"]))
        return {"choices": [{"message": {"content": '{"judgement":"match","confidence":0.9}'}}]}

    monkeypatch.setattr(OpenAICompatClient, "_request_chat", request)
    try:
        owner = runtime.upload_planning
        payload = {"filename": "Show 01.mkv", "title": "Show", "episode": 1}
        assert owner.upload_filename_check_payload(payload)["available"] is False
        for name in ["first", "second"]:
            graph_for(runtime).app_settings.update_from_payload(
                {
                    "ai": {
                        "enabled": True,
                        "base_url": "https://" + name + ".example.test/v1",
                        "model": name,
                        "api_key": "fixture-only-key",
                        "use_proxy": False,
                    }
                }
            )
            result = owner.upload_filename_check_payload(payload)
            assert result["judgement"] == "match" and result["available"]
        assert observed == [("https://first.example.test/v1", "first"), ("https://second.example.test/v1", "second")]
        assert runtime.upload_planning is owner
    finally:
        runtime.close()



@pytest.mark.parametrize("parts", [[b"Sub", b"..", b"01.mkv"], [b"Sub/01.mkv"], [b"Sub\\01.mkv"]])
def test_torrent_paths_are_validated_before_upload_target_selection(parts):
    from ab_monitor.uploads import rules
    from upload_planning_parity_scenarios import encode

    data = encode({b"info": {b"name": b"Show", b"files": [
        {b"length": 10, b"path": [b"Good.mkv"]},
        {b"length": 10, b"path": parts},
    ]}})
    with pytest.raises(ValueError, match="路径"):
        rules.torrent_content_entries(data)


def test_ambiguous_torrent_basename_requires_explicit_target_selection():
    from ab_monitor.uploads import rules

    with pytest.raises(ValueError, match="同名"):
        rules.choose_torrent_content_entry([
            {"path": "Season A/01.mkv", "size": 10},
            {"path": "Season B/01.mkv", "size": 20},
        ], "01.mkv")



def test_torrent_identity_uses_original_info_bytes_when_source_does_not_advertise_hash():
    import hashlib

    from ab_monitor.uploads import rules

    info = b"d4:name6:01.mkv6:lengthi10ee"
    digest, entries = rules.verified_source_torrent(b"d4:info" + info + b"e", "https://fixture.invalid/source.torrent", None)
    assert digest == hashlib.sha1(info, usedforsecurity=False).hexdigest()
    assert entries == [{"path": "01.mkv", "size": 10}]


@pytest.mark.parametrize("data", [
    b"d4:infod6:lengthi10e4:name6:01.mkveeignored",
    b"d4:infod6:lengthi10e4:name9:01.mkvee",
    b"d4:infod6:lengthi10e4:name6:01.mkve4:infod6:lengthi10e4:name6:02.mkvee",
    b"d4:info" + b"l" * 80 + b"e" * 81,
])
def test_torrent_decoder_rejects_incomplete_ambiguous_or_deep_metadata(data):
    from ab_monitor.uploads import rules

    with pytest.raises(ValueError, match="格式"):
        rules.torrent_content_entries(data)


def test_hybrid_torrent_requires_matching_v1_and_v2_destinations():
    from ab_monitor.uploads import rules
    from upload_planning_parity_scenarios import encode

    info = {
        b"meta version": 2, b"pieces": b"0" * 20,
        b"name": b"Show", b"files": [{b"path": [b"01.mkv"], b"length": 10}],
        b"file tree": {b"01.mkv": {b"": {b"length": 10}}},
    }
    assert rules.torrent_content_entries(encode({b"info": info})) == [{"path": "Show/01.mkv", "size": 10}]
    info[b"file tree"] = {b"02.mkv": {b"": {b"length": 10}}}
    with pytest.raises(ValueError, match="不一致"):
        rules.torrent_content_entries(encode({b"info": info}))



def test_source_preflight_rejects_downloaded_metainfo_with_wrong_identity(tmp_path):
    from upload_planning_parity_scenarios import Inputs

    inputs = Inputs(tmp_path, {})
    owner = make_planning(inputs)
    with pytest.raises(ValueError, match="种子标识"):
        owner.upload_preflight_payload({
            "mode": "source", "filename": "01.mkv", "episode": 1, "content_length": 50_000_000,
        })
    assert [name for name, *_ in inputs.trace] == ["source", "purpose", "fetch_bytes"]
