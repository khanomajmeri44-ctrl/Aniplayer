from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.downloads.history import CacheReplacementHistoryStore, ReplacementHistoryService
from replacement_history_parity_scenarios import HistoryCache, observations
from runtime_test_support import graph_for


def test_history_replays_forty_original_results_and_logical_writes() -> None:
    def make(cache, clock):
        return ReplacementHistoryService(CacheReplacementHistoryStore(cache), timestamp=clock.iso)

    expected = json.loads((Path(__file__).parent / "fixtures/replacement_history_parity_transcript.json").read_text())
    expected = copy.deepcopy(expected)
    expected["labels-mixed-entries"]["result"]["replacements"][1]["episode"] = 4.5
    expected["sources-mixed-entries"]["result"][2]["episode"] = 4.5
    fractional = expected["fractional-legacy-truncation"]
    for value in [fractional["stored"], fractional["trace"][1][3]]:
        entries = value["episodes"]
        entries["2.5"] = entries.pop("2")
        entries["2.5"]["episode"] = 2.5
        entries["3.9"] = entries.pop("3")
        entries["3.9"]["episode"] = 3.9
    assert observations(make) == expected


def test_history_independent_process_uses_real_sqlite_without_core(tmp_path) -> None:
    root = Path(__file__).resolve().parents[1]
    program = """
import sys
from pathlib import Path
from ab_monitor.repositories.state import StateRepository
from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.downloads.history import CacheReplacementHistoryStore, ReplacementHistoryService
repository=StateRepository(Path(sys.argv[1]));repository.initialize()
service=ReplacementHistoryService(CacheReplacementHistoryStore(SqliteCacheAdapter(repository)))
service.record_replacement_history({'id':7},{'id':3,'name':'group'},[{'episode':2,'hash':'a'*40,'title':'E02'}])
result=service.replacement_history_sources({'id':7})
assert result[0]['episode']==2 and result[0]['source_type']=='replacement_history'
stored=repository.get_cache_entry('replacement_history','7')['value']
assert stored['episodes']['2']['group_name']=='group'
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
repository.engine.dispose()
"""
    subprocess.run(
        [sys.executable, "-c", program, str(tmp_path / "state.db")],
        cwd=root,
        env={"PYTHONPATH": str(root / "backend")},
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("fails", [False, True])
def test_revoked_history_read_cannot_return_result_or_write(fails) -> None:
    trace = []
    cache = HistoryCache({"episodes": {"2": {"episode": 2, "hash": "a" * 40}}}, trace)
    active = [True]
    read = cache.get_any

    def revoked(namespace, key):
        value = read(namespace, key)
        active[0] = False
        if fails:
            raise OSError("late record read")
        return value

    def check():
        if not active[0]:
            raise InterruptedError("record read lost")

    cache.get_any = revoked
    service = ReplacementHistoryService(CacheReplacementHistoryStore(cache))
    with pytest.raises(InterruptedError), external_execution(check):  # noqa: SIM117 - assert before scope exit
        with pytest.raises(InterruptedError, match="record read lost"):
            service.replacement_history_sources({"id": 7})
    assert not any(row[0] == "write" for row in trace)


@pytest.mark.parametrize("fails", [False, True])
def test_revoked_clock_inside_mutation_leaves_old_records_unchanged(fails) -> None:
    trace = []
    original = {"episodes": {"1": {"episode": 1, "title": "retained"}}, "extension": True}
    cache = HistoryCache(original, trace)
    active = [True]

    def clock():
        active[0] = False
        if fails:
            raise OSError("clock failed after loss")
        return "expired"

    def check():
        if not active[0]:
            raise InterruptedError("clock execution lost")

    service = ReplacementHistoryService(CacheReplacementHistoryStore(cache), timestamp=clock)
    with pytest.raises(InterruptedError), external_execution(check):  # noqa: SIM117 - assert before scope exit
        with pytest.raises(InterruptedError, match="clock execution lost"):
            service.record_replacement_history({"id": 7}, {"id": 3}, [{"episode": 2}])
    assert cache.rows[("replacement_history", "7")] == original
    assert not any(row[0] == "write" for row in trace)


def test_history_rejected_commit_does_not_enter_storage_mutation() -> None:
    trace = []
    cache = HistoryCache({"episodes": {}}, trace)
    service = ReplacementHistoryService(CacheReplacementHistoryStore(cache))

    def reject(callback):
        raise InterruptedError("lease does not own write")

    with external_execution(lambda: None, reject), pytest.raises(InterruptedError, match="lease does not own write"):
        service.record_replacement_history({"id": 7}, {"id": 3}, [{"episode": 2}])
    assert trace == [] and cache.rows[("replacement_history", "7")] == {"episodes": {}}


def test_failed_store_update_rechecks_revoked_execution_before_reporting_io_error() -> None:
    active = [True]

    class FailedStore:
        def read(self, key):
            return {"episodes": {}}

        def update(self, key, mutation):
            active[0] = False
            raise OSError("database read failed after execution expired")

    def check():
        if not active[0]:
            raise InterruptedError("expired record write")

    service = ReplacementHistoryService(FailedStore())
    with pytest.raises(InterruptedError), external_execution(check):  # noqa: SIM117 - assert inside active scope
        with pytest.raises(InterruptedError, match="expired record write"):
            service.record_replacement_history({"id": 7}, {"id": 3}, [{"episode": 2}])


def test_history_returns_detached_copy_without_repairing_stored_malformed_data() -> None:
    trace = []
    cache = HistoryCache({"episodes": ["invalid"], "extension": {"keep": True}}, trace)
    service = ReplacementHistoryService(CacheReplacementHistoryStore(cache))
    value = service.replacement_history(7)
    value["extension"]["keep"] = False
    value["episodes"]["2"] = {"title": "not persisted"}
    assert cache.rows[("replacement_history", "7")] == {"episodes": ["invalid"], "extension": {"keep": True}}
    assert not any(row[0] == "write" for row in trace)


def test_history_two_process_writers_keep_all_episode_records_and_extensions(tmp_path) -> None:
    import os

    from ab_monitor.repositories.state import StateRepository

    root = Path(__file__).resolve().parents[1]
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.set_cache("replacement_history", "7", {"episodes": {}, "extension": {"keep": True}})
    repository.set_cache("unrelated", "7", {"keep": True})
    program = """
import sys,time
from pathlib import Path
from ab_monitor.repositories.state import StateRepository
from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.downloads.history import CacheReplacementHistoryStore, ReplacementHistoryService
directory=Path(sys.argv[1]); actor=sys.argv[2]
repository=StateRepository(directory/'state.db'); repository.initialize()
service=ReplacementHistoryService(CacheReplacementHistoryStore(SqliteCacheAdapter(repository)))
(directory/('ready-'+actor)).write_text('ready')
deadline=time.monotonic()+10
while not (directory/'start').exists():
    assert time.monotonic()<deadline
    time.sleep(.01)
offset=0 if actor=='left' else 100
for n in range(1,16):
    service.record_replacement_history({'id':7},{'id':3,'name':actor},[{'episode':offset+n}])
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
repository.engine.dispose()
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", program, str(tmp_path), actor],
            cwd=root,
            env=dict(os.environ, PYTHONPATH=str(root / "backend")),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for actor in ["left", "right"]
    ]
    try:
        import time

        deadline = time.monotonic() + 10
        while not all((tmp_path / ("ready-" + actor)).exists() for actor in ["left", "right"]):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        (tmp_path / "start").write_text("start")
        for process in processes:
            output, error = process.communicate(timeout=15)
            assert process.returncode == 0, (output, error)
        stored = repository.get_cache_entry("replacement_history", "7")["value"]
        assert set(stored["episodes"]) == {str(n) for n in [*range(1, 16), *range(101, 116)]}
        assert stored["extension"] == {"keep": True}
        assert repository.get_cache_entry("unrelated", "7")["value"] == {"keep": True}
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate()
        repository.engine.dispose()


def test_cancel_during_real_cache_file_lock_wait_prevents_write(tmp_path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.repositories.state import StateRepository
    from ab_monitor.services.locks import ProcessFileRLock

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    original = {"episodes": {"1": {"episode": 1}}, "extension": True}
    repository.set_cache("replacement_history", "7", original)
    holder = SqliteCacheAdapter(repository)
    writer = SqliteCacheAdapter(repository)
    waiting, canceled = Event(), Event()

    class ObservedLock(ProcessFileRLock):
        def _acquire_file(self, handle, deadline):
            waiting.set()
            super()._acquire_file(handle, deadline)

    writer.process_lock = ObservedLock(writer.process_lock.path)
    service = ReplacementHistoryService(CacheReplacementHistoryStore(writer))

    def write():
        def check():
            if canceled.is_set():
                raise InterruptedError("canceled while waiting for cache lock")

        with external_execution(check):
            service.record_replacement_history({"id": 7}, {"id": 3}, [{"episode": 2}])

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with holder.process_lock:
                pending = pool.submit(write)
                assert waiting.wait(2)
                assert not pending.done()
                canceled.set()
            with pytest.raises(InterruptedError, match="canceled while waiting"):
                pending.result(timeout=3)
        assert repository.get_cache_entry("replacement_history", "7")["value"] == original
    finally:
        repository.engine.dispose()


def test_shared_history_service_preserves_two_thread_execution_contexts(tmp_path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import ContextVar
    from threading import Barrier

    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    actor = ContextVar("replacement_history_actor")
    service = ReplacementHistoryService(
        CacheReplacementHistoryStore(SqliteCacheAdapter(repository)),
        timestamp=actor.get,
    )
    start = Barrier(2)

    def write(key):
        token = actor.set(str(key))
        checks = []

        def check():
            assert actor.get() == str(key)
            checks.append(key)

        try:
            with external_execution(check):
                start.wait(timeout=2)
                service.record_replacement_history({"id": key}, {"id": 3}, [{"episode": 2}])
            assert len(checks) >= 5
        finally:
            actor.reset(token)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(write, key) for key in [7, 8]]
            for result in results:
                result.result(timeout=5)
        for key in [7, 8]:
            value = repository.get_cache_entry("replacement_history", str(key))["value"]
            assert value["episodes"]["2"]["submitted_at"] == value["updated_at"] == str(key)
    finally:
        repository.engine.dispose()


def test_runtime_history_facades_and_catalog_use_one_owner_after_refresh(tmp_path, monkeypatch) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = runtime.replacement_records
        monitor = graph_for(runtime)
        assert service is monitor.replacement_records
        runtime.refresh_clients()
        assert service is runtime.replacement_records is monitor.replacement_records
        ab = {"id": 7, "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=4&subgroupid=3"}
        service.record_replacement_history(ab, {"id": 3, "name": "new-owner"}, [{"episode": 2}])
        assert service.replacement_history(7)["episodes"]["2"]["episode"] == 2
        assert not hasattr(runtime, "_monitor")
        assert runtime.catalog_builder.replacement_sources.__self__ is service
        assert runtime.catalog_builder.subtitle_info.__self__ is service
        assert runtime.catalog_builder.replacement_sources(ab) == service.replacement_history_sources(ab)
        assert runtime.catalog_builder.subtitle_info(ab) == service.subtitle_info_for(ab)
    finally:
        runtime.close()


def test_runtime_history_polling_is_read_only_and_preserves_other_namespaces(tmp_path) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from sqlalchemy import event
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        repository = runtime.repository
        original = {"episodes": {"2": {"episode": 2, "hash": "a" * 40}}, "extension": {"keep": True}}
        repository.set_cache("replacement_history", "7", original)
        repository.set_cache("unrelated", "7", {"keep": True})
        writes = []

        def observe(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE", "REPLACE"}:
                writes.append(statement)

        event.listen(repository.engine, "before_cursor_execute", observe)
        try:
            for _ in range(100):
                value = runtime.replacement_records.replacement_history(7)
                value["extension"]["keep"] = False
                runtime.replacement_records.replacement_history_sources({"id": 7})
                runtime.replacement_records.subtitle_info_for({"id": 7})
        finally:
            event.remove(repository.engine, "before_cursor_execute", observe)
        assert writes == []
        assert repository.get_cache_entry("replacement_history", "7")["value"] == original
        assert repository.get_cache_entry("unrelated", "7")["value"] == {"keep": True}
    finally:
        runtime.close()


def test_history_capture_refuses_facade_and_remote_archive_contains_tool(tmp_path) -> None:
    import os
    import runpy
    import tarfile

    root = Path(__file__).resolve().parents[1]
    tool = root / "tools/replacement_history_parity_capture.py"
    result = subprocess.run(
        [sys.executable, str(tool), "--source-root", str(root), "--output", str(tmp_path / "invalid.json")],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "backend")),
        capture_output=True,
    )
    assert result.returncode != 0 and not (tmp_path / "invalid.json").exists()
    assert b"Refuse migrated facade" in result.stderr
    runner = runpy.run_path(str(root / "tools/run_remote_backend_tests.py"))
    archive = tmp_path / "snapshot.tar.gz"
    runner["build_archive"](archive)
    with tarfile.open(archive) as package:
        actual = package.extractfile("tools/replacement_history_parity_capture.py")
        assert actual is not None and actual.read() == tool.read_bytes()


def test_record_replacement_history_preserves_url_and_magnet_for_retry() -> None:
    from ab_monitor.downloads.history import CacheReplacementHistoryStore, ReplacementHistoryService
    from replacement_history_parity_scenarios import HistoryCache, HistoryClock

    cache = HistoryCache(None, [])
    service = ReplacementHistoryService(CacheReplacementHistoryStore(cache), timestamp=HistoryClock().iso)
    ab = {"id": 7, "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=77&subgroupid=1"}
    group = {"id": 3, "name": "替换组", "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=77&subgroupid=3"}
    service.record_replacement_history(
        ab,
        group,
        [{
            "episode": 8,
            "hash": None,
            "title": "[替换组] Show - 08 [1080p]",
            "url": "https://mikanani.me/Download/20261124/hashless.torrent",
            "magnet": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
        }],
    )
    sources = service.replacement_history_sources(ab)
    assert len(sources) == 1
    assert sources[0]["url"] == "https://mikanani.me/Download/20261124/hashless.torrent"
    assert sources[0]["magnet"] == "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
