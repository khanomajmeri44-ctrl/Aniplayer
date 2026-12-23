"""A bounded shared signal, independent of container PID namespaces."""
from ab_monitor.playback.quality_activity import ForegroundPlaybackActivity


def test_long_direct_stream_keeps_foreground_busy_after_timestamp_expires(tmp_path):
    import os

    now = [100.0]
    path = tmp_path / 'foreground.activity'
    writer = ForegroundPlaybackActivity(path, monotonic=lambda: now[0])
    reader = ForegroundPlaybackActivity(path, monotonic=lambda: now[0])
    with writer.streaming():
        os.utime(path, (1, 1))
        now[0] += 31
        assert reader.active(), 'live Range transfer must keep background analysis out'
    os.utime(path, (1, 1))
    now[0] += 31
    assert not reader.active(), 'finished stream must release resources for later analysis'


def test_overlapping_streams_and_broken_connection_release_only_their_own_lease(tmp_path):
    import os

    import pytest

    now = [100.0]
    path = tmp_path / 'foreground.activity'
    one = ForegroundPlaybackActivity(path, monotonic=lambda: now[0])
    two = ForegroundPlaybackActivity(path, monotonic=lambda: now[0])
    reader = ForegroundPlaybackActivity(path, monotonic=lambda: now[0])
    with one.streaming():
        with pytest.raises(BrokenPipeError), two.streaming():
            raise BrokenPipeError('browser disconnected')
        os.utime(path, (1, 1))
        now[0] += 31
        assert reader.active(), 'other stream remains live after this browser disconnects'
    os.utime(path, (1, 1))
    now[0] += 31
    assert not reader.active()


def test_independent_reader_observes_foreground_touch_without_pid_guessing(tmp_path):
    now = [100.0]
    path = tmp_path / "foreground.activity"
    writer = ForegroundPlaybackActivity(path, monotonic=lambda: now[0])
    reader = ForegroundPlaybackActivity(path, monotonic=lambda: now[0])
    assert not reader.active()
    writer.touch()
    now[0] += 0.3
    assert reader.active()
    stamp = path.stat().st_mtime_ns
    writer.touch()
    assert path.stat().st_mtime_ns == stamp


def test_stale_signal_is_idle_and_failed_inspection_is_conservatively_busy(tmp_path, monkeypatch):
    import os

    path = tmp_path / "foreground.activity"
    activity = ForegroundPlaybackActivity(path)
    activity.touch()
    os.utime(path, (1, 1))
    assert not activity.active()
    monkeypatch.setattr(activity.files, "stat", lambda path: (_ for _ in ()).throw(PermissionError()))
    activity = ForegroundPlaybackActivity(path, files=activity.files)
    assert activity.active()


def test_activity_touch_preserves_other_files_and_rejects_symlink(tmp_path):
    protected = tmp_path / "protected"
    protected.write_bytes(b"keep")
    path = tmp_path / "foreground.activity"
    path.symlink_to(protected)
    activity = ForegroundPlaybackActivity(path)
    activity.touch()
    assert protected.read_bytes() == b"keep"


def test_storage_guard_cooldown_is_busy_instead_of_permission_to_encode(tmp_path, monkeypatch):
    from ab_monitor.media_storage import MediaStorageHang

    activity = ForegroundPlaybackActivity(tmp_path / "foreground.activity")
    def hung(path):
        raise MediaStorageHang("storage cooldown")
    monkeypatch.setattr(activity.files, "stat", hung)
    assert activity.active()


def test_unsupported_native_platform_does_not_break_foreground_playback(tmp_path, monkeypatch):
    import os

    activity = ForegroundPlaybackActivity(tmp_path / 'foreground.activity')
    with monkeypatch.context() as patch:
        patch.setattr(os, 'name', 'nt')
        activity.touch()
        busy = activity.active()
    assert busy and not activity.path.exists()
