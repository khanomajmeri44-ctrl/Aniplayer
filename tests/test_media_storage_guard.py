from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from ab_monitor import media_storage_roots
from ab_monitor.media_storage import MEDIA_STORAGE_GUARD, MediaStorageBusy, MediaStorageGuard, MediaStorageHang


def _sleep_cmd(seconds: float) -> list[str]:
    return [sys.executable, "-c", f"import time; time.sleep({seconds})"]


def test_run_probe_returns_successful_process(tmp_path: Path) -> None:
    guard = MediaStorageGuard(probe_timeout=5.0)
    target = tmp_path / "media.mkv"
    target.write_bytes(b"x")
    result = guard.run_probe([sys.executable, "-c", "print('ok')"], target, timeout=5.0)
    assert result.returncode == 0
    assert result.stdout.strip() == b"ok"
    assert not guard.check_blocked(target)


def test_run_probe_hang_raises_and_blocks_root(tmp_path: Path) -> None:
    guard = MediaStorageGuard(probe_timeout=0.5, root_cooldown=5.0)
    target = tmp_path / "wedged.mkv"
    target.write_bytes(b"x")
    with pytest.raises(MediaStorageHang):
        guard.run_probe(_sleep_cmd(30), target, timeout=0.5)
    # 悬挂即冷却: 同根其他文件的探测也必须快速失败, 不再产生新进程。
    assert guard.check_blocked(target)
    sibling = tmp_path / "other.mkv"
    sibling.write_bytes(b"x")
    with pytest.raises(MediaStorageHang):
        guard.run_probe([sys.executable, "-c", "print('ok')"], sibling, timeout=0.5)


def test_run_probe_blocked_root_spawns_no_new_process(tmp_path: Path) -> None:
    guard = MediaStorageGuard(probe_timeout=0.5, root_cooldown=5.0)
    target = tmp_path / "wedged.mkv"
    target.write_bytes(b"x")
    # Observe our own launch boundary, including short-lived probes that
    # would be invisible in before/after counts of unrelated host processes.
    with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as launch:
        with pytest.raises(MediaStorageHang):
            guard.run_probe(_sleep_cmd(30), target, timeout=0.5)
        launch.assert_called_once()
        assert guard.check_blocked(target)
        with pytest.raises(MediaStorageHang):
            guard.run_probe(_sleep_cmd(30), target, timeout=0.5)
        with pytest.raises(MediaStorageHang):
            guard.run_probe(_sleep_cmd(1), target.with_name("sibling.mkv"), timeout=0.5)
        launch.assert_called_once()


def test_probe_readable_blocked_then_note_success_clears(tmp_path: Path) -> None:
    guard = MediaStorageGuard(probe_timeout=0.5, root_cooldown=5.0)
    target = tmp_path / "wedged.mkv"
    target.write_bytes(b"x")
    with pytest.raises(MediaStorageHang):
        guard.run_probe(_sleep_cmd(30), target, timeout=0.5)
    # 冷却期内可读性探针同样快速失败(不产生新 I/O)。
    with pytest.raises(MediaStorageHang):
        guard.probe_readable(target, timeout=0.5)
    # A timed subprocess may still be publishing its final TimeoutExpired.
    # Test explicit recovery after that producer has actually cleaned up.
    deadline = time.monotonic() + 2
    while guard._inflight and time.monotonic() < deadline:
        time.sleep(0.005)
    assert not guard._inflight
    guard.note_success(target)
    assert not guard.check_blocked(target)
    # 换同根的新文件验证恢复后的探测。
    sibling = tmp_path / "recovered.mkv"
    sibling.write_bytes(b"x")
    guard.probe_readable(sibling, timeout=2.0)


def test_probe_readable_reports_missing_file(tmp_path: Path) -> None:
    guard = MediaStorageGuard(probe_timeout=2.0)
    with pytest.raises(FileNotFoundError):
        guard.probe_readable(tmp_path / "missing.mkv", timeout=2.0)


def test_readable_file_does_not_report_storage_hang_during_metadata_probe(tmp_path: Path, monkeypatch) -> None:
    """Playback's read check must tolerate a healthy overlapping metadata request."""
    guard = MediaStorageGuard()
    target = tmp_path / "healthy.mkv"
    target.write_bytes(b"readable")
    started = threading.Event()
    release = threading.Event()
    errors = []

    def slow_probe(command, **kwargs):
        started.set()
        assert release.wait(2)
        return subprocess.CompletedProcess(command, 0, b"metadata", b"")

    monkeypatch.setattr(subprocess, "run", slow_probe)

    def metadata():
        try:
            guard.run_probe(["ffprobe", str(target)], target, timeout=3)
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=metadata)
    worker.start()
    assert started.wait(2)
    # The metadata operation completes shortly after playback checks readability.
    timer = threading.Timer(0.1, release.set)
    timer.start()
    try:
        guard.probe_readable(target, timeout=1)
        assert not guard.check_blocked(target)
    finally:
        release.set()
        timer.join()
        worker.join(3)
    assert not errors


def test_run_probe_dedups_concurrent_probe_of_same_file(tmp_path: Path) -> None:
    guard = MediaStorageGuard(probe_timeout=10.0)
    target = tmp_path / "slow.mkv"
    target.write_bytes(b"x")
    started = threading.Event()

    def _slow_probe() -> None:
        started.set()
        with contextlib.suppress(BaseException):
            guard.run_probe(_sleep_cmd(1.5), target, timeout=10.0)

    thread = threading.Thread(target=_slow_probe, daemon=True)
    thread.start()
    assert started.wait(5.0)
    time.sleep(0.3)
    with pytest.raises(MediaStorageBusy):
        guard.run_probe([sys.executable, "-c", "print('ok')"], target, timeout=1.0)
    assert not guard.check_blocked(target)
    thread.join(10.0)
    # 在途探测结束后同文件可再次探测。
    guard.run_probe([sys.executable, "-c", "print('ok')"], target, timeout=5.0)


def test_module_singleton_exists() -> None:
    assert isinstance(MEDIA_STORAGE_GUARD, MediaStorageGuard)


def test_root_key_without_mount_table_groups_by_lexical_prefix(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(media_storage_roots, "_snapshot", lambda: ())
    deep = tmp_path / "library" / "show" / "ep.mkv"
    sibling = tmp_path / "library" / "other" / "ep.mkv"
    expected = str(Path(*deep.parts[:3]))
    assert MediaStorageGuard.root_key(deep) == expected
    assert MediaStorageGuard.root_key(deep) == MediaStorageGuard.root_key(sibling)
    assert MediaStorageGuard.root_key(Path("/mnt/nas-download/a/b.mkv")) == "/mnt/nas-download"


def test_root_key_uses_deepest_real_mount_and_whole_segments(monkeypatch) -> None:
    # Real deployments and isolated tests can put the entire temporary directory
    # on its own filesystem. A mount supersedes the lexical compatibility scope.
    table = (
        "10 1 0:1 / / rw - ext4 root rw\n"
        "11 1 0:2 / /scratch rw - tmpfs scratch rw\n"
        "12 11 0:3 / /scratch/library/nested\\040mount rw - cifs server rw\n"
    )
    monkeypatch.setattr(media_storage_roots, "_EXPIRES", 0)
    monkeypatch.setattr(media_storage_roots, "_MOUNTS", ())
    with patch.object(Path, "open", return_value=io.StringIO(table)) as snapshot:
        root = MediaStorageGuard.root_key
        assert root("/scratch/library/a/clip") == root("/scratch/other/b/clip") == "/scratch"
        nested = "/scratch/library/nested mount"
        assert root(nested + "/subdir/file") == root(nested) == nested
        assert root(nested + "s/clip") == "/scratch"
        assert root("/scratchpad/other/clip") == "/scratchpad/other"
        snapshot.assert_called_once()


def test_identical_concurrent_commands_share_one_process_result(tmp_path, monkeypatch) -> None:
    guard = MediaStorageGuard()
    entered, release = threading.Event(), threading.Event()
    calls, results, errors = [], [], []

    def run(command, **kwargs):
        calls.append(command)
        entered.set()
        assert release.wait(3)
        return subprocess.CompletedProcess(command, 0, b"video-result", b"")

    monkeypatch.setattr(subprocess, "run", run)
    def probe():
        try:
            results.append(guard.run_probe(["ffprobe", "video"], tmp_path / "media", timeout=2).stdout)
        except BaseException as error:
            errors.append(error)

    workers = [threading.Thread(target=probe) for _ in range(5)]
    for worker in workers:
        worker.start()
    assert entered.wait(1)
    # Hold the owner while all callers reach the guard.
    time.sleep(0.1)
    release.set()
    for worker in workers:
        worker.join(3)
    assert not errors
    assert results == [b"video-result"] * 5
    assert len(calls) == 1


def test_different_probe_commands_keep_their_own_results(tmp_path, monkeypatch) -> None:
    guard = MediaStorageGuard()
    entered, release = threading.Event(), threading.Event()
    calls, results = [], []
    def run(command, **kwargs):
        calls.append(command)
        if command == ["video"]:
            entered.set()
            assert release.wait(2)
        return subprocess.CompletedProcess(command, 0, command[0].encode(), b"")
    monkeypatch.setattr(subprocess, "run", run)
    worker = threading.Thread(target=lambda: results.append(guard.run_probe(["video"], tmp_path / "media", timeout=2).stdout))
    worker.start()
    assert entered.wait(1)
    timer = threading.Timer(0.1, release.set)
    timer.start()
    try:
        assert guard.run_probe(["subtitles"], tmp_path / "media", timeout=1).stdout == b"subtitles"
    finally:
        release.set()
        worker.join(3)
        timer.join()
    assert results == [b"video"]
    assert calls == [["video"], ["subtitles"]]


def test_waiter_timeout_does_not_open_circuit_or_spawn_duplicate(tmp_path, monkeypatch) -> None:
    guard = MediaStorageGuard(root_cooldown=0.05)
    entered, release = threading.Event(), threading.Event()
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        entered.set()
        assert release.wait(2)
        return subprocess.CompletedProcess(command, 0, b"ok", b"")
    monkeypatch.setattr(subprocess, "run", run)
    worker = threading.Thread(target=lambda: guard.run_probe(["video"], tmp_path / "media", timeout=1))
    worker.start()
    assert entered.wait(1)
    try:
        with pytest.raises(MediaStorageBusy):
            guard.run_probe(["other-heavy-command"], tmp_path / "media", timeout=0.02)
        assert not guard.check_blocked(tmp_path / "media")
        assert len(calls) == 1
    finally:
        release.set()
        worker.join(2)


def test_hung_operation_stays_deduplicated_after_cooldown_expires(tmp_path, monkeypatch) -> None:
    guard = MediaStorageGuard(root_cooldown=0.03)
    release = threading.Event()
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        assert release.wait(2)
        return subprocess.CompletedProcess(command, 0, b"ok", b"")
    monkeypatch.setattr(subprocess, "run", run)
    try:
        with pytest.raises(MediaStorageHang):
            guard.run_probe(["video"], tmp_path / "media", timeout=0.02)
        time.sleep(0.05)
        with pytest.raises(MediaStorageHang):
            guard.run_probe(["video"], tmp_path / "media", timeout=0.02)
        assert len(calls) == 1
    finally:
        release.set()
    # Completion clears the circuit and permits a genuinely new operation.
    for _ in range(100):
        if not guard.check_blocked(tmp_path / "media") and not guard._inflight:
            break
        time.sleep(0.01)
    assert guard.run_probe(["video"], tmp_path / "media", timeout=1).stdout == b"ok"


def test_guard_and_seeded_service_import_without_loading_legacy_core() -> None:
    code = """
import sys
from ab_monitor.media_storage import MediaStorageGuard
from ab_monitor.services.seeded_media import SeededMediaOptimizer
assert 'ab_bangumi_monitor' not in sys.modules
assert 'ab_monitor_legacy_core' not in sys.modules
"""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=10)


def test_successful_sibling_does_not_reopen_root_with_outstanding_hang(tmp_path, monkeypatch) -> None:
    guard = MediaStorageGuard(root_cooldown=60)
    healthy_entered, healthy_release, hung_release = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        if command == ["healthy"]:
            healthy_entered.set()
            assert healthy_release.wait(3)
        else:
            assert hung_release.wait(3)
        return subprocess.CompletedProcess(command, 0, b"ok", b"")
    monkeypatch.setattr(subprocess, "run", run)
    worker = threading.Thread(target=lambda: guard.run_probe(["healthy"], tmp_path / "healthy", timeout=2))
    worker.start()
    assert healthy_entered.wait(1)
    try:
        with pytest.raises(MediaStorageHang):
            guard.run_probe(["hung"], tmp_path / "hung", timeout=0.02)
        healthy_release.set()
        worker.join(2)
        assert guard.check_blocked(tmp_path / "third")
        with pytest.raises(MediaStorageHang):
            guard.run_probe(["third"], tmp_path / "third", timeout=0.02)
        assert calls == [["healthy"], ["hung"]]
    finally:
        healthy_release.set()
        hung_release.set()
        worker.join(2)


def test_serialized_call_preserves_total_wait_budget(tmp_path, monkeypatch) -> None:
    guard = MediaStorageGuard(root_cooldown=60)
    entered, release = threading.Event(), threading.Event()
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        if command == ["first"]:
            entered.set()
            assert release.wait(2)
        else:
            time.sleep(0.2)
        return subprocess.CompletedProcess(command, 0, b"ok", b"")
    monkeypatch.setattr(subprocess, "run", run)
    worker = threading.Thread(target=lambda: guard.run_probe(["first"], tmp_path / "media", timeout=2))
    worker.start()
    assert entered.wait(1)
    timer = threading.Timer(0.15, release.set)
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(MediaStorageBusy):
            guard.run_probe(["second"], tmp_path / "media", timeout=0.25)
        assert time.monotonic() - started < 0.32
        assert not guard.check_blocked(tmp_path / "media")
    finally:
        release.set()
        worker.join(2)
        timer.join()
        time.sleep(0.25)


def test_abandoned_queued_owner_still_opens_circuit_at_io_deadline(tmp_path, monkeypatch) -> None:
    guard = MediaStorageGuard(root_cooldown=60)
    entered, release, finish = threading.Event(), threading.Event(), threading.Event()
    def run(command, **kwargs):
        if command == ["first"]:
            entered.set()
            assert release.wait(3)
        else:
            assert finish.wait(3)
        return subprocess.CompletedProcess(command, 0, b"ok", b"")
    monkeypatch.setattr(subprocess, "run", run)
    worker = threading.Thread(target=lambda: guard.run_probe(["first"], tmp_path / "media", timeout=2))
    worker.start()
    assert entered.wait(1)
    timer = threading.Timer(0.15, release.set)
    timer.start()
    try:
        with pytest.raises(MediaStorageBusy):
            guard.run_probe(["hang"], tmp_path / "media", timeout=0.25)
        assert not guard.check_blocked(tmp_path / "sibling")
        # The second command's own deadline is later than the caller's budget.
        time.sleep(0.2)
        assert guard.check_blocked(tmp_path / "sibling")
        with pytest.raises(MediaStorageHang):
            guard.probe_readable(tmp_path / "sibling", timeout=0.01)
    finally:
        release.set()
        finish.set()
        worker.join(3)
        timer.join()


def test_failed_worker_launch_wakes_coalesced_waiter_without_blocking_root(tmp_path, monkeypatch) -> None:
    guard = MediaStorageGuard()
    launch_entered, release = threading.Event(), threading.Event()
    original_start = threading.Thread.start
    errors = []
    def start(thread):
        if thread.name == "media-storage-probe":
            launch_entered.set()
            assert release.wait(2)
            raise RuntimeError("cannot start worker")
        return original_start(thread)
    monkeypatch.setattr(threading.Thread, "start", start)
    def probe():
        try:
            guard.run_probe(["ffprobe"], tmp_path / "media", timeout=0.4)
        except BaseException as error:
            errors.append(error)
    owner = threading.Thread(target=probe)
    owner.start()
    assert launch_entered.wait(1)
    waiter = threading.Thread(target=probe)
    waiter.start()
    time.sleep(0.1)
    release.set()
    owner.join(2)
    waiter.join(2)
    assert len(errors) == 2
    assert all(type(error) is RuntimeError for error in errors)
    assert not guard.check_blocked(tmp_path / "media")


def test_cooling_root_can_recover_after_the_timed_out_owner_ends_with_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(MediaStorageGuard, 'RECOVERY_DELAY', 0, raising=False)
    guard = MediaStorageGuard(root_cooldown=300)
    path = tmp_path / 'abandoned-status.json'
    release = threading.Event()
    def abandoned():
        assert release.wait(2)
        raise ValueError('publication abandoned after an I/O deadline')
    try:
        with pytest.raises(MediaStorageHang):
            guard._run(path, ('transcode-status-write',), 0.02, abandoned)
        flight = guard._inflight[str(path)]
        assert guard.check_blocked(path)
        release.set()
        assert flight.done.wait(1)
        healthy = tmp_path / 'healthy.mkv'
        healthy.write_bytes(b'readable')
        guard.probe_readable(healthy, timeout=1)
        assert not guard.check_blocked(healthy)
    finally:
        release.set()


def test_probe_readable_matroska_check_covers_webm_and_rejects_truncated(tmp_path: Path) -> None:
    """webm/mka/mks 同为 Matroska 容器: 截断预拒不应只认 .mkv (审计 P3-9)。"""
    guard = MediaStorageGuard(probe_timeout=2.0)

    def vint(value: int) -> bytes:
        length = max(1, (value.bit_length() + 7) // 8)
        return ((1 << (7 * length)) | value).to_bytes(length, "big")

    ebml_body = bytes.fromhex("4282") + vint(8) + b"matroska"  # DocType=matroska
    header = bytes.fromhex("1a45dfa3") + vint(len(ebml_body)) + ebml_body
    segment = bytes.fromhex("18538067") + vint(835)  # Segment 声明 835 字节
    webm = tmp_path / "truncated.webm"
    webm.write_bytes(header + segment + b"\x00" * 32)
    with pytest.raises(ValueError, match="源文件不完整"):
        guard.probe_readable(webm, timeout=2.0, check_matroska=True)
    # 完整的 webm 照常通过
    full = tmp_path / "full.webm"
    full.write_bytes(header + segment + b"\x00" * 900)
    guard.probe_readable(full, timeout=2.0, check_matroska=True)
