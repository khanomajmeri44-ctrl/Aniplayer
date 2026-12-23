"""On-demand work is opt-in, file-version scoped, serialized, and runtime-owned."""
from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from ab_monitor.acoustic.store import file_fingerprint_key
from ab_monitor.api.acoustic import build_acoustic_router
from ab_monitor.runtime.factory import build_runtime
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from test_acoustic_ncm_recovery import _make_runtime, _make_video_stub
from test_runtime_factory_domain import _config


def _episode(key):
    return {
        "file_key": key, "bangumi_id": 4008, "episode": 1.0, "duration": 1500.0,
        "segments": [{"kind": "op", "source": "cross_episode", "start": 5, "end": 95}],
        "songs_recognized": False,
    }


@pytest.mark.parametrize("song", [{"title": "Instrumental"}, {"title": ""}, {"song_id": 1}])
def test_a_cache_hit_that_fails_vocal_validation_cannot_trigger_a_guest_lookup(tmp_path, monkeypatch, song):
    video = _make_video_stub(tmp_path)
    rt, svc = _make_runtime(tmp_path, video)
    rt.acoustic = svc
    key = file_fingerprint_key(video)
    svc.store.save_episode(key, _episode(key))
    svc.store.save_series_song(587109, "op", song, source_file_key="other")
    external = []
    monkeypatch.setattr("ab_monitor.acoustic.service.recognize_interval_song", lambda *a, **kw: external.append(True))
    app = FastAPI()
    viewer = {"role": "guest"}
    app.include_router(build_acoustic_router(lambda: rt, lambda: viewer, lambda: None))
    coordinates = {"bangumi_id": 4008, "episode": 1.0}
    try:
        with TestClient(app) as client:
            for role in ("guest", "admin"):
                viewer["role"] = role
                result = client.get("/api/v1/acoustic/episode", params=coordinates)
                assert result.is_success
                assert not external
                assert result.json()["state"] == "unrecognized"
                if role == "guest":
                    assert client.post("/api/v1/acoustic/recognize", json=coordinates).status_code == 403
            assert not external
            assert not svc.store.get_episode(key)["songs_recognized"]
            assert client.post("/api/v1/acoustic/recognize", json=coordinates).json()["state"] == "recognizing"
            _wait_until(lambda: not svc._on_demand.contains(key))
            assert external == [True]
    finally:
        svc.close()
        rt.repository.engine.dispose()


def _wait_until(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_valid_cached_song_is_immediate_without_calling_the_recognizer(tmp_path, monkeypatch):
    video = _make_video_stub(tmp_path)
    rt, svc = _make_runtime(tmp_path, video)
    key = file_fingerprint_key(video)
    svc.store.save_episode(key, _episode(key))
    svc.store.save_series_song(587109, "op", {"title": "Vocal", "song_id": 11}, source_file_key="other")
    monkeypatch.setattr(svc, "recognize_episode_songs", lambda **kw: pytest.fail("must be cache only"))
    try:
        for trigger in (False, True, False):
            reply = svc.episode_payload(4008, 1.0, trigger_if_needed=trigger)
            assert reply["state"] == "ready" and reply["segments"][0]["song"]["title"] == "Vocal"
        assert svc.store.get_episode(key)["songs_recognized"]
        assert not svc._on_demand.contains(key)
    finally:
        svc.close()
        rt.repository.engine.dispose()


def test_bounded_queue_merges_duplicates_across_callers_and_resumes_after_failure():
    from ab_monitor.acoustic.on_demand import OnDemandQueue

    queue = OnDemandQueue(capacity=3)
    entered, proceed, done = threading.Event(), threading.Event(), threading.Event()
    order = []

    def first(stop):
        order.append(1)
        entered.set()
        assert proceed.wait(4)
        raise ValueError("synthetic failure")

    try:
        with ThreadPoolExecutor(max_workers=10) as clients:
            admitted = list(clients.map(lambda _: queue.submit("one", first), range(20)))
        assert sum(admitted) == 1 and entered.wait(3)
        assert queue.submit("two", lambda _: order.append(2))
        assert queue.submit("three", lambda _: order.append(3))
        assert not queue.submit("two", lambda _: order.append(22))
        assert not queue.submit("four", lambda _: order.append(4))
        assert not queue.contains("four") and queue.contains("one") and order == [1]
        proceed.set()
        _wait_until(lambda: not queue.contains("three"))
        assert queue.submit("one", lambda _: done.set())
        assert done.wait(2)
    finally:
        proceed.set()
        queue.close()
    assert order == [1, 2, 3] and not queue.contains("one")
    assert not queue.submit("later", first)


def test_queue_start_failure_can_retry_without_ghost_tasks(monkeypatch):
    from ab_monitor.acoustic.on_demand import OnDemandQueue

    queue = OnDemandQueue()
    items = []
    try:
        def fail(*args):
            raise RuntimeError("cannot start")

        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", fail)
            assert not queue.submit("a", lambda _: items.append("stale"))
        assert not queue.contains("a")
        assert queue.submit("a", lambda _: items.append("now"))
        _wait_until(lambda: not queue.contains("a"))
        assert items == ["now"]
    finally:
        queue.close()


@pytest.mark.parametrize("mutation", ["disabled", "file", "changed", "unavailable", "canonical", "active"])
def test_queued_selection_is_rechecked_before_work(tmp_path, monkeypatch, mutation):
    video = _make_video_stub(tmp_path)
    rt, svc = _make_runtime(tmp_path, video)
    key = file_fingerprint_key(video)
    release, entered = threading.Event(), threading.Event()
    probed, selected = [], []
    current = {"path": str(video)}
    item = {"id": 4008, "bangumi_tv": {"subject": {"id": 9256}}}

    def select(bid, ep, index, kind):
        selected.append((bid, ep, index, kind))
        return {"item": item, "file": current}

    monkeypatch.setattr(rt.playback_sources, "video_payload", select)
    monkeypatch.setattr(svc, "recognize_episode_songs", lambda **kw: probed.append(kw))
    try:
        def block(stop):
            entered.set()
            release.wait(5)

        assert svc._on_demand.submit("waiting", block)
        assert entered.wait(3)
        for _ in range(2):
            reply = svc.episode_payload(4008, 2, 3, "sp", trigger_if_needed=True)
            assert reply["state"] == "recognizing"
        assert not probed
        if mutation == "disabled":
            svc.store.update_settings(song_recognize_enabled=False)
        if mutation == "file":
            current["path"] = str(_make_video_stub(tmp_path, "next.mp4"))
        if mutation == "canonical":
            item["bangumi_tv"] = {"subject": {"id": 72819}}
        if mutation == "unavailable":
            current["is_cloud"] = True
        if mutation == "changed":
            stamp = video.stat().st_mtime_ns
            video.replace(tmp_path / "old.mp4")
            _make_video_stub(tmp_path)
            os.utime(video, ns=(stamp, stamp))
        release.set()
        _wait_until(lambda: not svc._on_demand.contains(key))
        assert len(probed) == (1 if mutation == "active" else 0)
        if mutation == "active":
            assert len(selected) >= 3 and all(row == (4008, 2, 3, "sp") for row in selected)
            assert probed[0]["path"] == video and probed[0]["stop_event"] is not None
    finally:
        release.set()
        svc.close()
        rt.repository.engine.dispose()


def test_busy_or_closed_queue_does_not_claim_a_nonexistent_recognition(tmp_path):
    from ab_monitor.acoustic.on_demand import OnDemandQueue

    video = _make_video_stub(tmp_path)
    rt, svc = _make_runtime(tmp_path, video)
    svc._on_demand = OnDemandQueue(capacity=1)
    try:
        assert svc._on_demand.submit("other", lambda stop: stop.wait(4))
        assert svc.episode_payload(4008, 1.0, trigger_if_needed=True)["state"] == "pending"
        key = file_fingerprint_key(video)
        svc.store.save_episode(key, _episode(key))
        assert svc.episode_payload(4008, 1.0, trigger_if_needed=True)["state"] == "unrecognized"
        record = _episode(key)
        record.update(songs_recognized=True, recognized_at=1)
        svc.store.save_episode(key, record)
        assert svc.episode_payload(4008, 1.0, trigger_if_needed=True)["state"] == "ready"
        svc.close()
        assert svc.episode_payload(4008, 1.0, trigger_if_needed=True)["state"] == "ready"
    finally:
        svc.close()
        rt.repository.engine.dispose()


def test_runtime_cancels_active_analysis_and_discards_pending_before_database_close(tmp_path):
    rt = build_runtime(_config(tmp_path), compatibility=False)
    svc = rt.acoustic
    entered = threading.Event()
    events = []
    event.listen(rt.repository.engine, "engine_disposed", lambda _: events.append("dispose"))

    def work(stop):
        entered.set()
        if stop.wait(4):
            events.append("stopped")

    try:
        assert svc._on_demand.submit("active", work)
        assert entered.wait(3)
        assert svc._on_demand.submit("pending", lambda _: events.append("unexpected"))
    finally:
        rt.close()
    rt.close()
    assert events == ["stopped", "dispose"]
    assert not svc._on_demand.contains("active") and not svc._on_demand.contains("pending")


def test_existing_legacy_song_enrichment_and_recognition_share_one_file_slot(tmp_path, monkeypatch):
    video = _make_video_stub(tmp_path)
    rt, svc = _make_runtime(tmp_path, video)
    key = file_fingerprint_key(video)
    record = _episode(key)
    record.update(analyzer_version=5, songs_recognized=True)
    record["segments"][0].update(song_source="ncm_afp", song={"title": "Vocal", "song_id": 121})
    svc.store.save_episode(key, record)
    entered, proceed = threading.Event(), threading.Event()
    calls = []

    def enrich(path, *, stop_event, expected_key):
        calls.append((path, expected_key))
        entered.set()
        proceed.wait(3)

    monkeypatch.setattr(svc, "enrich_episode_song_details", enrich)
    try:
        assert svc.episode_payload(4008, 1.0)["state"] == "ready"
        assert not calls
        assert svc.episode_payload(4008, 1.0, trigger_if_needed=True)["state"] == "recognizing"
        assert entered.wait(3)
        assert not svc._spawn_on_demand_recognize(
            bangumi_id=4008, episode=1, path=video, file_key=key, selection_current=lambda: True,
        )
        assert svc.episode_payload(4008, 1.0, trigger_if_needed=True)["state"] == "recognizing"
        proceed.set()
        _wait_until(lambda: not svc._on_demand.contains(key))
        assert calls == [(video, key)]
    finally:
        proceed.set()
        svc.close()
        rt.repository.engine.dispose()


def test_canceled_scan_does_not_commit_fingerprints_or_segments(tmp_path, monkeypatch):
    from ab_monitor.acoustic.analyzer import AcousticAnalysisResult

    video = _make_video_stub(tmp_path)
    rt, svc = _make_runtime(tmp_path, video)
    key = file_fingerprint_key(video)
    stop = threading.Event()

    def interrupted(*args, **kwargs):
        assert kwargs["stop_event"] is stop and kwargs["low_priority"]
        stop.set()
        return AcousticAnalysisResult(duration=123, fingerprint_b64="fake", fingerprint_steps=10, segments=[])

    monkeypatch.setattr("ab_monitor.acoustic.service.analyze_episode_audio", interrupted)
    monkeypatch.setattr(svc.store, "save_fingerprint", lambda *a, **kw: pytest.fail("cancelled result"))
    try:
        with pytest.raises(InterruptedError):
            svc.recognize_episode_songs(bangumi_id=4008, episode=1, path=video, stop_event=stop)
        assert not svc.store.get_episode(key)
    finally:
        svc.close()
        rt.repository.engine.dispose()
