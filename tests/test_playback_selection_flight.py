"""Concurrent source reads share only active foreground inspection, never history."""
from __future__ import annotations

import copy
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution, external_execution
from ab_monitor.playback.files import GuardedMediaFiles
from ab_monitor.playback.sources import PlaybackSourcesService


class ObservedExecution(ContextExternalExecution):
    def __init__(self):
        self.joined = threading.Event()
        self.local = threading.local()

    def checkpoint(self):
        super().checkpoint()
        self.local.count = getattr(self.local, "count", 0) + 1
        if threading.current_thread().name.startswith("follower") and self.local.count == 4:
            self.joined.set()


def fixture_source(tmp_path, *, status=None, execution=None, files=None, share_selection=True):
    for name, size in [("one.mp4", 11), ("fractional.mp4", 15)]:
        (tmp_path / name).write_bytes(b"x" * size)
    item = {"id": 7, "title": "Controlled Show", "local": {
        "paths": [str(tmp_path)], "files": [
            {"kind": "video", "completed": True, "episode": ep, "relative": name}
            for ep, name in [(1, "one.mp4"), (1.5, "fractional.mp4")]]},
        "episode_statuses": [{"episode": 1, "status": "complete"}, {"episode": 1.5, "status": "complete"}]}
    options = {} if share_selection is None else {"share_selection": share_selection}
    service = PlaybackSourcesService(configuration=lambda: SimpleNamespace(downloads_host=tmp_path, path_aliases={}),
        status=status or (lambda _: copy.deepcopy(item)), refresh=lambda **_: None,
        validator=lambda _: False, execution=execution, files=files, selection_revision=lambda: 1, **options)
    return service, item


def test_overlapping_foreground_reads_select_once_and_return_independent_results(tmp_path):
    entered, release = threading.Event(), threading.Event()
    execution, reads = ObservedExecution(), []
    source, item = fixture_source(tmp_path, execution=execution)

    def status(identifier):
        reads.append(identifier)
        if len(reads) == 1:
            entered.set()
            assert release.wait(3)
        return copy.deepcopy(item)

    source._status = status
    with ThreadPoolExecutor(1, thread_name_prefix="leader") as leader, ThreadPoolExecutor(1, thread_name_prefix="follower") as follower:
        first = leader.submit(source.video_payload, 7, 1, 0)
        assert entered.wait(3)
        second = follower.submit(source.video_payload, 7, 1.0, 0)
        try:
            assert execution.joined.wait(3)
        finally:
            release.set()
        left, right = first.result(3), second.result(3)
    assert reads == [7], "same startup requests repeated source/path inspection"
    assert left["file"]["path"] == right["file"]["path"] == tmp_path / "one.mp4"
    left["item"]["title"] = "mutated"
    left["files"][0]["name"] = "mutated"
    assert right["item"]["title"] == "Controlled Show" and right["files"][0]["name"] == "one.mp4"
    source.video_payload(7, 1, 0)
    assert reads == [7, 7], "completed selection was reused as a stale cache"


def test_candidate_uses_one_following_stat_after_path_checks(tmp_path):
    class CountedFiles(GuardedMediaFiles):
        def __init__(self):
            super().__init__()
            self.calls = []
        def stat(self, path):
            self.calls.append(path)
            return super().stat(path)

    files = CountedFiles()
    source, item = fixture_source(tmp_path, files=files)
    selected = source.video_candidates_for_item(item, 1)
    assert selected[0]["size"] == 11
    # One stat in primary-root exists(), one final regular-file + size read.
    assert files.calls.count(tmp_path / "one.mp4") == 2


def test_next_selection_observes_replaced_file_and_invalid_index(tmp_path):
    source, _ = fixture_source(tmp_path)
    assert source.video_payload(7, 1)["file"]["size"] == 11
    (tmp_path / "one.mp4").write_bytes(b"new bytes")
    assert source.video_payload(7, 1)["file"]["size"] == 9
    with pytest.raises(ValueError, match="序号"):
        source.video_payload(7, 1, 1)
    assert source.video_payload(7, 1.5)["file"]["name"] == "fractional.mp4"


def test_job_scopes_keep_cancelled_and_healthy_selection_authority_separate(tmp_path):
    barrier = threading.Barrier(2)
    cancelled = threading.Event()
    results, errors = {}, {}
    source, item = fixture_source(tmp_path)

    def status(_):
        barrier.wait(3)
        if threading.current_thread().name == "cancelled-job":
            cancelled.set()
        return copy.deepcopy(item)

    source._status = status
    def run(name):
        def check():
            if name == "cancelled-job" and cancelled.is_set():
                raise InterruptedError("only this job cancelled")
        try:
            with external_execution(check):
                results[name] = source.video_payload(7, 1)
        except Exception as exc:
            errors[name] = exc

    threads = [threading.Thread(target=run, args=(name,), name=name) for name in ["cancelled-job", "healthy-job"]]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(4)
        assert not thread.is_alive()
    assert isinstance(errors.get("cancelled-job"), InterruptedError)
    assert set(results) == {"healthy-job"} and results["healthy-job"]["file"]["size"] == 11


def test_candidate_stat_never_swallows_revoked_execution(tmp_path):
    cancelled = False

    class Files(GuardedMediaFiles):
        def stat(self, path):
            nonlocal cancelled
            # Path authorization is complete before the final file stat.
            if getattr(self, "calls", 0) == 1:
                cancelled = True
            self.calls = getattr(self, "calls", 0) + 1
            return super().stat(path)

    source, item = fixture_source(tmp_path, files=Files())
    def check():
        if cancelled:
            raise InterruptedError("source read revoked")
    with external_execution(check):
        try:
            with pytest.raises(InterruptedError, match="revoked"):
                source.video_candidates_for_item(item, 1)
        finally:
            cancelled = False


@pytest.mark.parametrize("failure", [FileNotFoundError, PermissionError])
def test_disappearing_or_unreadable_file_is_not_selected(tmp_path, failure):
    class Files(GuardedMediaFiles):
        def stat(self, path):
            self.calls = getattr(self, "calls", 0) + 1
            if self.calls > 1:
                raise failure("controlled file read failure")
            return super().stat(path)

    source, item = fixture_source(tmp_path, files=Files())
    assert source.video_candidates_for_item(item, 1) == []


def test_recursive_selection_callback_does_not_wait_on_its_own_flight(tmp_path):
    source, item = fixture_source(tmp_path)
    recursed = False
    def status(_):
        nonlocal recursed
        if not recursed:
            recursed = True
            assert source.video_payload(7, 1)["file"]["size"] == 11
        return copy.deepcopy(item)
    source._status = status
    assert source.video_payload(7, 1)["file"]["size"] == 11


def test_overlapping_failure_is_shared_without_poisoning_next_read(tmp_path):
    entered, release = threading.Event(), threading.Event()
    execution, reads = ObservedExecution(), []
    source, item = fixture_source(tmp_path, execution=execution)
    failed = True
    def status(identifier):
        reads.append(identifier)
        if failed:
            entered.set()
            assert release.wait(3)
            raise ValueError("controlled selection failure")
        return copy.deepcopy(item)
    source._status = status
    with ThreadPoolExecutor(1, thread_name_prefix="leader") as leader, ThreadPoolExecutor(1, thread_name_prefix="follower") as follower:
        first = leader.submit(source.video_payload, 7, 1)
        assert entered.wait(3)
        second = follower.submit(source.video_payload, 7, 1)
        try:
            assert execution.joined.wait(3)
        finally:
            release.set()
        for future in [first, second]:
            with pytest.raises(ValueError, match="controlled selection failure"):
                future.result(3)
    assert reads == [7]
    failed = False
    assert source.video_payload(7, 1)["file"]["size"] == 11
    assert reads == [7, 7]


def test_different_episodes_do_not_wait_for_each_others_inspection(tmp_path):
    entered, release = threading.Event(), threading.Event()
    source, item = fixture_source(tmp_path)
    def status(_):
        if threading.current_thread().name.startswith("leader"):
            entered.set()
            assert release.wait(3)
        return copy.deepcopy(item)
    source._status = status
    with ThreadPoolExecutor(1, thread_name_prefix="leader") as leader, ThreadPoolExecutor(1, thread_name_prefix="other") as other:
        first = leader.submit(source.video_payload, 7, 1)
        assert entered.wait(3)
        try:
            assert other.submit(source.video_payload, 7, 1.5).result(2)["file"]["size"] == 15
        finally:
            release.set()
        assert first.result(3)["file"]["size"] == 11


def test_changed_selection_policy_does_not_join_an_older_inspection(tmp_path):
    entered, release = threading.Event(), threading.Event()
    source, item = fixture_source(tmp_path)
    revision = [1]
    source._selection_revision = lambda: revision[0]
    def status(_):
        if threading.current_thread().name.startswith("leader"):
            entered.set()
            assert release.wait(3)
        return copy.deepcopy(item)
    source._status = status
    with ThreadPoolExecutor(1, thread_name_prefix="leader") as leader, ThreadPoolExecutor(1, thread_name_prefix="other") as other:
        first = leader.submit(source.video_payload, 7, 1)
        assert entered.wait(3)
        revision[0] = 2
        try:
            assert other.submit(source.video_payload, 7, 1).result(1)["file"]["size"] == 11
        finally:
            release.set()
        assert first.result(3)["file"]["size"] == 11


def test_unknown_execution_subclass_keeps_private_revocation_isolated(tmp_path):
    entered, release, follower_ready = (threading.Event() for _ in range(3))
    revoked = threading.Event()
    class Execution(ContextExternalExecution):
        def __init__(self):
            self.local = threading.local()
        def checkpoint(self):
            super().checkpoint()
            self.local.count = getattr(self.local, "count", 0) + 1
            if threading.current_thread().name.startswith("follower") and self.local.count == 4:
                follower_ready.set()
            if threading.current_thread().name.startswith("leader") and revoked.is_set():
                raise InterruptedError("only leader revoked")
    source, item = fixture_source(tmp_path, execution=Execution(), share_selection=None)
    reads = []
    def status(identifier):
        reads.append(identifier)
        if threading.current_thread().name.startswith("leader"):
            entered.set()
            assert release.wait(3)
            revoked.set()
        return copy.deepcopy(item)
    source._status = status
    with ThreadPoolExecutor(1, thread_name_prefix="leader") as leader, ThreadPoolExecutor(1, thread_name_prefix="follower") as follower:
        first = leader.submit(source.video_payload, 7, 1)
        assert entered.wait(3)
        second = follower.submit(source.video_payload, 7, 1)
        try:
            assert follower_ready.wait(3)
        finally:
            release.set()
        with pytest.raises(InterruptedError, match="only leader revoked"):
            first.result(3)
        assert second.result(3)["file"]["size"] == 11
    assert reads == [7, 7]


def test_runtime_shutdown_interrupts_waiter_without_leaking_selection(tmp_path):
    from ab_monitor.runtime.execution import RuntimeExecution

    entered, release, waiting, finished = (threading.Event() for _ in range(4))
    class Execution(RuntimeExecution):
        def checkpoint(self):
            if threading.current_thread().name == "waiting-reader":
                waiting.set()
            super().checkpoint()
    execution = Execution()
    source, item = fixture_source(tmp_path, execution=execution)
    def status(_):
        entered.set()
        assert release.wait(3)
        return copy.deepcopy(item)
    source._status = status
    errors = []
    def run():
        try:
            source.video_payload(7, 1)
        except Exception as exc:
            errors.append(exc)
        finally:
            finished.set()
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(source.video_payload, 7, 1)
        assert entered.wait(3)
        thread = threading.Thread(target=run, name="waiting-reader")
        thread.start()
        try:
            assert waiting.wait(3)
            execution.begin_shutdown()
            assert finished.wait(0.5), "waiter ignored runtime shutdown while inspection was blocked"
        finally:
            release.set()
            thread.join(3)
        with pytest.raises(InterruptedError, match="closing"):
            first.result(3)
    assert len(errors) == 1 and isinstance(errors[0], InterruptedError)


def test_authenticated_metadata_and_subtitle_http_share_actual_source_owner(tmp_path):
    from ab_monitor.main import create_app
    from ab_monitor.playback.rules import video_cache_key
    from ab_monitor.runtime.execution import RuntimeExecution
    from fastapi.testclient import TestClient
    from runtime_test_support import graph_for
    from test_metadata_callers import config_for

    _, item = fixture_source(tmp_path)
    entered, release, waiting = (threading.Event() for _ in range(3))
    owner, reads = [], []

    class Execution(RuntimeExecution):
        def __init__(self):
            super().__init__()
            self.local = threading.local()
        def checkpoint(self):
            super().checkpoint()
            self.local.count = getattr(self.local, "count", 0) + 1
            if entered.is_set() and threading.get_ident() != owner[0] and self.local.count == 4:
                waiting.set()

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        route = "/api/video/meta?bangumi_id=7&episode=1&file=0"
        assert client.get(route).status_code == 401
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        runtime = client.app.state.runtime
        graph = graph_for(runtime)
        graph.settings.downloads_host = tmp_path
        source = graph.playback_sources
        source.execution = Execution()
        def status(identifier):
            reads.append(identifier)
            if len(reads) == 1:
                owner.append(threading.get_ident())
                entered.set()
                assert release.wait(5)
            return copy.deepcopy(item)
        source._status = status
        for name in ["one.mp4", "fractional.mp4"]:
            key = video_cache_key(tmp_path / name)
            runtime.cache.set("video_meta", key, {"duration": 120, "height": 240, "width": 320,
                "codec_name": "h264", "pix_fmt": "yuv420p", "audio_codec": "aac"})
            runtime.cache.set("embedded_subtitles", key + ":subtitle-assets-v3", {"subtitles": [], "fonts": []})
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(client.get, route)
            assert entered.wait(5)
            second = pool.submit(client.get, "/api/subtitles?bangumi_id=7&episode=1&file=0")
            try:
                assert waiting.wait(5)
            finally:
                release.set()
            metadata, subtitles = first.result(5), second.result(5)
        assert metadata.status_code == subtitles.status_code == 200
        assert metadata.json()["file"]["name"] == "one.mp4"
        assert subtitles.json()["subtitles"] == []
        assert reads == [7], "real metadata/subtitle routes repeated source inspection"
        fractional = client.get("/api/video/meta?bangumi_id=7&episode=1.5&file=0")
        # 2026-12-03 审查对齐: 编号规则允许小数集号(CODEX_HANDOFF「decimals such
        # as 11.5」), 兼容解析器自 sync85 起不再整数-only; 1.5 直接命中 fractional.mp4。
        assert fractional.status_code == 200
        assert fractional.json()["file"]["name"] == "fractional.mp4"
        assert runtime.web_playback.video(7, 1.5, 0)["file"]["name"] == "fractional.mp4"
        # 1.5 是新选源键: HTTP 路由与 video() 直调各发生一次源检读(共 3 次);
        # 两者各自读一次属现行契约, 本断言守护的是「不因重复解析而放大读次数」。
        assert reads == [7, 7, 7]
        assert not hasattr(runtime, "_monitor")


@pytest.mark.parametrize("revision", [1, []], ids=["shared", "unavailable-revision"])
def test_selection_keeps_special_file_and_status_for_same_number(tmp_path, revision):
    source, item = fixture_source(tmp_path)
    (tmp_path / "special.mp4").write_bytes(b"special")
    item["local"]["files"].append({
        "kind": "video", "completed": True, "episode": 1, "episode_kind": "sp", "relative": "special.mp4",
    })
    item["episode_statuses"].append({"episode": 1, "episode_kind": "sp", "status": "complete"})
    source._selection_revision = lambda: revision
    payload = source.video_payload(7, 1, episode_kind="sp")
    assert payload["file"]["name"] == "special.mp4"
    assert payload["episode_status"]["episode_kind"] == "sp"


def test_same_number_tv_and_special_use_independent_inspections(tmp_path):
    entered, release = threading.Event(), threading.Event()
    source, item = fixture_source(tmp_path)
    item["local"]["files"][1].update(episode=1, episode_kind="sp")

    def status(_):
        if threading.current_thread().name.startswith("leader"):
            entered.set()
            assert release.wait(3)
        return copy.deepcopy(item)

    source._status = status
    with ThreadPoolExecutor(1, thread_name_prefix="leader") as leader, ThreadPoolExecutor(1) as other:
        first = leader.submit(source.video_payload, 7, 1)
        assert entered.wait(3)
        try:
            special = other.submit(source.video_payload, 7, 1, episode_kind="sp").result(1)
            assert special["file"]["name"] == "fractional.mp4"
        finally:
            release.set()
        assert first.result(3)["file"]["name"] == "one.mp4"


@pytest.mark.parametrize("missing", ["title", "episode", "unavailable", "outside"])
def test_background_miss_neither_refreshes_catalogue_nor_marks_itself_as_a_viewer(tmp_path, missing):
    service, item = fixture_source(tmp_path)
    refreshes, touches = [], []
    service._refresh = lambda **kw: refreshes.append(kw)
    service._foreground_activity = lambda: touches.append(True)
    if missing == "title":
        service._status = lambda _id: None
    if missing == "unavailable":
        item["local"]["files"][0]["completed"] = False
    if missing == "outside":
        item["local"]["files"][0]["relative"] = "../not-a-source.mp4"
    episode = 7 if missing == "episode" else 1
    with pytest.raises((FileNotFoundError, ValueError)):
        service.background_video_payload(7, episode, 0, "tv", None)
    assert not touches and not refreshes
    with pytest.raises((FileNotFoundError, ValueError)):
        service.video_payload(7, episode, 0)
    assert touches and refreshes
