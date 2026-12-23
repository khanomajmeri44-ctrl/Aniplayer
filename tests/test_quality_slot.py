"""Cross-process analysis capacity follows real inherited native ownership."""
import os
import subprocess
import sys
import time

import pytest
from ab_monitor.playback.quality_slot import analysis_slot


def test_shared_slot_is_exclusive_between_distinct_open_descriptions(tmp_path):
    path = tmp_path / "analysis.lock"
    with analysis_slot(path), pytest.raises(BlockingIOError), analysis_slot(path):
        pytest.fail("second analysis entered")
    with analysis_slot(path):
        pass


def test_slot_does_not_follow_symlink_or_remove_existing_files(tmp_path):
    protected = tmp_path / "protected"
    protected.write_bytes(b"keep")
    slot = tmp_path / "analysis.lock"
    slot.symlink_to(protected)
    with pytest.raises(OSError), analysis_slot(slot):
        pytest.fail("symlink accepted")
    assert protected.read_bytes() == b"keep"


def test_worker_death_does_not_free_slot_while_actual_analysis_child_is_alive(tmp_path):
    slot = tmp_path / "analysis.lock"
    marker = tmp_path / "child.pid"
    parent_code = '''
import sys
from pathlib import Path
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.playback.quality_process import QualityProcessRunner
from ab_monitor.playback.quality_slot import analysis_slot
slot, marker = map(Path, sys.argv[1:])
code = 'import os,time;from pathlib import Path;Path('+repr(str(marker))+').write_text(str(os.getpid()));time.sleep(2)'
with analysis_slot(slot):
    QualityProcessRunner().run([sys.executable, '-c', code], cwd=slot.parent,
                               execution=ContextExternalExecution(), timeout=10)
'''
    parent = subprocess.Popen([sys.executable, "-c", parent_code, str(slot), str(marker)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists(), "native child did not start"
        child = int(marker.read_text())
        os.kill(child, 0)
        parent.kill()
        parent.wait(timeout=2)
        with pytest.raises(BlockingIOError), analysis_slot(slot):
            pytest.fail("orphan native child lost its slot")
        deadline = time.monotonic() + 4
        while True:
            try:
                with analysis_slot(slot):
                    break
            except BlockingIOError:
                assert time.monotonic() < deadline
                time.sleep(0.02)
    finally:
        if parent.poll() is None:
            parent.kill()
        parent.communicate(timeout=5)


def test_importing_runtime_does_not_require_posix_lock_module():
    code = '''
import builtins
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'fcntl':
        raise ImportError('controlled unavailable POSIX module')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
import ab_monitor.runtime.factory
'''
    value = subprocess.run([sys.executable, '-c', code], capture_output=True, timeout=15)
    assert value.returncode == 0, value.stderr.decode()


def test_actual_ffmpeg_keeps_slot_after_its_worker_dies(tmp_path):
    import shutil

    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('actual FFmpeg unavailable; require isolated Linux gate')
    slot, marker = tmp_path / 'analysis.lock', tmp_path / 'encoding.progress'
    code = '''
import sys
from pathlib import Path
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.playback.quality_process import QualityProcessRunner
from ab_monitor.playback.quality_slot import analysis_slot
slot, marker = map(Path, sys.argv[1:3])
with analysis_slot(slot):
    QualityProcessRunner().run([sys.argv[3], '-nostdin', '-v', 'error', '-re', '-f', 'lavfi', '-i',
        'testsrc2=size=64x64:rate=5', '-t', '2', '-c:v', 'libx264', '-threads', '1',
        '-progress', str(marker), '-nostats', '-f', 'null', '-'], cwd=slot.parent,
        execution=ContextExternalExecution(), timeout=10)
'''
    parent = subprocess.Popen([sys.executable, '-c', code, str(slot), str(marker), ffmpeg],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if marker.exists() and 'frame=' in marker.read_text():
                break
            time.sleep(0.01)
        else:
            pytest.fail('actual encoder never reached progress output')
        parent.kill()
        parent.wait(timeout=2)
        with pytest.raises(BlockingIOError), analysis_slot(slot):
            pytest.fail('native encoder dropped its inherited slot')
        deadline = time.monotonic() + 4
        while True:
            try:
                with analysis_slot(slot):
                    break
            except BlockingIOError:
                assert time.monotonic() < deadline
                time.sleep(0.02)
    finally:
        if parent.poll() is None:
            parent.kill()
        parent.communicate(timeout=5)
