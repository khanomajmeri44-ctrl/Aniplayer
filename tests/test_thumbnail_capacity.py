"""A short episode-grid burst should queue, without starting unbounded FFmpeg processes."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.playback.rules import media_cache_key
from ab_monitor.playback.thumbnails import ThumbnailUnavailable
from test_playback_thumbnails_domain import new_owner


@pytest.mark.parametrize("scale", [False, True])
def test_grid_burst_produces_all_covers_and_caps_decoders(tmp_path, scale):
    running = peak = 0
    lock = threading.Lock()

    def command(argv, source, *, temporary, timeout):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        try:
            time.sleep(0.07)
            temporary.write_bytes(source.read_bytes())
            return subprocess.CompletedProcess(argv, 0)
        finally:
            with lock:
                running -= 1

    owner, _ = new_owner(tmp_path, render=command)
    cache = tmp_path / "cache"
    cache.mkdir()
    paths = []
    for index in range(10):
        path = tmp_path / f"source-{index}.mkv"
        path.write_bytes(bytes([index]))
        paths.append(path)
        if scale:
            digest = media_cache_key(path, path.stat())[:32]
            (cache / f"{digest}.jpg").write_bytes(bytes([index]))
    owner.video = lambda item, *args: {"file": {"path": paths[item]}}
    with ThreadPoolExecutor(max_workers=10) as threads:
        results = [threads.submit(owner.render, i, 2, width=288) for i in range(10)]
        assert [f.result().read_bytes() for f in results] == [bytes([i]) for i in range(10)]
    assert peak == 2
    assert not list(cache.glob(".*.tmp.jpg"))


def test_concurrent_clients_share_the_same_complete_result(tmp_path):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def render(command, _source, *, temporary, timeout):
        calls.append(command)
        entered.set()
        assert release.wait(3)
        temporary.write_bytes(b"complete")
        return subprocess.CompletedProcess(command, 0)

    owner, _ = new_owner(tmp_path, render=render)
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = [pool.submit(owner.render, 3, 2, width=480) for _ in range(8)]
        assert entered.wait(2)
        release.set()
        targets = [result.result() for result in pending]
    assert len(set(targets)) == 1 and targets[0].read_bytes() == b"complete"
    assert len(calls) == 1


def test_source_replacement_while_decoding_does_not_publish_a_stale_cover(tmp_path):
    def replace(command, source, *, temporary, timeout):
        temporary.write_bytes(b"first")
        stamp = source.stat().st_mtime_ns
        next_media = tmp_path / "new"
        next_media.write_bytes(b"x" * source.stat().st_size)
        os.utime(next_media, ns=(stamp, stamp))
        next_media.replace(source)
        return subprocess.CompletedProcess(command, 0)

    owner, _ = new_owner(tmp_path, render=replace)
    with pytest.raises(ThumbnailUnavailable):
        owner.render(2, 1)
    assert not list((tmp_path / "cache").iterdir())
    assert owner.permits.acquire(blocking=False)
    assert owner.permits.acquire(blocking=False)


def test_queue_full_times_out_and_cached_hits_still_bypass_admission(tmp_path):
    permit = threading.BoundedSemaphore(1)
    owner, media = new_owner(tmp_path, permits=permit)
    cached = owner.render(1, 2)
    assert permit.acquire(blocking=False)
    owner.wait_timeout = 0.2
    start = time.monotonic()
    try:
        with pytest.raises(ThumbnailUnavailable, match="排队"):
            owner.render(1, 2, width=160)
        assert 0.1 <= time.monotonic() - start < 1
        assert owner.render(1, 2) == cached
    finally:
        permit.release()
    assert owner.render(1, 2, width=160).read_bytes() == b"jpeg"
    assert media.read_bytes() == b"controlled-media"


def test_waiting_client_can_cancel_without_stealing_a_permit(tmp_path):
    owner, _ = new_owner(tmp_path)
    for _ in range(2):
        assert owner.permits.acquire(blocking=False)
    started = threading.Event()
    stopped = threading.Event()

    def fetch():
        def check():
            if stopped.is_set():
                raise InterruptedError("client gone")
            started.set()

        with external_execution(check):
            owner.render(1, 1)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(fetch)
            assert started.wait(1)
            stopped.set()
            with pytest.raises(InterruptedError):
                work.result(timeout=1)
        assert not owner.permits.acquire(blocking=False)
    finally:
        owner.permits.release()
        owner.permits.release()
    assert owner.render(1, 1).read_bytes() == b"jpeg"


def test_waiting_room_full_does_not_block_warm_covers_or_spawn_decoders(tmp_path):
    owner, _ = new_owner(tmp_path)
    warm = owner.render(1, 2)
    slots = 0
    while owner._admission.acquire(blocking=False):
        slots += 1
    try:
        assert slots == 12
        assert owner.render(1, 2) == warm
        with pytest.raises(ThumbnailUnavailable, match="排队"):
            owner.render(1, 2, width=288)
        assert not list((tmp_path / "cache").glob(".*.tmp.jpg"))
    finally:
        for _ in range(slots):
            owner._admission.release()
    assert owner.render(1, 2, width=288).read_bytes() == b"jpeg"
