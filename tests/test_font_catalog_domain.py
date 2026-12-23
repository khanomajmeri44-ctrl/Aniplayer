from __future__ import annotations

import io
import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.playback.fonts import FontCatalogService
from font_catalog_parity_scenarios import all_observations
from runtime_test_support import graph_for, jobs_for


def test_all_fifty_genuine_original_font_observations(tmp_path):
    expected = json.loads((Path(__file__).parent / "fixtures/font_catalog_original.json").read_text())
    assert all_observations(tmp_path) == expected


@pytest.mark.parametrize("phase", ["before", "stream"])
def test_revoked_font_upload_cannot_write_or_change_preference(tmp_path, phase):
    saved = []
    active = [True]
    service = FontCatalogService(
        configuration=lambda: SimpleNamespace(static_dir=tmp_path / "static"),
        cache=None,
        select_family=lambda family: saved.append(family),
        system_roots=lambda: [],
    )

    def check():
        if not active[0]:
            raise InterruptedError("cancelled")

    class Stream(io.BytesIO):
        def read(self, *args):
            value = super().read(*args)
            if phase == "stream":
                active[0] = False
            return value

    with pytest.raises(InterruptedError), external_execution(check):
        if phase == "before":
            active[0] = False
        service.upload_subtitle_font_payload("font.ttf", 4, Stream(b"font"))
    assert not (tmp_path / "static/fonts/font.ttf").exists() and saved == []


def test_font_upload_does_not_clobber_newer_sqlite_configuration(tmp_path):
    from ab_monitor.configuration.sqlite import SqliteSettingsStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    older = SqliteSettingsStore(repository, tmp_path / "settings.json", lock_path=tmp_path / "settings.lock")
    newer = SqliteSettingsStore(repository, tmp_path / "settings.json", lock_path=tmp_path / "settings.lock")
    newer.patch_services({"qb_url": "http://controlled.test/newer"})
    service = FontCatalogService(
        configuration=lambda: SimpleNamespace(static_dir=tmp_path / "static"),
        cache=None,
        select_family=older.select_subtitle_font_family,
        system_roots=lambda: [],
    )
    result = service.upload_subtitle_font_payload("font.ttf", 4, io.BytesIO(b"font"))
    assert result["imported"] == 1
    assert repository.load_settings()["services"]["qb_url"] == "http://controlled.test/newer"
    assert repository.load_settings()["subtitles"]["font_family"] == "font"


gate = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/check_legacy_boundaries.py"))


@pytest.mark.parametrize(
    "code",
    [
        "def build_runtime():\n return monitor.subtitle_font_entries",
        "def build_runtime():\n alias=monitor\n return alias.upload_subtitle_font_payload",
        'def build_runtime():\n return getattr(monitor,"resolve_system_font_path")',
        'from operator import attrgetter\ndef build_runtime():\n return attrgetter("monitor.system_subtitle_font_entries")',
        "class ModernMonitor:\n def subtitle_font_entries(self):\n  return []",
        "class ModernMonitor:\n upload_subtitle_font_payload=lambda self,*args: {}",
    ],
)
def test_old_font_rule_binding_rejected(tmp_path, code):
    folder = tmp_path / "backend/ab_monitor/integrations"
    folder.mkdir(parents=True)
    path = folder / "legacy.py"
    path.write_text(code)
    assert any("old font" in message for message in gate["find_violations"](path, tmp_path))


def test_duplicate_font_rule_owner_rejected(tmp_path):
    (tmp_path / "ab_bangumi_monitor.py").write_text("class Monitor:\n def subtitle_font_entries(self):\n  return []\n")
    assert gate.get("font_ownership_violations", lambda root: [])(tmp_path)


@pytest.mark.parametrize("outcome", ["cached", "error"])
def test_cancelled_cache_observation_cannot_return_legacy_fonts(tmp_path, outcome):
    active = [True]
    writes = []

    def check():
        if not active[0]:
            raise InterruptedError("cancelled")

    def read(*args):
        active[0] = False
        if outcome == "error":
            raise OSError("late cache error")
        return [{"family": "old", "unknown": "retain"}]

    owner = FontCatalogService(
        configuration=lambda: SimpleNamespace(static_dir=tmp_path),
        cache=SimpleNamespace(get=read, set=lambda *a: writes.append(a)),
        select_family=lambda value: None,
        system_roots=lambda: [],
    )
    with pytest.raises(InterruptedError), external_execution(check):
        owner.system_subtitle_font_entries()
    assert writes == []


def test_archive_member_cancel_preserves_existing_font_and_preference(tmp_path, monkeypatch):
    import zipfile

    from font_catalog_parity_scenarios import archive

    font = tmp_path / "static/fonts/font.ttf"
    font.parent.mkdir(parents=True)
    font.write_bytes(b"previous")
    active, saved = [True], []

    def check():
        if not active[0]:
            raise InterruptedError("cancelled")

    original = zipfile.ZipExtFile.read

    def read(handle, *args, **kwargs):
        value = original(handle, *args, **kwargs)
        active[0] = False
        return value

    monkeypatch.setattr(zipfile.ZipExtFile, "read", read)
    owner = FontCatalogService(
        configuration=lambda: SimpleNamespace(static_dir=tmp_path / "static"),
        cache=None,
        select_family=saved.append,
        system_roots=lambda: [],
    )
    data = archive([("nested/font.ttf", b"new")])
    with pytest.raises(InterruptedError), external_execution(check):
        owner.upload_subtitle_font_payload("fonts.zip", len(data), io.BytesIO(data), "replace")
    assert font.read_bytes() == b"previous" and saved == []


@pytest.mark.parametrize("revoke", [True, False])
def test_final_font_publish_is_fenced_and_temporary_file_cleaned(tmp_path, monkeypatch, revoke):
    original = Path.write_bytes
    active, commits, saved = [True], [], []
    target = tmp_path / "static/fonts/font.ttf"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous")

    def write(path, data):
        value = original(path, data)
        active[0] = not revoke
        return value

    def check():
        if not active[0]:
            raise InterruptedError("cancelled after staged write")

    def commit(callback):
        check()
        commits.append(True)
        callback()

    monkeypatch.setattr(Path, "write_bytes", write)
    owner = FontCatalogService(
        configuration=lambda: SimpleNamespace(static_dir=tmp_path / "static"),
        cache=None,
        select_family=saved.append,
        system_roots=lambda: [],
    )
    if revoke:
        with pytest.raises(InterruptedError), external_execution(check, commit):
            owner.upload_subtitle_font_payload("font.ttf", 3, io.BytesIO(b"new"), "replace")
        assert target.read_bytes() == b"previous" and saved == commits == []
    else:
        with external_execution(check, commit):
            owner.upload_subtitle_font_payload("font.ttf", 3, io.BytesIO(b"new"), "replace")
        assert target.read_bytes() == b"new" and saved == ["font"] and len(commits) == 2
    assert sorted(p.name for p in target.parent.iterdir()) == ["font.ttf"]


def test_system_font_cache_one_hundred_reads_are_sqlite_read_only(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from sqlalchemy import event
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        rows = [{"family": "Old", "unknown": {"retain": True}}]
        runtime.cache.set("system_fonts", "subtitle-fonts", rows)
        runtime.cache.set("other", "untouched", {"preserve": True})
        statements = []
        event.listen(
            runtime.repository.engine,
            "before_cursor_execute",
            lambda conn, cursor, sql, params, context, many: statements.append(sql),
        )
        for _ in range(100):
            assert runtime.font_catalog.system_subtitle_font_entries() == rows
        assert all(sql.lstrip().upper().startswith("SELECT") for sql in statements), statements
        assert runtime.cache.get_any("other", "untouched") == {"preserve": True}
    finally:
        runtime.close()


@pytest.mark.parametrize("interruption", ["cancel", "reclaim"])
@pytest.mark.parametrize("outcome", ["success", "error"])
def test_actual_sqlite_task_authority_cannot_publish_late_stream(tmp_path, interruption, outcome):
    import threading

    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    jobs, actor = jobs_for(runtime), JobActor(user_id="owner")
    identifier = jobs.submit(JobSubmission(job_type="agent_search", title="font", actor=actor)).job["id"]
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    results, errors = [], []
    original = runtime.repository.load_settings()

    class Stream(io.BytesIO):
        def read(self, *args):
            entered.set()
            assert release.wait(10)
            if outcome == "error":
                raise OSError("late upload stream")
            return super().read(*args)

    def execute():
        try:
            with external_execution(context.checkpoint, context.commit):
                results.append(runtime.font_catalog.upload_subtitle_font_payload("font.ttf", 4, Stream(b"font")))
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(5)
        queried = []
        reader = threading.Thread(target=lambda: queried.extend(jobs.get(identifier) for _ in range(100)))
        reader.start()
        reader.join(3)
        assert not reader.is_alive() and len(queried) == 100, "stream held task store lock"
        if interruption == "cancel":
            jobs.job_action({"job_id": identifier, "action": "cancel"}, actor)
            token = claim.token
        else:
            jobs.recover_after_restart(requeue=True)
            renewed = jobs.claim(identifier)
            assert renewed.ok and renewed.token != claim.token
            token = renewed.token
    finally:
        release.set()
        worker.join(5)
    try:
        assert not worker.is_alive() and results == [] and len(errors) == 1
        assert isinstance(errors[0], ExecutionCanceled if interruption == "cancel" else ExecutionLost)
        assert jobs.get(identifier)["exec_token"] == token
        assert not (graph_for(runtime).settings.static_dir / "fonts/font.ttf").exists()
        assert runtime.repository.load_settings() == original
        assert runtime.cache.get_any("system_fonts", "subtitle-fonts") is None
    finally:
        runtime.close()


def test_two_upload_threads_keep_execution_context_separate(tmp_path):
    import threading

    barrier = threading.Barrier(2)
    revoked = threading.Event()
    saved, results, errors = [], {}, {}
    owner = FontCatalogService(
        configuration=lambda: SimpleNamespace(static_dir=tmp_path),
        cache=None,
        select_family=saved.append,
        system_roots=lambda: [],
    )

    class Stream(io.BytesIO):
        def __init__(self, name):
            super().__init__(b"font")
            self.name = name

        def read(self, *args):
            barrier.wait(timeout=5)
            if self.name == "cancelled":
                revoked.set()
            return super().read(*args)

    def run(name):
        def check():
            if name == "cancelled" and revoked.is_set():
                raise InterruptedError("this execution cancelled")

        try:
            with external_execution(check):
                results[name] = owner.upload_subtitle_font_payload(name + ".ttf", 4, Stream(name))
        except Exception as error:
            errors[name] = error

    workers = [threading.Thread(target=run, args=(name,)) for name in ["cancelled", "healthy"]]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(6)
        assert not worker.is_alive()
    assert set(results) == {"healthy"} and results["healthy"]["imported"] == 1
    assert isinstance(errors.get("cancelled"), InterruptedError) and saved == ["healthy"]
    assert not (tmp_path / "fonts/cancelled.ttf").exists()


def test_font_owner_import_and_execution_are_independent_in_actual_child(tmp_path):
    import os
    import subprocess
    import sys

    source = Path(__file__).resolve().parents[1]
    script = """import json,sys
from pathlib import Path
from font_catalog_parity_scenarios import all_observations
from ab_monitor.playback.fonts import FontCatalogService
root=Path(sys.argv[1]).resolve()
assert Path(sys.modules[FontCatalogService.__module__].__file__).resolve()==root/'backend/ab_monitor/playback/fonts.py'
expected=json.loads((root/'tests/fixtures/font_catalog_original.json').read_text())
assert all_observations(Path(sys.argv[2]))==expected
assert not {'ab_bangumi_monitor','ab_monitor_legacy_core'} & set(sys.modules)
print('50 source-proven independent font observations')
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(source), str(tmp_path)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(source / "backend"), str(source / "tests")])},
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "50 source-proven" in result.stdout


def test_actual_runtime_web_font_capability_bypasses_old_facade_and_follows_settings(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert not hasattr(runtime, "_monitor")
        runtime.font_catalog._system_roots = lambda: []
        for directory, name in [(tmp_path / "left", "left.ttf"), (tmp_path / "right", "right.ttf")]:
            (directory / "fonts").mkdir(parents=True)
            (directory / "fonts" / name).write_bytes(b"font")
            graph_for(runtime).settings.static_dir = directory
            assert [row["name"] for row in runtime.web_playback.fonts()] == [name]
        assert runtime.font_catalog is graph_for(runtime).font_catalog
    finally:
        runtime.close()


def test_narrow_sqlite_font_selection_preserves_unknown_data_and_failed_write(tmp_path, monkeypatch):
    import copy

    from ab_monitor.configuration.sqlite import SqliteSettingsStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    store = SqliteSettingsStore(repository, tmp_path / "settings.json", lock_path=tmp_path / "lock")
    original = repository.load_settings()
    original["future_extension"] = {"keep": True}
    original["subtitles"]["unknown"] = {"preserve": True}
    repository.save_settings(original)
    store.select_subtitle_font_family("chosen")
    expected = copy.deepcopy(original)
    expected["subtitles"]["font_family"] = "chosen"
    assert repository.load_settings() == expected

    def fail(*args):
        raise OSError("write failed")

    monkeypatch.setattr(store.storage, "write", fail)
    with pytest.raises(OSError):
        store.select_subtitle_font_family("failed")
    assert repository.load_settings() == expected
    assert store.data["subtitles"]["font_family"] == "chosen"
