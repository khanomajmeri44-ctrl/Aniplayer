"""Image cache fault injection: bytes/type must form one committed generation."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from test_images_domain import FEATURE_URL, ROOT, ServiceKit


def seed(kit: ServiceKit) -> tuple[Path, Path]:
    data, kind = kit.service.feature_cache_paths('mikan', FEATURE_URL)
    data.parent.mkdir(parents=True, exist_ok=True)
    data.write_bytes(b'old-png')
    kind.write_text('image/png', encoding='ascii')
    return data, kind


def test_failed_second_replace_preserves_previous_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kit = ServiceKit(tmp_path)
    data, kind = seed(kit)
    original = Path.replace
    def replace(path: Path, target: Path) -> Path:
        if target == data and path.read_bytes() == b'new-gif':
            raise OSError('injected data replacement failure')
        return original(path, target)
    monkeypatch.setattr(Path, 'replace', replace)
    kit.service._store_feature(b'new-gif', 'image/gif', data, kind)
    cached = kit.service.feature_image(FEATURE_URL, 'mikan')
    assert (cached.content, cached.content_type) == (b'old-png', 'image/png')
    assert not any(p.name.startswith('.') for p in data.parent.iterdir())


def test_reader_cannot_observe_half_committed_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kit = ServiceKit(tmp_path)
    data, kind = seed(kit)
    midway = threading.Event()
    release = threading.Event()
    observed = []
    original = Path.replace
    def replace(path: Path, target: Path) -> Path:
        value = original(path, target)
        if target == kind and path.name.startswith('.'):
            midway.set()
            assert release.wait(5)
        return value
    monkeypatch.setattr(Path, 'replace', replace)
    writer = threading.Thread(target=kit.service._store_feature, args=(b'new-gif', 'image/gif', data, kind))
    writer.start()
    assert midway.wait(5)
    reader = threading.Thread(target=lambda: observed.append(kit.service.feature_image(FEATURE_URL, 'mikan')))
    reader.start()
    reader.join(.1)
    release.set()
    writer.join(5)
    reader.join(5)
    assert not reader.is_alive() and not writer.is_alive()
    assert [(r.content, r.content_type) for r in observed] == [(b'new-gif', 'image/gif')]


def test_process_death_between_replacements_recovers_old_pair(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    data, _kind = seed(kit)
    script = '''
import os, sys
from pathlib import Path
from test_images_domain import ServiceKit
kit=ServiceKit(Path(sys.argv[1]))
data,kind=kit.service.feature_cache_paths('mikan',sys.argv[2])
original=Path.replace
def replace(path,target):
    result=original(path,target)
    if target==kind and path.name.startswith('.'):
        os._exit(73)
    return result
Path.replace=replace
kit.service._store_feature(b'new-gif','image/gif',data,kind)
'''
    process = subprocess.run([sys.executable, '-c', script, str(tmp_path), FEATURE_URL],
        env={**os.environ, 'PYTHONPATH': os.pathsep.join([str(ROOT/'backend'),str(ROOT/'tests')])},
        timeout=20, check=False)
    assert process.returncode == 73
    cached = kit.service.feature_image(FEATURE_URL, 'mikan')
    assert (cached.content, cached.content_type) == (b'old-png','image/png')
    assert not any(p.name.startswith('.') for p in data.parent.iterdir())


def test_cancellation_after_staging_preserves_existing_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_images_domain import _CHECK, _cancel_check
    kit = ServiceKit(tmp_path)
    data, kind = seed(kit)
    original = Path.write_bytes
    binding = _CHECK.set(None)
    def write(path: Path, value: bytes) -> int:
        count = original(path, value)
        if value == b'new-gif':
            _CHECK.set(_cancel_check)
        return count
    monkeypatch.setattr(Path, 'write_bytes', write)
    try:
        with pytest.raises(InterruptedError):
            kit.service._store_feature(b'new-gif', 'image/gif', data, kind)
    finally:
        _CHECK.reset(binding)
    cached = kit.service.feature_image(FEATURE_URL, 'mikan')
    assert (cached.content, cached.content_type) == (b'old-png', 'image/png')
    assert not any(p.name.startswith('.') for p in data.parent.iterdir())


def test_distinct_type_writers_and_reader_across_processes(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    data, _kind = seed(kit)
    script = '''
import sys
from pathlib import Path
from test_images_domain import FEATURE_URL, ServiceKit
kit=ServiceKit(Path(sys.argv[1]))
data,kind=kit.service.feature_cache_paths('mikan',FEATURE_URL)
letter=sys.argv[2]
if letter=='read':
    for _ in range(50):
        image=kit.service.feature_image(FEATURE_URL,'mikan')
        assert (image.content,image.content_type) in [(b'old-png','image/png'),(b'new-png','image/png'),(b'new-gif','image/gif')]
else:
    for _ in range(20):
        kit.service._store_feature(('new-'+letter).encode(),'image/'+letter,data,kind)
'''
    processes = [subprocess.Popen([sys.executable,'-c',script,str(tmp_path),kind],
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
        env={**os.environ,'PYTHONPATH':os.pathsep.join([str(ROOT/'backend'),str(ROOT/'tests')])})
        for kind in ('png','gif','read')]
    for process in processes:
        out, err = process.communicate(timeout=30)
        assert process.returncode == 0, out + err
    assert not any(p.name.startswith('.') for p in data.parent.iterdir())


def test_cancellation_between_pair_replacements_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_images_domain import _CHECK, _cancel_check
    kit = ServiceKit(tmp_path)
    data, kind = seed(kit)
    original = Path.replace
    binding = _CHECK.set(None)
    def replace(path: Path, target: Path) -> Path:
        result = original(path, target)
        if target == kind and target.read_text() == 'image/gif':
            _CHECK.set(_cancel_check)
        return result
    monkeypatch.setattr(Path, 'replace', replace)
    try:
        with pytest.raises(InterruptedError):
            kit.service._store_feature(b'new-gif','image/gif',data,kind)
    finally:
        _CHECK.reset(binding)
    cached = kit.service.feature_image(FEATURE_URL,'mikan')
    assert (cached.content,cached.content_type) == (b'old-png','image/png')
    assert not any(p.name.startswith('.') for p in data.parent.iterdir())
