from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from runtime_test_support import graph_for


def playback_fixture(tmp_path):
    from ab_monitor.capabilities.transcodes import TranscodeCapabilities
    from ab_monitor.playback.transcode_clients import TranscodePlaybackService
    from ab_monitor.services.transcodes import TranscodeSupervisor

    key = "a" * 64
    active, stops, starts = {key}, [], []

    def stop(payload):
        active.discard(payload["key"])
        stops.append(dict(payload))
        return {"key": payload["key"], "status": "stopped", "stopped": True}

    def start(payload):
        starts.append(dict(payload))
        return {"key": key, "status": "running", "ok": True}

    lifecycle = SimpleNamespace(
        start_transcode_payload=start,
        stop_transcode_payload=stop,
        read_transcode_status=lambda key: {"key": key, "status": "running", "transcoded_until": 1440},
        transcode_paths=lambda key: (tmp_path / key,) * 4,
    )
    service = TranscodePlaybackService(lifecycle)
    capabilities = TranscodeCapabilities(
        lambda: tmp_path,
        lambda: set(active),
        lifecycle.read_transcode_status,
        lambda *args: None,
        lambda *args: True,
        service.stop_transcode_payload,
        lambda: 1,
    )
    supervisor = TranscodeSupervisor(capabilities)
    service.attach_supervisor(supervisor)
    return service, supervisor, key, stops, starts


def test_new_playback_owner_keeps_shared_clients_and_heartbeat_frontier(tmp_path):
    service, supervisor, key, stops, starts = playback_fixture(tmp_path)
    assert service.start_transcode_payload({"client_id": "client-one"})["client_count"] == 1
    assert service.start_transcode_payload({"client_id": "client-two"})["client_count"] == 2
    shared = service.stop_transcode_payload({"key": key, "client_id": "client-one"})
    assert shared["shared"] and not shared["stopped"] and shared["client_count"] == 1
    assert not stops
    beat = service.transcode_heartbeat_payload({"key": key, "client_id": "client-two"})
    assert beat["transcoded_until"] == 1440 and beat["client_count"] == 1 and beat["ok"]
    assert service.stop_transcode_payload({"key": key, "client_id": "client-two"})["stopped"]
    assert len(stops) == 1 and supervisor.client_count(key) == 0 and len(starts) == 2


def test_new_playback_owner_rejects_invalid_client_before_start(tmp_path):
    service, _supervisor, _key, _stops, starts = playback_fixture(tmp_path)
    with pytest.raises(ValueError, match="client id"):
        service.start_transcode_payload({"client_id": "../bad"})
    assert starts == []


def test_new_playback_owner_stops_unregistered_launch_during_shutdown(tmp_path):
    service, supervisor, key, stops, _starts = playback_fixture(tmp_path)
    original = service.lifecycle.start_transcode_payload

    def closing_start(payload):
        result = original(payload)
        supervisor.begin_shutdown()
        return result

    service.lifecycle.start_transcode_payload = closing_start
    with pytest.raises(RuntimeError, match="shutting down"):
        service.start_transcode_payload({"client_id": "client-one"})
    assert stops == [{"key": key, "stop_reason": "service shutdown"}]


def runtime_config(tmp_path):
    from ab_monitor.config import AppConfig

    root = Path(__file__).resolve().parents[1]
    return AppConfig(
        root_dir=tmp_path,
        legacy_module=root / "ab_bangumi_monitor.py",
        state_db=tmp_path / "state.db",
        frontend_dist=root / "frontend-dist",
        upload_dir=tmp_path / "uploads",
        app_releases_dir=tmp_path / "app-releases",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=1,
        public_https=False,
    )


def test_actual_runtime_binds_transcode_callbacks_to_new_owner_and_local_lock(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.playback.transcoding import TranscodeService

    runtime = build_runtime(runtime_config(tmp_path), compatibility=False)
    try:
        playback = runtime.transcode_playback
        lifecycle = playback.lifecycle
        assert isinstance(lifecycle, TranscodeService)
        assert runtime.transcodes.active_keys.__self__ is lifecycle
        assert runtime.transcodes.read_status.__self__ is lifecycle
        assert runtime.transcodes.write_status.__self__ is lifecycle
        assert runtime.transcodes.stop.__self__ is playback
        assert lifecycle._coordination_path() == tmp_path / "transcode-lifecycle.lock"
        assert not hasattr(graph_for(runtime), "transcode_processes")
        assert not hasattr(graph_for(runtime), "transcode_lock")
        assert graph_for(runtime).transcode_sessions is lifecycle.sessions
    finally:
        runtime.close()


@pytest.mark.parametrize("method", ["start_transcode_payload", "stop_transcode_payload", "_build_transcode_service"])
@pytest.mark.parametrize("mutation", ["missing", "duplicate", "different"])
def test_lifecycle_gate_requires_fixed_facades_and_declared_owner_assembly(tmp_path, method, mutation):
    import ast
    import runpy

    root = Path(__file__).resolve().parents[1]
    checker = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    check = checker["transcode_lifecycle_ownership_violations"]
    assert check(root) == []
    tree = ast.parse((root / "ab_bangumi_monitor.py").read_text())
    monitor = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Monitor")
    node = next(n for n in monitor.body if isinstance(n, ast.FunctionDef) and n.name == method)
    if mutation == "missing":
        monitor.body.remove(node)
    elif mutation == "duplicate":
        monitor.body.append(ast.parse(f"def {method}(self, payload):\n    return None").body[0])
    else:
        node.body = ast.parse("return self").body
    (tmp_path / "ab_bangumi_monitor.py").write_text(ast.unparse(tree))
    assert any(method in violation for violation in check(tmp_path))


@pytest.mark.parametrize("binding", [
    "monitor.start_transcode_payload", "callback=monitor.stop_transcode_payload\nuse(callback)",
    "getattr(monitor,'start_transcode_payload')", "super().stop_transcode_payload({})",
])
def test_modern_modules_cannot_escape_through_old_transcode_lifecycle(tmp_path, binding):
    import runpy

    root = Path(__file__).resolve().parents[1]
    checker = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    source = "def build_runtime():\n" + "\n".join("    " + line for line in binding.splitlines())
    assert any("transcode lifecycle" in row for row in checker["find_violations"](target, tmp_path, source))


def test_worker_runtime_close_reaps_owned_native_child_without_supervisor(tmp_path):
    import json
    import sys

    from ab_monitor.integrations.legacy import build_runtime

    runtime = build_runtime(runtime_config(tmp_path), compatibility=False)
    graph_for(runtime).settings.ffmpeg_path = sys.executable
    lifecycle = runtime.transcode_playback.lifecycle
    key = "c" * 64
    directory = lifecycle.settings.transcode_dir / key
    handle = lifecycle.processes.spawn(key, [
        sys.executable, "-c", "import time;time.sleep(30)",
        "-hls_segment_filename", str(directory / "seg_%05d.ts"), str(directory / "index.m3u8"),
    ])
    lifecycle.register_owned(handle)
    lifecycle.write_transcode_status(key, {"key": key, "pid": handle.pid, "status": "running"})
    try:
        runtime.close()
        assert lifecycle.processes.active_handles() == ()
        assert lifecycle.processes.poll(handle) is not None
        assert lifecycle.processes.log_closed(handle)
        assert json.loads((directory / "status.json").read_text())["status"] == "stopped"
        runtime.close()
        with pytest.raises(RuntimeError, match="shutting down"):
            lifecycle.start_transcode_payload({"bangumi_id": 7, "episode": 1})
    finally:
        lifecycle.processes.stop(handle)


def test_worker_runtime_close_rejects_blocked_resolver_before_any_spawn(tmp_path):
    import threading
    from dataclasses import replace

    from ab_monitor.integrations.legacy import build_runtime

    runtime = build_runtime(runtime_config(tmp_path), compatibility=False)
    lifecycle = runtime.transcode_playback.lifecycle
    entered, release = threading.Event(), threading.Event()
    results = []

    def blocked_video(*args):
        entered.set()
        assert release.wait(5)
        return {"file": {"path": tmp_path / "absent.mkv"}}

    lifecycle.inputs = replace(lifecycle.inputs, video=blocked_video)

    def start():
        try:
            lifecycle.start_transcode_payload({"bangumi_id": 7, "episode": 1})
        except BaseException as error:
            results.append(error)

    thread = threading.Thread(target=start)
    thread.start()
    try:
        assert entered.wait(2)
        runtime.close()
        release.set()
        thread.join(3)
        assert not thread.is_alive()
        assert len(results) == 1 and isinstance(results[0], RuntimeError)
        assert "shutting down" in str(results[0])
        assert lifecycle.processes.active_handles() == ()
        assert not (lifecycle.settings.transcode_dir / "absent").exists()
    finally:
        release.set()
        thread.join(3)
        runtime.close()


def test_config_refresh_stops_old_owned_group_in_its_original_cache_directory(tmp_path):
    import json
    import sys

    from ab_monitor.integrations.legacy import build_runtime

    runtime = build_runtime(runtime_config(tmp_path), compatibility=False)
    graph_for(runtime).settings.ffmpeg_path = sys.executable
    lifecycle = runtime.transcode_playback.lifecycle
    key = "d" * 64
    old_root = lifecycle.settings.transcode_dir
    directory = old_root / key
    handle = lifecycle.processes.spawn(key, [
        sys.executable, "-c", "import time;time.sleep(30)",
        "-hls_segment_filename", str(directory / "seg_%05d.ts"), str(directory / "index.m3u8"),
    ])
    lifecycle.register_owned(handle)
    lifecycle.write_transcode_status(key, {"key": key, "pid": handle.pid, "status": "running"})
    new_root = tmp_path / "new-cache"
    graph_for(runtime).settings.transcode_dir = new_root
    try:
        result = runtime.transcodes.stop({"key": key, "stop_reason": "configuration changed"})
        assert result["stopped"]
        assert json.loads((directory / "status.json").read_text())["status"] == "stopped"
        assert not (new_root / key).exists()
        assert lifecycle.settings.transcode_dir == new_root
    finally:
        lifecycle.processes.stop(handle)
        runtime.close()


def test_stop_waits_for_concurrent_start_reuse_instead_of_killing_reused_session(tmp_path):
    import threading

    service, supervisor, key, stops, _starts = playback_fixture(tmp_path)
    assert service.start_transcode_payload({"client_id": "client-old"})["client_count"] == 1

    in_start = threading.Event()
    release_start = threading.Event()
    original_start = service.lifecycle.start_transcode_payload

    def slow_reuse(payload):
        in_start.set()
        assert release_start.wait(2)
        return original_start(payload)

    service.lifecycle.start_transcode_payload = slow_reuse
    start_out: list[dict] = []
    stop_out: list[dict] = []

    t_start = threading.Thread(target=lambda: start_out.append(service.start_transcode_payload({"client_id": "client-new"})))
    t_stop = threading.Thread(target=lambda: stop_out.append(service.stop_transcode_payload({"key": key, "client_id": "client-old"})))
    t_start.start()
    assert in_start.wait(2)
    t_stop.start()
    # Give stop thread time to hit the serialization lock while start is mid-flight.
    assert not stop_out
    release_start.set()
    t_start.join(3)
    t_stop.join(3)
    assert not t_start.is_alive() and not t_stop.is_alive()
    assert len(start_out) == 1 and start_out[0]["key"] == key
    assert len(stop_out) == 1 and stop_out[0]["shared"] is True and stop_out[0]["stopped"] is False
    assert stops == []
    assert supervisor.holders(key) == {"client-new"}


def test_queued_start_evicts_same_clients_orphaned_exclusive_leases_even_when_replace_keys_stale(tmp_path):
    from ab_monitor.capabilities.transcodes import TranscodeCapabilities
    from ab_monitor.playback.transcode_clients import TranscodePlaybackService
    from ab_monitor.services.transcodes import TranscodeSupervisor

    orphan_a = "1" * 64
    orphan_b = "2" * 64
    dead_known = "3" * 64
    target = "4" * 64
    active = {orphan_a, orphan_b}
    stops: list[dict] = []

    def stop(payload):
        active.discard(payload["key"])
        stops.append(dict(payload))
        return {"key": payload["key"], "status": "stopped", "stopped": True}

    def start(payload):
        if len(active) >= 2 and target not in active:
            return {"ok": True, "key": target, "status": "queued", "ready": False}
        active.add(target)
        return {"ok": True, "key": target, "status": "running", "ready": False}

    lifecycle = SimpleNamespace(
        start_transcode_payload=start,
        stop_transcode_payload=stop,
        read_transcode_status=lambda k: {"key": k, "status": "running" if k in active else "stopped"},
        transcode_paths=lambda k: (tmp_path / k,) * 4,
    )
    now = [100.0]
    service = TranscodePlaybackService(lifecycle)
    capabilities = TranscodeCapabilities(
        lambda: tmp_path,
        lambda: set(active),
        lifecycle.read_transcode_status,
        lambda *args: None,
        lambda *args: True,
        service.stop_transcode_payload,
        lambda: 2,
    )
    supervisor = TranscodeSupervisor(capabilities, idle_seconds=45.0, clock=lambda: now[0])
    service.attach_supervisor(supervisor)
    supervisor.register(orphan_a, "client-seeker")
    now[0] = 102.0
    supervisor.register(orphan_b, "client-seeker")

    result = service.start_transcode_payload({
        "client_id": "client-seeker",
        "replace_keys": [dead_known],
    })
    assert result["status"] == "running" and result["key"] == target
    assert set(result["replaced_keys"]) == {orphan_a, orphan_b}
    assert {row["key"] for row in stops} == {orphan_a, orphan_b}
    assert active == {target}
    assert supervisor.holders(target) == {"client-seeker"}
