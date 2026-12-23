from __future__ import annotations

import json
import subprocess
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from ab_monitor.main import create_app
from ab_monitor.media_storage import MediaStorageHang
from ab_monitor.playback.thumbnails import PlaybackThumbnailService
from fastapi.testclient import TestClient
from playback_thumbnails_parity_scenarios import observations
from runtime_test_support import jobs_for
from test_metadata_callers import config_for


def test_twenty_five_genuine_original_thumbnail_http_observations(tmp_path):
    expected = json.loads((Path(__file__).parent / "fixtures/playback_thumbnails_original.json").read_text())
    assert observations(tmp_path) == expected
    assert PlaybackThumbnailService.__module__ == "ab_monitor.playback.thumbnails"


def test_thumbnail_http_revalidates_a_stable_episode_url(tmp_path, monkeypatch):
    thumbnail = tmp_path / "first.jpg"
    thumbnail.write_bytes(b"first")
    with TestClient(create_app(config_for(tmp_path))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "test-password"}).status_code == 200
        runtime = client.app.state.runtime
        monkeypatch.setattr(runtime.thumbnails, "render", lambda *args: thumbnail)
        path = "/api/v1/library/7/episodes/1/thumbnail?v=2"
        first = client.get(path)
        assert first.status_code == 200 and first.content == b"first"
        assert first.headers["cache-control"] == "private, no-cache"
        headers = {"If-None-Match": first.headers["etag"]}
        assert client.get(path, headers=headers).status_code == 304

        thumbnail = tmp_path / "second.jpg"
        thumbnail.write_bytes(b"other")
        changed = client.get(path, headers=headers)
        assert changed.status_code == 200 and changed.content == b"other"
        assert changed.headers["etag"] != first.headers["etag"]


@pytest.mark.parametrize("stage", ["video", "trusted"])
def test_thumbnail_must_map_storage_deadline_before_generation(tmp_path, stage):
    path = tmp_path / "video.mkv"
    path.write_bytes(b"controlled")
    with TestClient(create_app(config_for(tmp_path)), raise_server_exceptions=False) as client:
        assert (
            client.post("/api/auth/setup", json={"username": "owner", "password": "test-password"}).status_code == 200
        )
        runtime = client.app.state.runtime

        def unavailable(*args):
            raise MediaStorageHang("controlled deadline")

        runtime.web_playback = replace(
            runtime.web_playback,
            video=unavailable if stage == "video" else lambda *args: {"file": {"path": path}},
            trusted_path=unavailable if stage == "trusted" else lambda p: True,
        )
        response = client.get("/api/v1/library/7/episodes/1/thumbnail")
        assert response.status_code == 503, response.text


def test_thumbnail_media_stat_must_finish_with_guarded_deadline(tmp_path, monkeypatch):
    from ab_monitor.media_storage import MediaStorageGuard

    path = (tmp_path / "video.mkv").resolve()
    path.write_bytes(b"controlled")
    entered, release, done = (threading.Event(), threading.Event(), threading.Event())
    original = Path.stat

    def stat(selected, *args, **kwargs):
        if selected == path:
            entered.set()
            assert release.wait(3)
        return original(selected, *args, **kwargs)

    def ffmpeg(command, **kwargs):
        Path(command[-1]).write_bytes(b"jpeg")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    with TestClient(create_app(config_for(tmp_path)), raise_server_exceptions=False) as client:
        assert (
            client.post("/api/auth/setup", json={"username": "owner", "password": "test-password"}).status_code == 200
        )
        runtime = client.app.state.runtime
        runtime.web_playback = replace(
            runtime.web_playback,
            video=lambda *a: {"file": {"path": path}},
            trusted_path=lambda path: True,
            storage=MediaStorageGuard(probe_timeout=0.05, root_cooldown=0.1),
        )
        monkeypatch.setattr(Path, "stat", stat)
        monkeypatch.setattr(subprocess, "run", ffmpeg)
        responses = []

        def fetch():
            try:
                responses.append(client.get("/api/v1/library/7/episodes/1/thumbnail"))
            finally:
                done.set()

        worker = threading.Thread(target=fetch)
        worker.start()
        try:
            assert entered.wait(3)
            assert done.wait(0.4), "Raw media stat blocked beyond guarded .05s operation deadline"
            assert responses[0].status_code == 503
        finally:
            release.set()
            worker.join(4)
            assert not worker.is_alive()


def new_owner(root, *, render=None, execution=None, permits=None):
    from types import SimpleNamespace

    from ab_monitor.playback.thumbnails import ThumbnailConfiguration

    media = root / "video.mkv"
    media.write_bytes(b"controlled-media")

    def default_render(command, source, *, temporary, timeout):
        temporary.write_bytes(b"jpeg")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    storage = SimpleNamespace(
        resolve_path=lambda p: p.resolve(),
        stat_path=lambda p: p.stat(),
        probe_readable=lambda p: None,
        run_thumbnail=render or default_render,
    )
    owner = PlaybackThumbnailService(
        configuration=lambda: ThumbnailConfiguration(root / "cache", "controlled"),
        video=lambda *args: {"file": {"path": media}},
        trusted_path=lambda p: True,
        storage=lambda: storage,
        execution=execution,
        permits=permits or threading.BoundedSemaphore(2),
    )
    return owner, media


@pytest.mark.parametrize("phase", ["cached", "success", "error", "publish"])
def test_thumbnail_revoked_execution_cannot_return_or_publish(tmp_path, phase):
    from ab_monitor.capabilities.external import external_execution

    active = [True]

    def check():
        if not active[0]:
            raise InterruptedError("cancelled")

    def process(command, source, *, temporary, timeout):
        if phase == "error":
            active[0] = False
            raise OSError("late process error")
        temporary.write_bytes(b"new")
        if phase == "success":
            active[0] = False
        return subprocess.CompletedProcess(command, 0, b"", b"")

    owner, media = new_owner(tmp_path, render=process)
    original = None
    if phase == "cached":
        original = owner.render(7, 11.5)
        assert original.read_bytes() == b"new"

    def commit(callback):
        if phase == "publish":
            active[0] = False
        check()
        callback()

    with pytest.raises(InterruptedError), external_execution(check, commit):
        if phase == "cached":
            active[0] = False
        owner.render(7, 11.5)
    files = list((tmp_path / "cache").glob("*"))
    assert not any(p.name.startswith(".") for p in files)
    assert files == ([original] if original else [])
    assert media.read_bytes() == b"controlled-media"
    assert owner.permits.acquire(blocking=False)
    assert owner.permits.acquire(blocking=False)


def test_thumbnail_hundred_historical_cache_reads_generate_and_write_nothing(tmp_path, monkeypatch):
    owner, media = new_owner(tmp_path)
    target = owner.render(7, 11.5, 2, 288)
    content, metadata = target.read_bytes(), target.stat()

    def reject(*args, **kwargs):
        raise AssertionError("historical cache read changed content")

    owner.storage().run_thumbnail = reject
    monkeypatch.setattr(Path, "write_bytes", reject)
    monkeypatch.setattr("ab_monitor.playback.thumbnails.os.replace", reject)
    for _ in range(100):
        assert owner.render(7, 11.5, 2, 288) == target
    assert target.read_bytes() == content and target.stat().st_mtime_ns == metadata.st_mtime_ns
    assert media.read_bytes() == b"controlled-media"


def test_thumbnail_is_regenerated_after_same_size_and_mtime_replacement(tmp_path):
    import os

    def render(command, source, *, temporary, timeout):
        temporary.write_bytes(source.read_bytes())
        return subprocess.CompletedProcess(command, 0, b"", b"")

    owner, media = new_owner(tmp_path, render=render)
    before = media.stat()
    old = owner.render(7, 11.5)
    replacement = tmp_path / "replacement.mkv"
    replacement.write_bytes(b"x" * before.st_size)
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    replacement.replace(media)
    new = owner.render(7, 11.5)
    assert new != old
    assert new.read_bytes() == media.read_bytes()
    assert old.read_bytes() == b"controlled-media"


def test_guarded_thumbnail_late_producer_cleans_only_owned_output(tmp_path, monkeypatch):
    from ab_monitor.media_storage import MediaStorageGuard

    guard = MediaStorageGuard(probe_timeout=0.05, root_cooldown=0.1)
    source = tmp_path / "video.mkv"
    source.write_bytes(b"source")
    temporary = tmp_path / ".owned.tmp.jpg"
    published = tmp_path / "published.jpg"
    published.write_bytes(b"keep")
    entered, release, cleaned = threading.Event(), threading.Event(), threading.Event()
    original = Path.unlink

    def unlink(path, *args, **kwargs):
        existed = path == temporary and path.is_file()
        value = original(path, *args, **kwargs)
        if existed:
            cleaned.set()
        return value

    def process(command, **kwargs):
        entered.set()
        assert release.wait(3)
        temporary.write_bytes(b"late")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(subprocess, "run", process)
    try:
        with pytest.raises(MediaStorageHang):
            guard.run_thumbnail(["controlled", str(temporary)], source, temporary=temporary, timeout=0.05)
        assert entered.is_set() and not temporary.exists()
    finally:
        release.set()
    assert cleaned.wait(2), "late producer left an orphan temporary JPEG"
    assert not temporary.exists() and source.read_bytes() == b"source" and published.read_bytes() == b"keep"


@pytest.mark.parametrize("target", ["source", "published", "wrong-command"])
def test_thumbnail_driver_rejects_unowned_cleanup_targets(tmp_path, target):
    from ab_monitor.media_storage import MediaStorageGuard

    path = tmp_path / ".source.tmp.jpg"
    path.write_bytes(b"input")
    temporary = (
        path if target == "source" else tmp_path / ("published.jpg" if target == "published" else ".own.tmp.jpg")
    )
    command = ["controlled", str(path if target == "wrong-command" else temporary)]
    with pytest.raises(ValueError, match="temporary"):
        MediaStorageGuard().run_thumbnail(command, path, temporary=temporary, timeout=0.05)
    assert path.read_bytes() == b"input"


@pytest.mark.parametrize("interruption", ["cancel", "reclaim"])
@pytest.mark.parametrize("outcome", ["success", "error"])
def test_actual_sqlite_thumbnail_command_does_not_block_queries_or_publish_late(tmp_path, interruption, outcome):
    from types import SimpleNamespace

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost

    rt = build_runtime(config_for(tmp_path), compatibility=False)
    actor = JobActor(user_id="owner")
    jobs = jobs_for(rt)
    identifier = jobs.submit(JobSubmission(job_type="agent_search", title="thumbnail", actor=actor)).job["id"]
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    media = tmp_path / "video.mkv"
    media.write_bytes(b"controlled-media")
    entered, release = threading.Event(), threading.Event()
    values, errors = [], []

    def process(command, source, *, temporary, timeout):
        entered.set()
        assert release.wait(10)
        if outcome == "error":
            raise OSError("late error")
        temporary.write_bytes(b"late")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    rt.web_playback = replace(
        rt.web_playback,
        video=lambda *args: {"file": {"path": media}},
        trusted_path=lambda p: True,
        storage=SimpleNamespace(
            resolve_path=lambda p: p.resolve(),
            stat_path=lambda p: p.stat(),
            probe_readable=lambda p: None,
            run_thumbnail=process,
        ),
    )

    def execute():
        try:
            with external_execution(context.checkpoint, context.commit):
                values.append(rt.thumbnails.render(7, 11.5))
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(5)
        rows = []
        reader = threading.Thread(target=lambda: rows.extend(jobs.get(identifier) for _ in range(100)))
        reader.start()
        reader.join(3)
        assert not reader.is_alive() and len(rows) == 100, "thumbnail held job storage lock"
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
        assert not worker.is_alive() and not values and len(errors) == 1
        assert isinstance(errors[0], ExecutionCanceled if interruption == "cancel" else ExecutionLost)
        assert jobs.get(identifier)["exec_token"] == token
        assert list((tmp_path / "static/episode-thumbnails").iterdir()) == []
        assert media.read_bytes() == b"controlled-media"
    finally:
        rt.close()


def test_actual_two_thumbnail_threads_keep_execution_context_separate(tmp_path):
    from ab_monitor.capabilities.external import external_execution

    barrier = threading.Barrier(2)
    revoked = threading.Event()
    values, errors = {}, {}

    def process(command, source, *, temporary, timeout):
        barrier.wait(timeout=5)
        temporary.write_bytes(b"jpeg")
        if source.name == "cancelled.mkv":
            revoked.set()
        return subprocess.CompletedProcess(command, 0, b"", b"")

    owner, media = new_owner(tmp_path, render=process)
    cancelled = tmp_path / "cancelled.mkv"
    media.rename(cancelled)
    healthy = tmp_path / "healthy.mkv"
    healthy.write_bytes(b"healthy")
    owner.video = lambda item, *args: {"file": {"path": cancelled if item == 1 else healthy}}

    def execute(identifier):
        def check():
            if identifier == 1 and revoked.is_set():
                raise InterruptedError("only this execution cancelled")

        try:
            with external_execution(check):
                values[identifier] = owner.render(identifier, 11.5)
        except Exception as error:
            errors[identifier] = error

    workers = [threading.Thread(target=execute, args=(i,)) for i in [1, 2]]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(6)
        assert not worker.is_alive()
    assert set(values) == {2} and values[2].read_bytes() == b"jpeg"
    assert isinstance(errors.get(1), InterruptedError)
    assert list((tmp_path / "cache").iterdir()) == [values[2]]


def test_thumbnail_owner_executes_in_source_proven_child_without_old_imports(tmp_path):
    import os
    import sys

    source = Path(__file__).resolve().parents[1]
    script = """from pathlib import Path
import subprocess,sys
from types import SimpleNamespace
from ab_monitor.playback.thumbnails import PlaybackThumbnailService,ThumbnailConfiguration
root=Path(sys.argv[1]);directory=Path(sys.argv[2]);media=directory/'video.mkv';media.write_bytes(b'controlled')
assert Path(sys.modules[PlaybackThumbnailService.__module__].__file__).resolve()==root/'backend/ab_monitor/playback/thumbnails.py'
def render(command,path,*,temporary,timeout):
 temporary.write_bytes(b'jpeg');return subprocess.CompletedProcess(command,0,b'',b'')
storage=SimpleNamespace(resolve_path=lambda p:p.resolve(),stat_path=lambda p:p.stat(),probe_readable=lambda p:None,run_thumbnail=render)
owner=PlaybackThumbnailService(configuration=lambda:ThumbnailConfiguration(directory/'cache','controlled'),video=lambda *a:{'file':{'path':media}},trusted_path=lambda p:True,storage=lambda:storage)
assert owner.render(7,11.5).read_bytes()==b'jpeg'
assert not {'ab_bangumi_monitor','ab_monitor_legacy_core'} & set(sys.modules)
print('source-proven independent thumbnail execution')
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(source), str(tmp_path)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(source / "backend")},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "source-proven" in result.stdout


@pytest.mark.parametrize(
    "mutation",
    [
        "inline-stat",
        "inline-process",
        "old-semaphore",
        "missing-auth",
        "duplicate-route",
        "renamed-route",
        "missing-route",
    ],
)
def test_thumbnail_gate_rejects_inline_business_and_missing_auth(tmp_path, mutation):
    import ast
    import copy
    import runpy

    root = Path(__file__).resolve().parents[1]
    tree = ast.parse((root / "backend/ab_monitor/main.py").read_text())
    endpoint = copy.deepcopy(
        next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "episode_thumbnail")
    )
    nodes = [endpoint]
    if mutation == "inline-stat":
        endpoint.body.insert(0, ast.parse("Path('media').stat()").body[0])
    elif mutation == "inline-process":
        endpoint.body.insert(0, ast.parse("subprocess.run(['ffmpeg'])").body[0])
    elif mutation == "old-semaphore":
        nodes += ast.parse("_THUMBNAIL_SEMAPHORE = threading.Semaphore(2)").body
    elif mutation == "missing-auth":
        endpoint.args.defaults[-1] = ast.Constant(None)
    elif mutation == "duplicate-route":
        nodes.append(copy.deepcopy(endpoint))
    elif mutation == "renamed-route":
        endpoint.name = "thumbnail_reimplementation"
    else:
        nodes = ast.parse("def create_app(config=None): pass").body
    target = tmp_path / "backend/ab_monitor/main.py"
    target.parent.mkdir(parents=True)
    target.write_text(ast.unparse(ast.Module(body=nodes, type_ignores=[])))
    checker = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_thumbnail_owner_actual_synthetic_ffmpeg_and_historical_jpeg_reuse(tmp_path):
    import os
    import shutil
    from types import SimpleNamespace

    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.thumbnails import ThumbnailConfiguration

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("Actual FFmpeg unavailable locally; isolated remote execution is mandatory")
    source = tmp_path / "synthetic.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x240:r=25",
            "-t",
            "3.2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(source),
        ],
        check=True,
        timeout=30,
    )
    guarded = MediaStorageGuard()
    owner = PlaybackThumbnailService(
        configuration=lambda: ThumbnailConfiguration(tmp_path / "cache", ffmpeg),
        video=lambda *args: {"file": {"path": source}},
        trusted_path=lambda p: p == source.resolve(),
        storage=lambda: guarded,
    )
    master = owner.render(7, 11.5)
    reduced = owner.render(7, 11.5, width=288)

    def size(path):
        result = subprocess.run(
            [ffprobe, "-v", "error", "-show_streams", "-of", "json", str(path)],
            check=True,
            capture_output=True,
            timeout=15,
        )
        data = json.loads(result.stdout)["streams"][0]
        return data["codec_name"], data["width"], data["height"]

    assert size(master) == ("mjpeg", 640, 480)
    assert size(reduced) == ("mjpeg", 288, 216)
    unchanged = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in [master, reduced]}
    calls = []
    # Warm reads still use bounded media identity reads, but generate nothing.
    owner.storage = lambda: SimpleNamespace(
        resolve_path=guarded.resolve_path,
        stat_path=guarded.stat_path,
        probe_readable=guarded.probe_readable,
        run_thumbnail=lambda *a, **kw: calls.append(a),
    )
    for _ in range(100):
        assert owner.render(7, 11.5) == master
        assert owner.render(7, 11.5, width=288) == reduced
    assert calls == []
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in [master, reduced]} == unchanged
    owner.storage = lambda: guarded
    before = source.stat()
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
    changed = owner.render(7, 11.5)
    assert changed != master and master.is_file()
    assert size(changed) == ("mjpeg", 640, 480)
    assert not list((tmp_path / "cache").glob(".*.tmp.jpg"))
    receipt = {
        "input": "synthetic-lavfi-only",
        "production_media_used": False,
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "master_jpeg": [640, 480],
        "resized_jpeg": [288, 216],
        "warm_calls": 200,
        "warm_process_calls": 0,
        "cache_bytes_and_mtimes_preserved": True,
        "mtime_invalidation": True,
        "old_cache_preserved": True,
        "orphan_temporaries": 0,
    }
    proof = Path(__file__).resolve().parents[1] / ".codex-test-results/thumbnail-real-tools-proof.json"
    proof.parent.mkdir(exist_ok=True)
    proof.write_text(json.dumps(receipt) + "\n")


def test_thumbnail_command_timeout_does_not_poison_healthy_source_fallback(tmp_path, monkeypatch):
    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.thumbnails import ThumbnailConfiguration

    source = tmp_path / "media.mkv"
    source.write_bytes(b"source")
    calls = []

    def render(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        Path(command[-1]).write_bytes(b"fallback-jpeg")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", render)
    guard = MediaStorageGuard()
    owner = PlaybackThumbnailService(
        configuration=lambda: ThumbnailConfiguration(tmp_path / "cache", "controlled"),
        video=lambda *a: {"file": {"path": source}},
        trusted_path=lambda p: True,
        storage=lambda: guard,
    )
    assert owner.render(7, 1).read_bytes() == b"fallback-jpeg"
    assert len(calls) == 2 and "-ss" in calls[1]
    guard.probe_readable(source)


def test_thumbnail_late_cleanup_includes_worker_startup_delay(tmp_path, monkeypatch):
    from ab_monitor.media_storage import MediaStorageGuard

    source, temporary = tmp_path / "source", tmp_path / ".owned.tmp.jpg"
    source.write_bytes(b"source")
    now = [1000.0]
    monkeypatch.setattr("ab_monitor.media_storage.time.monotonic", lambda: now[0])
    guard = MediaStorageGuard()

    def queued(path, operation, timeout, execute):
        now[0] += timeout + 0.001
        return execute()

    def render(command, **kwargs):
        temporary.write_bytes(b"late-jpeg")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(guard, "_run", queued)
    monkeypatch.setattr(subprocess, "run", render)
    guard.run_thumbnail(["controlled", str(temporary)], source, temporary=temporary, timeout=0.05)
    assert not temporary.exists() and source.read_bytes() == b"source"


def test_thumbnail_capture_refuses_replaying_migrated_code_as_original(tmp_path):
    import os
    import sys

    root = Path(__file__).resolve().parents[1]
    target = tmp_path / "forbidden-original.json"
    result = subprocess.run(
        [
            sys.executable,
            str(root / "tools/playback_thumbnails_parity_capture.py"),
            "--source-root",
            str(root),
            "--output",
            str(target),
        ],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root / "backend")},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0 and "Refuse migrated thumbnail endpoint" in result.stderr
    assert not target.exists()


def test_actual_runtime_thumbnail_uses_current_fixed_capabilities(tmp_path):
    from types import SimpleNamespace

    from ab_monitor.integrations.legacy import build_runtime

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    assert not hasattr(runtime, "_monitor")
    try:
        original = runtime.web_playback
        calls = []
        commands = []
        for index in [1, 2]:
            media = tmp_path / f"source-{index}.mkv"
            media.write_bytes(b"controlled")

            def video(item, episode, file, episode_kind="tv", *, path=media):
                calls.append((item, episode, file))
                return {"file": {"path": path}}

            def render(command, path, *, temporary, timeout):
                commands.append(command)
                temporary.write_bytes(b"jpeg")
                return subprocess.CompletedProcess(command, 0, b"", b"")

            storage = SimpleNamespace(
                resolve_path=lambda p: p.resolve(),
                stat_path=lambda p: p.stat(),
                probe_readable=lambda p: None,
                run_thumbnail=render,
            )
            runtime.web_playback = replace(
                original,
                video=video,
                trusted_path=lambda p: True,
                ffmpeg_path=lambda n=index: f"configured-{n}",
                storage=storage,
            )
            assert runtime.thumbnails.render(7, 11.5, file=3, width=288).read_bytes() == b"jpeg"
        assert calls == [(7, 11.5, 3), (7, 11.5, 3)]
        assert [cmd[0] for cmd in commands] == ["configured-1", "configured-2"]
    finally:
        runtime.close()
