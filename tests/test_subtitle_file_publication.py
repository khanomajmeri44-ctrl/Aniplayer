import importlib

import pytest
from ab_monitor.persistence import exclusive


def test_actual_exclusive_publish_never_replaces_existing_target(tmp_path):
    files = importlib.import_module('ab_monitor.playback.subtitle_mutations')
    source, target = tmp_path / 'source.tmp', tmp_path / 'existing.srt'
    source.write_bytes(b'new-owned-stage')
    target.write_bytes(b'preserve-existing-subtitle')
    with pytest.raises(FileExistsError):
        files.publish_exclusive(source, target)
    assert target.read_bytes() == b'preserve-existing-subtitle' and source.read_bytes() == b'new-owned-stage'


def test_actual_exclusive_publish_moves_only_owned_stage(tmp_path):
    files = importlib.import_module('ab_monitor.playback.subtitle_mutations')
    source, target = tmp_path / 'source.tmp', tmp_path / 'new.srt'
    source.write_bytes(b'owned-stage')
    files.publish_exclusive(source, target)
    assert target.read_bytes() == b'owned-stage' and not source.exists()


def test_hardlink_publication_remains_success_when_stage_cleanup_fails(tmp_path, monkeypatch):
    files = importlib.import_module('ab_monitor.playback.subtitle_mutations')
    source, target = tmp_path / 'source.tmp', tmp_path / 'new.srt'
    source.write_bytes(b'owned-stage')
    monkeypatch.setattr(exclusive.sys, 'platform', 'controlled-fallback')
    original = type(source).unlink
    def unlink(path, *args, **kwargs):
        if path == source:
            raise PermissionError('controlled stage cleanup failure')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(type(source), 'unlink', unlink)
    files.publish_exclusive(source, target)
    assert target.read_bytes() == b'owned-stage' and source.read_bytes() == b'owned-stage'
    assert source.stat().st_ino == target.stat().st_ino


def test_hardlink_fallback_also_refuses_existing_target(tmp_path, monkeypatch):
    files = importlib.import_module('ab_monitor.playback.subtitle_mutations')
    source, target = tmp_path / 'source.tmp', tmp_path / 'existing.srt'
    source.write_bytes(b'owned')
    target.write_bytes(b'preserve')
    monkeypatch.setattr(exclusive.sys, 'platform', 'controlled-fallback')
    with pytest.raises(FileExistsError):
        files.publish_exclusive(source, target)
    assert target.read_bytes() == b'preserve' and source.read_bytes() == b'owned'


def test_unsupported_exclusive_publication_never_falls_back_to_replace(tmp_path, monkeypatch):
    import errno
    files = importlib.import_module('ab_monitor.playback.subtitle_mutations')
    source, target = tmp_path / 'source.tmp', tmp_path / 'new.srt'
    source.write_bytes(b'owned')
    monkeypatch.setattr(exclusive.sys, 'platform', 'controlled-fallback')
    def fail(*args, **kwargs):
        raise OSError(errno.ENOTSUP, 'controlled unsupported filesystem')
    monkeypatch.setattr(exclusive.os, 'link', fail)
    with pytest.raises(OSError):
        files.publish_exclusive(source, target)
    assert not target.exists() and source.read_bytes() == b'owned'


def test_actual_native_publication_uses_exclusive_rename_without_link_fallback(tmp_path, monkeypatch):
    import os
    import sys
    if os.name != 'nt' and sys.platform != 'darwin' and not sys.platform.startswith('linux'):
        pytest.skip('native exclusive rename only checked on Windows/Darwin/Linux')
    files = importlib.import_module('ab_monitor.playback.subtitle_mutations')
    if os.name != 'nt':
        assert getattr(exclusive.ctypes.CDLL(None), 'renamex_np' if sys.platform == 'darwin' else 'renameat2', None)
    def forbidden(*args, **kwargs):
        raise AssertionError('native temporary filesystem unexpectedly fell back to hardlink')
    monkeypatch.setattr(exclusive.os, 'link', forbidden)
    source, target = tmp_path / 'source.tmp', tmp_path / 'new.srt'
    source.write_bytes(b'owned-stage')
    files.publish_exclusive(source, target)
    assert target.read_bytes() == b'owned-stage' and not source.exists()
