from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.services.transcodes import TranscodeSupervisor, normalize_transcode_client_id
from capability_test_support import transcode_test_ports


class FakeMonitor:
    def __init__(self, root: Path) -> None:
        self.settings = SimpleNamespace(transcode_dir=root)
        self.transcode_lock = threading.RLock()
        self.active: set[str] = set()
        self.stopped: list[str] = []

    def collect_active_transcode_keys_locked(self) -> set[str]:
        return set(self.active)

    def read_transcode_status(self, key: str) -> dict[str, Any]:
        path = self.settings.transcode_dir / key / "status.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        return {"ok": True, "key": key, "status": "idle", "ready": False}

    def write_transcode_status(self, key: str, value: dict[str, Any]) -> None:
        path = self.settings.transcode_dir / key / "status.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def transcode_pid_running(self, key: str, status: dict[str, Any]) -> bool:
        del key, status
        return False

    def stop_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        key = str(payload["key"])
        self.active.discard(key)
        self.stopped.append(key)
        return {"ok": True, "key": key, "status": "stopped", "stopped": True}


def test_transcode_client_id_validation() -> None:
    assert normalize_transcode_client_id("client-1234") == "client-1234"
    assert normalize_transcode_client_id(None) == ""
    with pytest.raises(ValueError):
        normalize_transcode_client_id("../bad")


def test_release_keeps_shared_transcode_until_last_client_leaves(tmp_path: Path) -> None:
    clock = [100.0]
    monitor = FakeMonitor(tmp_path)
    key = "a" * 64
    supervisor = TranscodeSupervisor(transcode_test_ports(monitor), idle_seconds=10, clock=lambda: clock[0])

    assert supervisor.register(key, "client-one")
    assert supervisor.register(key, "client-two")
    assert supervisor.release(key, "client-one") is True
    assert supervisor.client_count(key) == 1
    assert supervisor.release(key, "client-two") is False


def test_idle_transcode_is_reaped_after_lease_expires(tmp_path: Path) -> None:
    clock = [100.0]
    monitor = FakeMonitor(tmp_path)
    key = "b" * 64
    monitor.active.add(key)
    supervisor = TranscodeSupervisor(
        transcode_test_ports(monitor),
        idle_seconds=10,
        startup_grace_seconds=0,
        clock=lambda: clock[0],
    )
    supervisor.register(key, "client-one")

    clock[0] += 9
    assert supervisor.reap_once() == []
    clock[0] += 2
    assert supervisor.reap_once() == [key]
    assert monitor.stopped == [key]


def test_heartbeat_extends_transcode_lease(tmp_path: Path) -> None:
    clock = [100.0]
    monitor = FakeMonitor(tmp_path)
    key = "c" * 64
    monitor.active.add(key)
    supervisor = TranscodeSupervisor(
        transcode_test_ports(monitor),
        idle_seconds=10,
        startup_grace_seconds=0,
        clock=lambda: clock[0],
    )
    supervisor.register(key, "client-one")

    clock[0] += 8
    supervisor.touch(key, "client-one")
    clock[0] += 8
    assert supervisor.reap_once() == []
    assert key in monitor.active


def test_starting_guard_prevents_reaper_race_before_key_registration(tmp_path: Path) -> None:
    clock = [100.0]
    monitor = FakeMonitor(tmp_path)
    key = "6" * 64
    supervisor = TranscodeSupervisor(
        transcode_test_ports(monitor),
        idle_seconds=10,
        startup_grace_seconds=0,
        clock=lambda: clock[0],
    )

    with supervisor.starting():
        monitor.active.add(key)
        assert supervisor.reap_once() == []
        assert key in monitor.active
        assert supervisor.register(key, "client-starting")

    clock[0] += 1
    assert supervisor.reap_once() == []
    assert key in monitor.active


def test_startup_reconciliation_clears_dead_running_and_queued_states(tmp_path: Path) -> None:
    monitor = FakeMonitor(tmp_path)
    running_key = "d" * 64
    queued_key = "e" * 64
    monitor.write_transcode_status(
        running_key,
        {"ok": True, "key": running_key, "status": "running", "ready": False, "pid": 999999},
    )
    monitor.write_transcode_status(
        queued_key,
        {"ok": True, "key": queued_key, "status": "queued", "ready": False},
    )
    supervisor = TranscodeSupervisor(transcode_test_ports(monitor))

    assert supervisor.reconcile_stale_statuses() == 2
    assert monitor.read_transcode_status(running_key)["status"] == "stopped"
    assert monitor.read_transcode_status(queued_key)["status"] == "idle"


def test_shutdown_stops_every_active_transcode(tmp_path: Path) -> None:
    monitor = FakeMonitor(tmp_path)
    first = "f" * 64
    second = "1" * 64
    monitor.active.update({first, second})
    supervisor = TranscodeSupervisor(transcode_test_ports(monitor))

    supervisor.shutdown()

    assert set(monitor.stopped) == {first, second}
    assert not monitor.active


def test_cache_cleanup_preserves_live_lease_and_removes_abandoned_cache(tmp_path: Path) -> None:
    monotonic = [100.0]
    wall = [10_000.0]
    monitor = FakeMonitor(tmp_path)
    live = "2" * 64
    abandoned = "3" * 64
    for key, state in ((live, "ready"), (abandoned, "stopped")):
        directory = tmp_path / key
        directory.mkdir()
        (directory / "seg_00000.ts").write_bytes(b"x" * 128)
        monitor.write_transcode_status(
            key,
            {"ok": True, "key": key, "status": state, "ready": state == "ready"},
        )
        old = wall[0] - 7200
        for entry in directory.iterdir():
            os.utime(entry, (old, old))
    supervisor = TranscodeSupervisor(
        transcode_test_ports(monitor),
        idle_seconds=10,
        failed_cache_grace_seconds=3600,
        cache_max_age_seconds=24 * 3600,
        clock=lambda: monotonic[0],
        wall_clock=lambda: wall[0],
    )
    supervisor.register(live, "client-live")

    result = supervisor.cleanup_cache_once(force=True)

    assert result["removed"] == 1
    assert (tmp_path / live).is_dir()
    assert not (tmp_path / abandoned).exists()


def test_cache_cleanup_defers_while_transcode_start_is_in_flight(tmp_path: Path) -> None:
    monitor = FakeMonitor(tmp_path)
    wall = [30_000.0]
    restarting = "6" * 64
    directory = tmp_path / restarting
    directory.mkdir()
    (directory / "seg_00000.ts").write_bytes(b"x" * 128)
    monitor.write_transcode_status(
        restarting,
        {"ok": True, "key": restarting, "status": "stopped", "ready": False},
    )
    old = wall[0] - 7200
    for entry in directory.iterdir():
        os.utime(entry, (old, old))
    supervisor = TranscodeSupervisor(
        transcode_test_ports(monitor),
        failed_cache_grace_seconds=3600,
        cache_max_age_seconds=24 * 3600,
        clock=lambda: 100.0,
        wall_clock=lambda: wall[0],
    )

    # The start path re-creates this directory before its lease is registered:
    # cleanup must not rmtree the tree ffmpeg is about to write into.
    with supervisor.starting():
        result = supervisor.cleanup_cache_once(force=True)
        assert result["removed"] == 0
        assert directory.is_dir()

    result = supervisor.cleanup_cache_once(force=True)

    assert result["removed"] == 1
    assert not directory.exists()


def test_cache_cleanup_evicts_oldest_until_under_capacity(tmp_path: Path) -> None:
    monitor = FakeMonitor(tmp_path)
    wall = [20_000.0]
    oldest = "4" * 64
    newest = "5" * 64
    for index, key in enumerate((oldest, newest)):
        directory = tmp_path / key
        directory.mkdir()
        (directory / "seg_00000.ts").write_bytes(b"x" * 128)
        monitor.write_transcode_status(
            key,
            {"ok": True, "key": key, "status": "ready", "ready": True},
        )
        stamp = wall[0] - 100 + index
        for entry in directory.iterdir():
            os.utime(entry, (stamp, stamp))
    supervisor = TranscodeSupervisor(
        transcode_test_ports(monitor),
        cache_max_bytes=200,
        cache_max_age_seconds=24 * 3600,
        wall_clock=lambda: wall[0],
    )
    supervisor.cache_max_bytes = 200

    result = supervisor.cleanup_cache_once(force=True)

    assert result["removed"] >= 1
    assert not (tmp_path / oldest).exists()
