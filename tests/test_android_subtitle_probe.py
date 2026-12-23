"""Synthetic probe state must survive retries without accumulating completed device runs."""
from concurrent.futures import ThreadPoolExecutor

from tools import android_subtitle_probe_server as probe


def test_probe_does_not_reject_later_device_suites_after_idle():
    now = 1.0
    runs = probe.ProbeRuns(clock=lambda: now)
    for suite in range(5):
        for case in range(9):
            name = f"{suite}-{case}"
            assert runs.event_elapsed(name) == 0
            assert runs.subtitle(name)[0] == 0
            now += 20
        now += 100
    assert runs.snapshot("0-1") == {}
    assert runs.snapshot("4-8") == {}


def test_active_run_preserves_event_clock_and_retry_counters():
    now = 0.0
    runs = probe.ProbeRuns(clock=lambda: now, max_runs=2, idle_seconds=60)
    assert runs.snapshot("missing") == {}
    assert runs.event_elapsed("event") == 0
    _, old = runs.subtitle("done")
    now += 50
    attempt, active = runs.subtitle("event")
    assert attempt == 0
    assert runs.event_elapsed("overflow") is None
    assert runs.subtitle("overflow") is None
    assert runs.snapshot("overflow") == {}
    now += 10
    assert runs.event_elapsed("new") == 0
    assert runs.event_elapsed("event") == 60
    assert runs.subtitle("event")[0] == 1
    runs.finished(active, closed=True)
    runs.finished(active, closed=False)
    assert runs.snapshot("event") == {"started": 2, "completed": 1, "closed": 1}
    # A late callback cannot modify a new context with a recycled key.
    now += 65
    assert runs.subtitle("done")[0] == 0
    runs.finished(old, closed=True)
    item = runs.snapshot("done")
    item["started"] = 0
    assert runs.snapshot("done") == {"started": 1, "completed": 0, "closed": 0}


def test_concurrent_probe_retries_have_unique_attempts_and_bounded_admission():
    runs = probe.ProbeRuns(max_runs=3)
    def ask(name):
        request = runs.subtitle(name)
        if request is None:
            return None
        attempt, handle = request
        runs.finished(handle, closed=False)
        return attempt
    with ThreadPoolExecutor(max_workers=12) as pool:
        assert sorted(pool.map(ask, ["one"] * 40)) == list(range(40))
        assert list(pool.map(ask, map(str, range(40)))).count(0) == 2
    assert runs.snapshot("one") == {"started": 40, "completed": 40, "closed": 0}


def test_archive_contains_only_source_for_the_probe():
    from tools import run_remote_backend_tests as remote

    assert "tools/android_subtitle_probe_server.py" in remote.ARCHIVE_FILES
