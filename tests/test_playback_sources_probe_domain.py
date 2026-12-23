from __future__ import annotations

import copy
import json
import os
import runpy
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang
from ab_monitor.playback.probe import MediaProbeService
from ab_monitor.playback.sources import PlaybackSourcesService
from playback_inspection_parity import with_shared_inspection_request
from playback_sources_probe_parity_scenarios import observations
from runtime_test_support import graph_for, jobs_for


def test_runtime_web_callbacks_execute_new_source_owner_without_monitor(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        path = tmp_path / "11.5.mkv"
        path.write_bytes(b"fixture")
        graph_for(runtime).settings.downloads_host = tmp_path
        item = {
            "id": 7,
            "local": {
                "paths": [str(tmp_path)],
                "files": [{"kind": "video", "completed": True, "episode": 11.5, "relative": path.name}],
            },
            "episode_statuses": [{"episode": 11.5, "status": "complete"}],
        }
        runtime.catalog_snapshot.latest_status = {"items": [item]}
        assert not hasattr(runtime, "_monitor")
        assert not hasattr(runtime, "_monitor")
        assert runtime.web_playback.video(7, 11.5, 0)["file"]["path"] == path
        assert runtime.web_playback.candidates(item, 11.5)[0]["name"] == path.name
        assert runtime.playback_sources is graph_for(runtime).playback_sources
        assert runtime.media_probe is graph_for(runtime).media_probe
    finally:
        runtime.close()


def test_genuine_original_parity_except_declared_decimal_and_shared_probe_request(tmp_path):
    from ab_monitor.playback.rules import video_cache_key

    expected = json.loads((Path(__file__).parent / "fixtures/playback_sources_probe_original.json").read_text())
    expected = with_shared_inspection_request(expected,
        "format=duration:stream=codec_type,codec_name,pix_fmt,profile,width,height")
    # These frozen-cache scenarios intentionally call metadata then duration.
    # Retain every original result/cache observation, removing only the second
    # identical successful process now supplied by the short raw handoff.
    for name in ("probe-bad-dimensions", "probe-empty", "probe-invalid-duration",
                 "probe-legacy-success", "probe-missing-audio", "probe-missing-format", "probe-normal"):
        trace = expected[name]["trace"]
        indices = [index for index, entry in enumerate(trace) if entry[0] == "probe"]
        assert len(indices) == 2 and trace[indices[0]] == trace[indices[1]]
        del trace[indices[1]]
    actual = observations(tmp_path, key_factory=lambda path: f"{video_cache_key(path)}:inspection-v2")
    for name, value in expected.items():
        if name != "source-decimal":
            assert actual[name] == value, name
    assert actual["source-decimal"]["payload"]["episode"] == 11.5
    assert actual["source-decimal"]["payload"]["file"]["name"] == "normal.mkv"


def sources(root, item, **options):
    return PlaybackSourcesService(
        configuration=lambda: SimpleNamespace(downloads_host=root, path_aliases={}),
        status=lambda identifier: copy.deepcopy(item),
        refresh=lambda **kwargs: None,
        validator=lambda path: False,
        **options,
    )


def test_decimal_files_and_aliases_keep_resource_identity(tmp_path):
    for name in ("11.mkv", "11.5.mkv"):
        (tmp_path / name).write_bytes(b"fixture")
    item = {
        "local": {
            "paths": [str(tmp_path)],
            "files": [
                {"kind": "video", "completed": True, "episode": ep, "relative": name}
                for ep, name in ((11, "11.mkv"), (11.5, "11.5.mkv"))
            ],
        }
    }
    service = sources(tmp_path, item)
    assert [row["name"] for row in service.video_candidates_for_item(item, 11)] == ["11.mkv"]
    assert [row["name"] for row in service.video_candidates_for_item(item, 11.5)] == ["11.5.mkv"]
    item["numbering"] = {"episode_aliases": {"11.0": 1, "11.5": 1.5}}
    assert service.video_candidates_for_item(item, 1)[0]["name"] == "11.mkv"
    assert service.video_candidates_for_item(item, 1.5)[0]["name"] == "11.5.mkv"


@pytest.mark.parametrize("outcome", ["cached", "success", "error"])
def test_revoked_probe_never_returns_or_persists_metadata(tmp_path, outcome):
    path = tmp_path / "1080p.mkv"
    path.write_bytes(b"fixture")
    writes, active = [], [True]
    cached = {
        "duration": 120,
        "height": 1080,
        "width": 1920,
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "audio_codec": "aac",
    }

    def probe(*args, **kwargs):
        active[0] = False
        if outcome == "error":
            raise OSError("probe failed after execution lost")
        return subprocess.CompletedProcess(
            [],
            0,
            json.dumps(
                {
                    "format": {"duration": "120"},
                    "streams": [
                        {
                            "codec_type": "video",
                            "height": 1080,
                            "width": 1920,
                            "codec_name": "h264",
                            "pix_fmt": "yuv420p",
                        }
                    ],
                }
            ).encode(),
            b"",
        )

    service = MediaProbeService(
        configuration=lambda: SimpleNamespace(ffprobe_path="fixture-probe"),
        cache=SimpleNamespace(
            get=lambda *args: cached if outcome == "cached" else None, set=lambda *args: writes.append(args)
        ),
        probe=SimpleNamespace(run_probe=probe),
    )

    def check():
        if not active[0]:
            raise InterruptedError("execution lost")

    with external_execution(check):
        try:
            if outcome == "cached":
                active[0] = False
            with pytest.raises(InterruptedError):
                service.video_metadata(path)
        finally:
            active[0] = True
    assert writes == []


def test_metadata_stat_deadline_precedes_ffprobe(tmp_path, monkeypatch):
    path = tmp_path / "1080p.mkv"
    path.write_bytes(b"fixture")
    entered, release = threading.Event(), threading.Event()
    original, probes, errors = Path.stat, [], []

    def stat(value, *args, **kwargs):
        if value == path:
            entered.set()
            assert release.wait(3)
        return original(value, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    guard = MediaStorageGuard(probe_timeout=0.02)
    from ab_monitor.playback.files import GuardedMediaFiles

    service = MediaProbeService(
        configuration=lambda: SimpleNamespace(ffprobe_path="unneeded-probe"),
        cache=SimpleNamespace(get=lambda *args: None, set=lambda *args: None),
        probe=SimpleNamespace(run_probe=lambda *args, **kwargs: probes.append(args)),
        files=GuardedMediaFiles(guard),
    )
    try:
        with pytest.raises(MediaStorageHang):
            service.video_metadata(path)
        assert entered.is_set()
        assert probes == []
        assert guard.check_blocked(path)
        with pytest.raises(MediaStorageHang):
            service.video_metadata(path)
    finally:
        release.set()
    assert errors == []


def test_warm_metadata_reads_do_not_write_and_legacy_audio_backfills_once(tmp_path):
    path = tmp_path / "1080p.mkv"
    path.write_bytes(b"fixture")
    cached = {"duration": 120, "height": 1080, "width": 1920, "codec_name": "h264", "pix_fmt": "yuv420p"}
    stored, writes, probes = [cached], [], []

    def set_(namespace, key, value):
        writes.append((namespace, key, value))
        stored[0] = copy.deepcopy(value)

    def failure(*args, **kwargs):
        probes.append(args)
        raise OSError("controlled probe failure")

    service = MediaProbeService(
        configuration=lambda: SimpleNamespace(ffprobe_path="fixture-probe"),
        cache=SimpleNamespace(get=lambda *args: copy.deepcopy(stored[0]), set=set_),
        probe=SimpleNamespace(run_probe=failure),
    )
    assert service.video_metadata(path)["audio_codec"] == ""
    for _ in range(100):
        assert service.video_duration_seconds(path) == 120
    assert len(writes) == 1 and len(probes) == 1


def test_probe_refreshes_after_same_size_and_mtime_replacement(tmp_path):
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"old")
    before = source.stat()
    cache = {}
    probes = []

    def probe(_command, path, **_options):
        probes.append(path.read_bytes())
        width = 320 if probes[-1] == b"old" else 640
        return subprocess.CompletedProcess([], 0, json.dumps({
            "format": {"duration": "10"},
            "streams": [{"codec_type": "video", "width": width, "height": 240}],
        }).encode(), b"")

    service = MediaProbeService(
        configuration=lambda: SimpleNamespace(ffprobe_path="controlled"),
        cache=SimpleNamespace(get=lambda ns, key, ttl: cache.get(key), set=lambda ns, key, row: cache.update({key: row})),
        probe=SimpleNamespace(run_probe=probe),
    )
    assert service.video_metadata(source)["width"] == 320
    staged = tmp_path / "replacement.mkv"
    staged.write_bytes(b"new")
    os.utime(staged, ns=(before.st_atime_ns, before.st_mtime_ns))
    staged.replace(source)
    assert source.stat().st_mtime_ns == before.st_mtime_ns
    assert service.video_metadata(source)["width"] == 640
    assert service.video_metadata(source)["width"] == 640
    assert probes == [b"old", b"new"]


def test_real_synthetic_ffprobe_duration_and_cache_invalidation(tmp_path):
    import shutil

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("Actual FFmpeg tools unavailable locally; required isolated remote evidence remains pending")
    path = tmp_path / "synthetic.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x240:r=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100",
            "-t",
            "3.2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
        timeout=30,
    )
    values, writes = {}, []

    def save(namespace, key, value):
        values[key] = copy.deepcopy(value)
        writes.append(key)

    service = MediaProbeService(
        configuration=lambda: SimpleNamespace(ffprobe_path=ffprobe),
        cache=SimpleNamespace(get=lambda ns, key, ttl: copy.deepcopy(values.get(key)), set=save),
        probe=MediaStorageGuard(),
    )
    meta = service.video_metadata(path)
    assert 3.1 < meta["duration"] < 3.4
    assert (meta["width"], meta["height"], meta["codec_name"], meta["audio_codec"]) == (320, 240, "h264", "aac")
    assert service.video_duration_seconds(path) == meta["duration"]
    assert len(writes) == 1
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert service.video_metadata(path)["duration"] == meta["duration"]
    assert len(writes) == 2 and len(set(writes)) == 2
    proof = Path(__file__).resolve().parents[1] / ".codex-test-results/playback-real-tools-proof.json"
    proof.parent.mkdir(exist_ok=True)
    proof.write_text(
        json.dumps(
            {
                "input": "synthetic-lavfi-only",
                "ffmpeg": ffmpeg,
                "ffprobe": ffprobe,
                "duration": meta["duration"],
                "width": meta["width"],
                "height": meta["height"],
                "video_codec": meta["codec_name"],
                "audio_codec": meta["audio_codec"],
                "warm_read_writes": 0,
                "mtime_invalidation": True,
                "production_media_used": False,
            }
        )
        + "\n"
    )
    print("ACTUAL_SYNTHETIC_FFMPEG_FFPROBE duration=3.2 height=240 codecs=h264,aac warm=no-write mtime=new-key")


@pytest.mark.parametrize(
    "code",
    [
        "def build_runtime():\n return monitor.video_payload",
        "def build_runtime():\n alias=monitor\n return alias.video_candidates_for_item",
        'def build_runtime():\n return getattr(monitor,"video_metadata")',
        'from operator import attrgetter\ndef build_runtime():\n return attrgetter("monitor.video_duration_seconds")',
        "class ModernMonitor:\n def ensure_media_file_path(self,path):\n  return path",
        "class ModernMonitor:\n video_metadata=lambda self,path: {}",
    ],
)
def test_gate_rejects_old_playback_rules_in_composition(tmp_path, code):
    gate = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/check_legacy_boundaries.py"))
    path = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    path.parent.mkdir(parents=True)
    path.write_text(code)
    assert any("old playback" in message for message in gate["find_violations"](path, tmp_path))


def test_gate_rejects_duplicate_playback_owner_in_root(tmp_path):
    gate = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/check_legacy_boundaries.py"))
    (tmp_path / "ab_bangumi_monitor.py").write_text(
        'class Monitor:\n def video_metadata(self,path):\n  return {"duration":2}\n'
    )
    assert any(
        "duplicate playback" in message
        for message in gate.get("playback_ownership_violations", lambda root: [])(tmp_path)
    )


@pytest.mark.parametrize("outcome", ["success", "error"])
@pytest.mark.parametrize("interruption", ["cancel", "reclaim"])
def test_actual_sqlite_claim_rejects_late_probe_without_blocking_queries(tmp_path, outcome, interruption):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from sqlalchemy import event
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    path = tmp_path / "fixture.mkv"
    path.write_bytes(b"synthetic fixture")
    jobs, actor = jobs_for(runtime), JobActor(user_id="owner")
    identifier = jobs.submit(JobSubmission(job_type="agent_search", title="probe", actor=actor)).job["id"]
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    results, errors, statements = [], [], []

    def probe(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        if outcome == "error":
            raise OSError("late probe error")
        return subprocess.CompletedProcess(
            [], 0, b'{"format":{"duration":"120"},"streams":[{"codec_type":"video","height":240}]}', b""
        )

    runtime.media_probe.probe = SimpleNamespace(run_probe=probe)
    event.listen(
        runtime.repository.engine,
        "before_cursor_execute",
        lambda conn, cursor, statement, params, context, many: statements.append(statement),
    )

    def execute():
        try:
            with external_execution(context.checkpoint, context.commit):
                results.append(runtime.media_probe.video_metadata(path))
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(3)
        statements.clear()
        queried = []
        reader = threading.Thread(target=lambda: queried.extend(jobs.get(identifier) for _ in range(100)))
        reader.start()
        reader.join(2)
        assert not reader.is_alive(), "probe held task storage lock"
        assert len(queried) == 100 and all(row["exec_token"] == claim.token for row in queried)
        assert statements and all(sql.lstrip().upper().startswith("SELECT") for sql in statements)
        if interruption == "cancel":
            jobs.job_action({"job_id": identifier, "action": "cancel"}, actor)
            token = claim.token
        else:
            jobs.recover_after_restart(requeue=True)
            renewed = jobs.claim(identifier)
            assert renewed.ok and renewed.token != claim.token
            token = renewed.token
    finally:
        release.set()
        worker.join(5)
    try:
        assert not worker.is_alive() and results == [] and len(errors) == 1
        assert isinstance(errors[0], ExecutionCanceled if interruption == "cancel" else ExecutionLost)
        assert jobs.get(identifier)["exec_token"] == token
        from ab_monitor.playback.rules import video_cache_key

        assert runtime.cache.get_any("video_meta", f"{video_cache_key(path)}:inspection-v2") is None
    finally:
        runtime.close()


def test_actual_sqlite_warm_probe_reads_preserve_cache_and_other_namespaces(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.playback.rules import video_cache_key
    from sqlalchemy import event
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    path = tmp_path / "fixture.mkv"
    path.write_bytes(b"fixture")
    key = f"{video_cache_key(path)}:inspection-v2"
    cached = {
        "duration": 120.5,
        "height": 240,
        "width": 320,
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "audio_codec": "aac",
        "audio_tracks": [{"stream_index": 1, "codec": "aac", "language": "", "title": "", "default": True}],
        "unknown_extension": {"keep": True},
    }
    runtime.cache.set("video_meta", key, cached)
    runtime.cache.set("unrelated", "kept", {"keep": 42})
    before = runtime.repository.get_cache_entry("video_meta", key)
    statements = []
    event.listen(
        runtime.repository.engine,
        "before_cursor_execute",
        lambda conn, cursor, statement, params, context, many: statements.append(statement),
    )
    runtime.media_probe.probe = SimpleNamespace(
        run_probe=lambda *a, **k: (_ for _ in ()).throw(AssertionError("warm probe called"))
    )
    try:
        for _ in range(100):
            assert runtime.media_probe.video_metadata(path) == cached
        assert runtime.repository.get_cache_entry("video_meta", key) == before
        assert runtime.cache.get_any("unrelated", "kept") == {"keep": 42}
        assert all(sql.lstrip().upper().startswith("SELECT") for sql in statements)
    finally:
        runtime.close()


def test_independent_child_executes_real_new_owner_and_original_observations(tmp_path):
    root = Path(__file__).resolve().parents[1]
    program = """import json,sys
from pathlib import Path
import ab_monitor.playback.sources as sources
import ab_monitor.playback.probe as probe
from playback_sources_probe_parity_scenarios import observations
assert Path(sources.__file__).resolve()==Path(sys.argv[1])/'backend/ab_monitor/playback/sources.py'
assert Path(probe.__file__).resolve()==Path(sys.argv[1])/'backend/ab_monitor/playback/probe.py'
result=observations(Path(sys.argv[2]))
assert result['probe-normal']['return']['duration']==1234.5
assert result['source-decimal']['payload']['episode']==11.5
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
print(json.dumps({'observations':len(result),'old_core_loaded':False}))
"""
    child = subprocess.run(
        [sys.executable, "-c", program, str(root), str(tmp_path)],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(root / "backend"), str(root / "tests")])},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert child.returncode == 0, child.stderr
    assert json.loads(child.stdout) == {"observations": 33, "old_core_loaded": False}


def test_configured_media_root_validation_also_has_filesystem_deadline(tmp_path, monkeypatch):
    from ab_monitor.playback.files import GuardedMediaFiles
    from ab_monitor.services.media_library import MediaLibraryService

    path = tmp_path / "fixture.mkv"
    path.write_bytes(b"fixture")
    entered, release, done = threading.Event(), threading.Event(), threading.Event()
    original, errors = Path.resolve, []

    def resolve(value, *args, **kwargs):
        if value == path:
            entered.set()
            assert release.wait(3)
        return original(value, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    guard = MediaStorageGuard(probe_timeout=0.02)
    service = MediaLibraryService.__new__(MediaLibraryService)
    service.files = GuardedMediaFiles(guard)
    service.repository = SimpleNamespace(list_roots=lambda **kw: [{"host_path": str(tmp_path)}])

    def validate():
        try:
            service.is_trusted_media_path(path)
        except Exception as error:
            errors.append(error)
        finally:
            done.set()

    reader = threading.Thread(target=validate)
    reader.start()
    try:
        assert entered.wait(1)
        assert done.wait(0.3), "configured-root validator bypassed storage deadline"
    finally:
        release.set()
        reader.join(3)
    assert len(errors) == 1 and isinstance(errors[0], MediaStorageHang)


def test_actual_authenticated_episode_http_keeps_decimal_file_identity(tmp_path):
    import time

    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_metadata_callers import config_for

    for name, size in [("11.mkv", 11), ("11.5.mkv", 115)]:
        (tmp_path / name).write_bytes(b"x" * size)
    item = {
        "id": 7,
        "title": "Controlled Show",
        "local": {
            "paths": [str(tmp_path)],
            "files": [
                {"kind": "video", "completed": True, "episode": ep, "relative": name}
                for ep, name in [(11, "11.mkv"), (11.5, "11.5.mkv")]
            ],
        },
        "episode_statuses": [{"episode": 11, "status": "complete"}, {"episode": 11.5, "status": "complete"}],
    }
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.get("/api/v1/library/7/episodes").status_code == 401
        assert (
            client.post("/api/auth/setup", json={"username": "owner", "password": "test-password"}).status_code == 200
        )
        runtime = client.app.state.runtime
        graph_for(runtime).settings.downloads_host = tmp_path
        runtime.repository.save_status({"items": [item]}, time.time())
        runtime.catalog_snapshot.latest_status = {"items": [item]}
        assert not hasattr(runtime, "_monitor")
        response = client.get("/api/v1/library/7/episodes")
        assert response.status_code == 200, response.text
        rows = {row["episode"]: row for row in response.json()["items"]}
        assert rows[11]["file"] == rows[11.5]["file"] == 0
        assert "/episodes/11/" in rows[11]["thumbnail"]
        assert "/episodes/11.5/" in rows[11.5]["thumbnail"]
        for episode, name, size in [(11, "11.mkv", 11), (11.5, "11.5.mkv", 115)]:
            selected = runtime.web_playback.video(7, episode, 0)["file"]
            assert selected["path"] == tmp_path / name
            assert selected["size"] == size
        assert rows[11]["playable"] and rows[11.5]["playable"]
        assert str(tmp_path) not in response.text


def test_two_actual_probe_threads_keep_execution_authority_separate(tmp_path):
    barrier = threading.Barrier(2)
    revoked = threading.Event()
    values, errors, writes = {}, {}, []
    lock = threading.Lock()
    for name in ("revoked.mkv", "healthy.mkv"):
        (tmp_path / name).write_bytes(b"controlled-media")

    def probe(command, path, **kwargs):
        barrier.wait(timeout=3)
        if path.name == "revoked.mkv":
            revoked.set()
        return subprocess.CompletedProcess(
            command,
            0,
            b'{"format":{"duration":"120"},"streams":[{"codec_type":"video","width":320,"height":240,"codec_name":"h264","pix_fmt":"yuv420p"}]}',
            b"",
        )

    def save(namespace, key, value):
        with lock:
            writes.append(copy.deepcopy(value))

    service = MediaProbeService(
        configuration=lambda: SimpleNamespace(ffprobe_path="controlled"),
        cache=SimpleNamespace(get=lambda *args: None, set=save),
        probe=SimpleNamespace(run_probe=probe),
    )

    def run(name):
        def check():
            if name == "revoked.mkv" and revoked.is_set():
                raise InterruptedError("only this execution revoked")

        try:
            with external_execution(check):
                values[name] = service.video_metadata(tmp_path / name)
        except BaseException as error:
            errors[name] = error

    threads = [threading.Thread(target=run, args=(name,)) for name in ("revoked.mkv", "healthy.mkv")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(4)
        assert not thread.is_alive()
    assert isinstance(errors.get("revoked.mkv"), InterruptedError)
    assert set(values) == {"healthy.mkv"} and values["healthy.mkv"]["duration"] == 120
    assert [value["name"] for value in writes] == ["healthy.mkv"]


def test_existing_source_and_probe_instances_follow_current_configuration(tmp_path):
    left, right = tmp_path / "left", tmp_path / "right"
    for directory in (left, right):
        directory.mkdir()
        (directory / "one.mkv").write_bytes(b"controlled-media")
    settings = [SimpleNamespace(downloads_host=left, path_aliases={}, ffprobe_path="probe-before")]
    item = {
        "local": {
            "paths": [str(left)],
            "files": [{"kind": "video", "completed": True, "episode": 1, "relative": "one.mkv"}],
        }
    }
    source = PlaybackSourcesService(
        configuration=lambda: settings[0],
        status=lambda identifier: item,
        refresh=lambda **kwargs: None,
        validator=lambda path: False,
    )
    assert source.video_payload(7, 1)["file"]["path"] == left / "one.mkv"
    commands = []

    def probe(command, path, **kwargs):
        commands.append(command[0])
        return subprocess.CompletedProcess(
            command, 0, b'{"format":{"duration":"120"},"streams":[{"codec_type":"video","height":240}]}', b""
        )

    metadata = MediaProbeService(configuration=lambda: settings[0], cache=None, probe=SimpleNamespace(run_probe=probe))
    assert metadata.video_duration_seconds(left / "one.mkv") == 120
    settings[0] = SimpleNamespace(downloads_host=right, path_aliases={}, ffprobe_path="probe-after")
    with pytest.raises(ValueError):
        source.ensure_media_file_path(left / "one.mkv")
    item["local"]["paths"] = [str(right)]
    assert source.video_payload(7, 1)["file"]["path"] == right / "one.mkv"
    assert metadata.video_duration_seconds(right / "one.mkv") == 120
    assert commands == ["probe-before", "probe-after"]


def test_probe_upgrades_legacy_audio_codec_cache_with_ordered_audio_tracks(tmp_path):
    path = tmp_path / "clip.mkv"
    path.write_bytes(b"fixture")
    rows = [{
        "duration": 22, "height": 180, "width": 320, "codec_name": "h264",
        "pix_fmt": "yuv420p", "audio_codec": "aac",
    }]
    probes = []
    streams = [
        {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 320, "height": 180},
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "jpn"}},
        {"index": 2, "codec_type": "subtitle", "codec_name": "ass"},
        {"index": 3, "codec_type": "audio", "codec_name": "flac", "tags": {"language": "eng", "title": "Commentary"},
         "disposition": {"default": 1}},
    ]

    def probe(*args, **kwargs):
        probes.append(args)
        return subprocess.CompletedProcess(args[0], 0, json.dumps({"streams": streams}).encode(), b"")

    service = MediaProbeService(
        configuration=lambda: SimpleNamespace(ffprobe_path="fixture-probe"),
        cache=SimpleNamespace(get=lambda *args: rows[-1], set=lambda ns, key, value: rows.append(value)),
        probe=SimpleNamespace(run_probe=probe),
    )
    expected = [
        {"stream_index": 1, "codec": "aac", "language": "jpn", "title": "", "default": False},
        {"stream_index": 3, "codec": "flac", "language": "eng", "title": "Commentary", "default": True},
    ]
    assert service.video_metadata(path)["audio_tracks"] == expected
    assert service.video_metadata(path)["audio_tracks"] == expected
    assert len(probes) == 1
