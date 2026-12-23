from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.services.transcodes import (
    TranscodeSupervisor,
    normalize_transcode_client_id,
    release_exclusive_stale_leases,
    slots_exhausted,
)
from capability_test_support import transcode_test_ports

import ab_bangumi_monitor as legacy_core

TRANSCODE_ENCODE_POLICY_VERSION = legacy_core.TRANSCODE_ENCODE_POLICY_VERSION
TRANSCODE_PROFILES = legacy_core.TRANSCODE_PROFILES
read_transcode_playlist_state = legacy_core.read_transcode_playlist_state
resolve_transcode_profile = legacy_core.resolve_transcode_profile
transcode_multi_variant_tiers = legacy_core.transcode_multi_variant_tiers
transcode_profile_ladder = legacy_core.transcode_profile_ladder
transcode_variant_prefix = legacy_core.transcode_variant_prefix


class ReplaceMonitor:
    """Minimal monitor double for slot-replacement coordination tests."""

    def __init__(self, root: Path, max_active: int = 2) -> None:
        self.settings = SimpleNamespace(transcode_dir=root, transcode_max_active=max_active)
        self.transcode_lock = threading.RLock()
        self.active: set[str] = set()
        self.stopped: list[dict[str, Any]] = []

    def collect_active_transcode_keys_locked(self) -> set[str]:
        return set(self.active)

    def read_transcode_status(self, key: str) -> dict[str, Any]:
        path = self.settings.transcode_dir / key / "status.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        return {"ok": True, "key": key, "status": "running", "ready": False}

    def write_transcode_status(self, key: str, value: dict[str, Any]) -> None:
        path = self.settings.transcode_dir / key / "status.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def transcode_pid_running(self, key: str, status: dict[str, Any]) -> bool:
        del key, status
        return True

    def stop_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        key = str(payload["key"])
        self.active.discard(key)
        self.stopped.append(payload)
        return {"ok": True, "key": key, "status": "stopped", "stopped": True}


def test_profile_whitelist_rejects_unknown_ids() -> None:
    profile, kind = resolve_transcode_profile("p480")
    assert kind == "profile" and profile is not None and profile["height"] == 480
    assert resolve_transcode_profile("auto") == (None, "auto")
    # Unknown or absent ids fall back to the legacy CRF path instead of
    # trusting arbitrary client values.
    assert resolve_transcode_profile("p9999;extra")[1] == "legacy"
    assert resolve_transcode_profile(None)[1] == "legacy"
    assert resolve_transcode_profile("-b:v 99999k")[1] == "legacy"


def test_profile_ladder_caps_at_source_height() -> None:
    ladder = transcode_profile_ladder(480)
    assert [tier["id"] for tier in ladder] == ["p360", "p480"]
    full = transcode_profile_ladder(None)
    assert [tier["id"] for tier in full] == ["p360", "p480", "p720", "p1080"]
    assert TRANSCODE_PROFILES["p1080"]["maxrate_kbps"] > TRANSCODE_PROFILES["p1080"]["video_kbps"]


def test_multi_variant_tiers_gating() -> None:
    assert [tier["id"] for tier in transcode_multi_variant_tiers(1080)] == ["p720", "p360"]
    assert [tier["id"] for tier in transcode_multi_variant_tiers(480)] == ["p480", "p360"]
    assert transcode_multi_variant_tiers(360) == []
    assert transcode_multi_variant_tiers(None) == []


def test_variant_prefix_versions_profile_cache_keys() -> None:
    legacy = transcode_variant_prefix(720, None, "legacy", [])
    # Existing caches keep their original naming: no forced invalidation.
    assert legacy == ["h720"]

    profiled = transcode_variant_prefix(
        480, TRANSCODE_PROFILES["p480"], "profile", []
    )
    assert profiled == ["h480", "profp480", f"enc{TRANSCODE_ENCODE_POLICY_VERSION}"]

    tiers = transcode_multi_variant_tiers(1080)
    multi = transcode_variant_prefix(720, None, "auto", tiers)
    assert multi == ["auto", "t720", "t360", f"enc{TRANSCODE_ENCODE_POLICY_VERSION}"]


def _write_variant(root: Path, name: str, segments: int, *, ended: bool, duration: float = 2.0, prefix: str = "seg") -> None:
    lines = ["#EXTM3U", "#EXT-X-VERSION:3"]
    for index in range(segments):
        lines.append(f"#EXTINF:{duration:.3f},")
        lines.append(f"{prefix}_{index:05d}.ts")
    if ended:
        lines.append("#EXT-X-ENDLIST")
    (root / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _touch_variant_segments(root: Path, prefix: str, count: int) -> None:
    for index in range(count):
        (root / f"{prefix}_{index:05d}.ts").write_bytes(b"x" * 32)


def _write_master(root: Path, variants: list[str]) -> None:
    rows = ["#EXTM3U", "#EXT-X-VERSION:3"]
    for position, variant in enumerate(variants):
        rows.append(f'#EXT-X-STREAM-INF:BANDWIDTH={1000000 + position},NAME="{variant}"')
        rows.append(variant)
    (root / "index.m3u8").write_text("\n".join(rows) + "\n", encoding="utf-8")


def test_playlist_state_master_requires_all_variants_usable(tmp_path: Path) -> None:
    # 两个变体都已有分片(720p 4s、480p 2s) → ready, EVENT 未完成.
    _write_variant(tmp_path, "stream_0.m3u8", 2, ended=False)
    _touch_variant_segments(tmp_path, "seg", 2)
    _write_variant(tmp_path, "stream_1.m3u8", 1, ended=False, prefix="s1")
    _touch_variant_segments(tmp_path, "s1", 1)
    _write_master(tmp_path, ["stream_0.m3u8", "stream_1.m3u8"])
    state = read_transcode_playlist_state(tmp_path / "index.m3u8", tmp_path)
    assert state["ready"] is True
    assert state["finished"] is False
    # 共同前沿 = 最慢变体(2s), 不是最长(4s)也不是求和(6s)。
    assert state["transcoded_seconds"] == pytest.approx(2.0)
    assert state["variant_frontiers"]["stream_0.m3u8"] == pytest.approx(4.0)
    assert state["variant_frontiers"]["stream_1.m3u8"] == pytest.approx(2.0)


def test_playlist_state_master_not_ready_while_any_variant_lags(tmp_path: Path) -> None:
    # 480p 变体一个分片都没有(延迟产出): master 不得 ready.
    _write_variant(tmp_path, "stream_0.m3u8", 2, ended=False)
    _touch_variant_segments(tmp_path, "seg", 2)
    (tmp_path / "stream_1.m3u8").write_text("#EXTM3U\n", encoding="utf-8")
    _write_master(tmp_path, ["stream_0.m3u8", "stream_1.m3u8"])
    state = read_transcode_playlist_state(tmp_path / "index.m3u8", tmp_path)
    assert state["ready"] is False
    assert state["finished"] is False
    assert state["transcoded_seconds"] == 0.0
    assert state["variant_frontiers"]["stream_0.m3u8"] == pytest.approx(4.0)


def test_playlist_state_master_finished_requires_all_variants_ended(tmp_path: Path) -> None:
    _write_variant(tmp_path, "stream_0.m3u8", 2, ended=False)
    _touch_variant_segments(tmp_path, "seg", 2)
    _write_variant(tmp_path, "stream_1.m3u8", 2, ended=True, prefix="s1")
    _touch_variant_segments(tmp_path, "s1", 2)
    _write_master(tmp_path, ["stream_0.m3u8", "stream_1.m3u8"])
    state = read_transcode_playlist_state(tmp_path / "index.m3u8", tmp_path)
    # 一个变体结束而另一个仍在产出: 整体仍是 EVENT, 不是 VOD.
    assert state["ready"] is True
    assert state["finished"] is False
    # 全部结束后才 finished.
    _write_variant(tmp_path, "stream_0.m3u8", 2, ended=True)
    (tmp_path / "index.m3u8").write_text(
        (tmp_path / "index.m3u8").read_text(encoding="utf-8") + "#EXT-X-ENDLIST\n", encoding="utf-8",
    )
    state = read_transcode_playlist_state(tmp_path / "index.m3u8", tmp_path)
    assert state["finished"] is True


def test_playlist_state_missing_segment_files_block_ready(tmp_path: Path) -> None:
    # 清单宣告了分片但文件不存在(temp_file 发布竞态): 不能 ready.
    _write_variant(tmp_path, "stream_0.m3u8", 2, ended=False)
    _touch_variant_segments(tmp_path, "seg", 1)  # 只有第 0 个存在。
    _write_master(tmp_path, ["stream_0.m3u8"])
    state = read_transcode_playlist_state(tmp_path / "index.m3u8", tmp_path)
    assert state["ready"] is False


def test_playlist_state_read_failure_is_never_ready(tmp_path: Path) -> None:
    master = tmp_path / "index.m3u8"
    master.write_text("#EXTM3U\n", encoding="utf-8")
    # 目录不可读(用文件充当目录触发 OSError) → 不 ready.
    blocker = tmp_path / "stream_0.m3u8"
    blocker.mkdir()
    _write_master(tmp_path, ["stream_0.m3u8"])
    state = read_transcode_playlist_state(master, tmp_path)
    assert state["ready"] is False
    assert state["finished"] is False


def test_playlist_state_single_playlist_still_works(tmp_path: Path) -> None:
    _write_variant(tmp_path, "index.m3u8", 3, ended=True)
    _touch_variant_segments(tmp_path, "seg", 3)
    state = read_transcode_playlist_state(tmp_path / "index.m3u8", tmp_path)
    assert state["ready"] is True
    assert state["finished"] is True
    assert state["transcoded_seconds"] == pytest.approx(6.0)
    # 分片缺失时单档也不能 ready.
    (tmp_path / "seg_00002.ts").unlink()
    state = read_transcode_playlist_state(tmp_path / "index.m3u8", tmp_path)
    assert state["ready"] is False


def test_held_exclusively_by_tracks_sole_lease(tmp_path: Path) -> None:
    monitor = ReplaceMonitor(tmp_path)
    supervisor = TranscodeSupervisor(transcode_test_ports(monitor), idle_seconds=10, clock=lambda: 100.0)
    key = "a" * 64
    supervisor.register(key, "client-one")
    assert supervisor.held_exclusively_by(key, "client-one") is True
    supervisor.register(key, "client-two")
    assert supervisor.held_exclusively_by(key, "client-one") is False
    assert supervisor.holders(key) == {"client-one", "client-two"}
    supervisor.release(key, "client-two")
    assert supervisor.held_exclusively_by(key, "client-one") is True
    assert supervisor.held_exclusively_by(key, "") is False
    assert supervisor.held_exclusively_by("zzz", "client-one") is False


def test_exclusive_replace_only_frees_own_slots(tmp_path: Path) -> None:
    monitor = ReplaceMonitor(tmp_path, max_active=2)
    key_mine = "1" * 64
    key_shared = "2" * 64
    monitor.active.update({key_mine, key_shared})
    supervisor = TranscodeSupervisor(transcode_test_ports(monitor), idle_seconds=30, clock=lambda: 100.0)
    supervisor.register(key_mine, "client-me")
    supervisor.register(key_shared, "viewer-2")
    supervisor.register(key_shared, "client-me")

    released = release_exclusive_stale_leases(
        transcode_test_ports(monitor),
        supervisor,
        {
            "client_id": "client-me",
            "replace_keys": [key_mine, key_shared, "not-a-key", "3" * 64],
        },
    )
    # Only the exclusively held task is freed; the shared task (another
    # viewer still watches) and unknown keys are never stopped.
    assert released == [key_mine]
    assert [row["key"] for row in monitor.stopped] == [key_mine]
    assert monitor.stopped[0]["client_id"] == "client-me"
    assert key_shared in monitor.active


def test_replace_skips_when_slots_free_or_shared(tmp_path: Path) -> None:
    monitor = ReplaceMonitor(tmp_path, max_active=2)
    supervisor = TranscodeSupervisor(transcode_test_ports(monitor), idle_seconds=30, clock=lambda: 100.0)
    key = "a" * 64
    monitor.active.add(key)
    supervisor.register(key, "client-me")

    # A free slot means the new source starts first; nothing is replaced.
    assert release_exclusive_stale_leases(
        transcode_test_ports(monitor), supervisor, {"client_id": "client-me", "replace_keys": [key]}
    ) == []
    assert monitor.stopped == []

    # Without client identity or replace_keys nothing is ever stopped,
    # even with every slot busy.
    monitor.active.add("b" * 64)
    assert slots_exhausted(transcode_test_ports(monitor)) is True
    assert release_exclusive_stale_leases(transcode_test_ports(monitor), supervisor, {"replace_keys": [key]}) == []
    assert release_exclusive_stale_leases(transcode_test_ports(monitor), supervisor, {"client_id": "client-me"}) == []
    assert monitor.stopped == []


def test_normalize_transcode_client_id_still_guards() -> None:
    assert normalize_transcode_client_id("web-1234_ab:cd") == "web-1234_ab:cd"
    with pytest.raises(ValueError):
        normalize_transcode_client_id("../escape")
