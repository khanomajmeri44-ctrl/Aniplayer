from __future__ import annotations

import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import external_execution
from runtime_test_support import graph_for, jobs_for
from upload_installation_parity_scenarios import ManualCache


def old_or_new(root, cache):
    if importlib.util.find_spec("ab_monitor.uploads") is not None:
        from ab_monitor.uploads.installation import UploadInstallationService

        return UploadInstallationService(cache=cache, root=lambda: root)
    import ab_bangumi_monitor as core

    owner = core.Monitor.__new__(core.Monitor)
    owner.settings = SimpleNamespace(downloads_host=root)
    owner.cache = cache
    return owner


def test_revoked_install_does_not_touch_existing_media_or_pending_upload(tmp_path):
    target = tmp_path / "video.mkv"
    target.write_bytes(b"original")
    temporary = tmp_path / ".upload.part"
    temporary.write_bytes(b"uploaded")
    cache = ManualCache()
    owner = old_or_new(tmp_path, cache)
    active = [True]

    def check():
        if not active[0]:
            raise InterruptedError("lease lost")

    with pytest.raises(InterruptedError, match="lease lost"), external_execution(check):
        active[0] = False
        owner.install_uploaded_media(target, temporary, "video.mkv")
    assert target.read_bytes() == b"original" and temporary.read_bytes() == b"uploaded"
    assert cache.value == {"extension": {"keep": True}}
    assert not list(tmp_path.glob(".ab-upload-journals/*.json"))


def test_stream_revoked_during_read_does_not_write_late_chunk(tmp_path):
    cache = ManualCache()
    owner = old_or_new(tmp_path, cache)
    active = [True]

    class Stream(io.BytesIO):
        def read(self, length):
            value = super().read(length)
            active[0] = False
            return value

    def check():
        if not active[0]:
            raise InterruptedError("lease lost")

    path = tmp_path / ".upload.part"
    with pytest.raises(InterruptedError), external_execution(check):
        owner.write_uploaded_stream(path, 3, Stream(b"abc"))
    assert not path.exists() or path.read_bytes() == b""


def test_recovery_never_installs_a_foreign_replaced_temporary_file(tmp_path):
    target = tmp_path / "video.mkv"
    target.write_bytes(b"original")
    temporary = tmp_path / ".upload.part"
    temporary.write_bytes(b"uploaded")
    owner = old_or_new(tmp_path, ManualCache())
    journal = {
        "version": 1,
        "target": str(target),
        "temporary": str(temporary),
        "backup": str(tmp_path / ".video.mkv.abupl-backup-fixed"),
        "had_target": True,
        "original_identity": list(owner.media_file_identity(target)),
        "temporary_identity": list(owner.media_file_identity(temporary)),
        "record": {"size": 8, "filename": "video.mkv"},
    }
    path = owner.media_upload_journal_dir / "pending.json"
    owner.write_media_upload_journal(path, journal)
    temporary.unlink()
    temporary.write_bytes(b"foreign-content")
    with pytest.raises(RuntimeError, match="temporary"):
        owner.recover_media_upload_journal(path)
    assert target.read_bytes() == b"original" and temporary.read_bytes() == b"foreign-content" and path.exists()


def test_recovery_preserves_pending_legacy_replacement_without_qb_snapshot(tmp_path):
    target = tmp_path / "video.mkv"
    target.write_bytes(b"original")
    temporary = tmp_path / ".upload.part"
    temporary.write_bytes(b"uploaded")
    owner = old_or_new(tmp_path, ManualCache())
    journal = owner.media_upload_journal_dir / "pending.json"
    owner.write_media_upload_journal(journal, {
        "version": 1,
        "target": str(target),
        "temporary": str(temporary),
        "backup": str(tmp_path / ".video.mkv.abupl-backup-fixed"),
        "had_target": True,
        "original_identity": list(owner.media_file_identity(target)),
        "temporary_identity": list(owner.media_file_identity(temporary)),
        "record": {"size": 8, "filename": "video.mkv"},
    })
    with pytest.raises(ValueError, match="qB"):
        owner.recover_media_upload_journal(journal)
    assert target.read_bytes() == b"original"
    assert temporary.read_bytes() == b"uploaded"
    assert journal.exists()


def test_recovery_commits_target_installed_before_uploaded_identity_was_journaled(tmp_path):
    target = tmp_path / "video.mkv"
    target.write_bytes(b"uploaded")
    backup = tmp_path / ".video.mkv.abupl-backup-fixed"
    backup.write_bytes(b"original")
    temporary = tmp_path / ".upload.part"
    owner = old_or_new(tmp_path, ManualCache())
    journal = {
        "version": 1,
        "phase": "backed_up",
        "target": str(target),
        "temporary": str(temporary),
        "backup": str(backup),
        "had_target": True,
        "original_identity": list(owner.media_file_identity(backup)),
        "temporary_identity": list(owner.media_file_identity(target)),
        "record": {"size": 8, "filename": "video.mkv"},
    }
    path = owner.media_upload_journal_dir / "pending.json"
    owner.write_media_upload_journal(path, journal)

    assert owner.recover_media_upload_journal(path) is True
    assert target.read_bytes() == b"uploaded"
    assert not backup.exists() and not temporary.exists() and not path.exists()
    assert str(target) in owner.manual_uploads()


def test_manual_records_use_latest_atomic_value_instead_of_cached_snapshot(tmp_path):
    cache = ManualCache()
    owner = old_or_new(tmp_path, cache)
    original_read = cache.get_any

    def concurrent(namespace, key):
        result = original_read(namespace, key)
        cache.value["concurrent"] = {"keep": True}
        return result

    cache.get_any = concurrent
    original_update = cache.update

    def update(namespace, key, mutation):
        cache.get_any = original_read
        cache.value["concurrent"] = {"keep": True}
        return original_update(namespace, key, mutation)

    cache.update = update
    owner.record_manual_upload(tmp_path / "video.mkv", 3, "video.mkv")
    assert cache.value["concurrent"] == {"keep": True} and str(tmp_path / "video.mkv") in cache.value


def test_original_file_and_record_effects_except_foreign_temporary_fix(tmp_path):
    import json

    from upload_installation_parity_scenarios import observations

    root = Path(__file__).resolve().parents[1]
    expected = json.loads((root / "tests/fixtures/upload_installation_original.json").read_text())
    actual = observations(old_or_new, tmp_path)
    for name in expected:
        if name != "changed-temporary":
            assert actual[name] == expected[name], name
    foreign = actual["changed-temporary"]
    assert (
        foreign["error"] == "RuntimeError: media upload temporary file changed while an interrupted upload was pending"
    )
    assert foreign["files"]["Show.mkv"] == b"original-video".hex()
    assert foreign["files"][".upload.part"] == b"foreign-temporary".hex()
    assert ".ab-upload-journals/case.json" in foreign["files"]
    assert foreign["stored"] == {"extension": {"keep": True}}


def test_actual_runtime_catalog_reads_new_upload_owner_and_preserves_live_root(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        owner = runtime.upload_installation
        assert runtime.catalog_builder.manual_uploads.__self__ is owner
        first = tmp_path / "root-a"
        first.mkdir()
        second = tmp_path / "root-b"
        second.mkdir()
        graph_for(runtime).settings.downloads_host = first
        temporary = first / ".upload.part"
        temporary.write_bytes(b"actual-runtime-media")
        owner.install_uploaded_media(first / "Show.mkv", temporary, "Show.mkv")
        assert (
            runtime.repository.get_cache_entry("manual_uploads", "files")["value"][str(first / "Show.mkv")]["size"]
            == 20
        )
        graph_for(runtime).settings.downloads_host = second
        assert owner.media_upload_journal_dir == second / ".ab-upload-journals"
        with pytest.raises(ValueError, match="下载目录"):
            owner.write_uploaded_stream(first / ".other.part", 3, io.BytesIO(b"abc"))
        assert not (first / ".other.part").exists()
    finally:
        runtime.close()


@pytest.mark.parametrize("late_error", [False, True])
def test_revocation_after_backup_keeps_recoverable_files_and_journal(tmp_path, late_error):
    from ab_monitor.uploads.files import LocalUploadFiles
    from ab_monitor.uploads.installation import UploadInstallationService

    active = [True]

    def check():
        if not active[0]:
            raise InterruptedError("file execution lost")

    target = tmp_path / "Show.mkv"
    target.write_bytes(b"original")
    temporary = tmp_path / ".upload.part"
    temporary.write_bytes(b"uploaded")

    class Files(LocalUploadFiles):
        def publish_exclusive(self, source, destination):
            super().publish_exclusive(source, destination)
            if source == target:
                active[0] = False
                if late_error:
                    raise OSError("late backup error")

    cache = ManualCache()
    owner = UploadInstallationService(cache=cache, root=lambda: tmp_path, files=Files())
    with pytest.raises(InterruptedError, match="file execution lost"), external_execution(check):
        owner.install_uploaded_media(target, temporary, "Show.mkv")
    assert not target.exists() and temporary.read_bytes() == b"uploaded"
    backups = list(tmp_path.glob(".Show.mkv.abupl-backup-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == b"original"
    assert len(list(tmp_path.glob(".ab-upload-journals/*.json"))) == 1
    assert cache.value == {"extension": {"keep": True}}
    assert owner.recover_interrupted_media_uploads() == 1
    assert target.read_bytes() == b"uploaded" and not temporary.exists()
    assert cache.value[str(target)]["size"] == 8
    assert not backups[0].exists() and not list(tmp_path.glob(".ab-upload-journals/*.json"))


def test_cancelled_waiter_exits_while_another_thread_still_holds_media_lock(tmp_path):
    import threading

    from ab_monitor.uploads.installation import UploadInstallationService

    owner = UploadInstallationService(cache=ManualCache(), root=lambda: tmp_path)
    target = tmp_path / "Show.mkv"
    target.write_bytes(b"original")
    temporary = tmp_path / ".upload.part"
    temporary.write_bytes(b"uploaded")
    waiting = threading.Event()
    cancelled = threading.Event()
    errors = []

    def run():
        checks = 0

        def check():
            nonlocal checks
            checks += 1
            if checks >= 8:
                waiting.set()
            if cancelled.is_set():
                raise InterruptedError("waiter cancelled")

        try:
            with external_execution(check):
                owner.install_uploaded_media(target, temporary, "Show.mkv")
        except Exception as exc:
            errors.append(exc)

    with owner.media_target_lock(target):
        thread = threading.Thread(target=run)
        thread.start()
        try:
            assert waiting.wait(3)
            cancelled.set()
            thread.join(1)
            assert not thread.is_alive(), "cancelled waiter needed the media lock to be released"
        finally:
            cancelled.set()
    thread.join(2)
    assert len(errors) == 1 and isinstance(errors[0], InterruptedError), errors
    assert target.read_bytes() == b"original" and temporary.read_bytes() == b"uploaded"
    assert not list(tmp_path.glob(".ab-upload-journals/*.json"))


def test_upload_reads_do_not_persist_or_expose_mutable_cached_records(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from sqlalchemy import event
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.set_cache("manual_uploads", "files", {"historical": {"unknown": [1, 2]}})
        sql = []

        def observe(connection, cursor, statement, parameters, context, many):
            sql.append(statement)

        event.listen(runtime.repository.engine, "before_cursor_execute", observe)
        try:
            for _ in range(100):
                value = runtime.upload_installation.manual_uploads()
                assert value == {"historical": {"unknown": [1, 2]}}
                value["historical"]["unknown"].append(3)
            assert not any(
                statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")) for statement in sql
            )
            assert runtime.repository.get_cache_entry("manual_uploads", "files")["value"] == {
                "historical": {"unknown": [1, 2]}
            }
        finally:
            event.remove(runtime.repository.engine, "before_cursor_execute", observe)
    finally:
        runtime.close()


@pytest.mark.parametrize("installed", [False, True])
def test_recovery_preserves_foreign_backup_instead_of_restoring_or_deleting_it(tmp_path, installed):
    target = tmp_path / "Show.mkv"
    target.write_bytes(b"original")
    backup = tmp_path / ".Show.mkv.abupl-backup-fixed"
    temporary = tmp_path / ".upload.part"
    owner = old_or_new(tmp_path, ManualCache())
    original_identity = list(owner.media_file_identity(target))
    target.replace(backup)
    journal = {
        "version": 1,
        "target": str(target),
        "temporary": str(temporary),
        "backup": str(backup),
        "had_target": True,
        "original_identity": original_identity,
        "record": {"size": 8, "filename": "Show.mkv"},
    }
    if installed:
        target.write_bytes(b"uploaded")
        journal["uploaded_identity"] = list(owner.media_file_identity(target))
    backup.unlink()
    backup.write_bytes(b"foreign-backup")
    path = owner.media_upload_journal_dir / "pending.json"
    owner.write_media_upload_journal(path, journal)
    with pytest.raises(RuntimeError, match="backup"):
        owner.recover_media_upload_journal(path)
    assert backup.read_bytes() == b"foreign-backup" and path.exists()
    assert target.read_bytes() == b"uploaded" if installed else not target.exists()
    assert owner.manual_uploads() == {"extension": {"keep": True}}


@pytest.mark.parametrize(
    "source",
    [
        "def build_runtime():\n return monitor.install_uploaded_media",
        "def build_runtime():\n alias = monitor\n return alias.manual_uploads",
        'def build_runtime():\n return getattr(monitor, "recover_interrupted_media_uploads")',
        'from operator import attrgetter\ndef build_runtime():\n return attrgetter("monitor.install_uploaded_media")',
        "class ModernMonitor:\n def install_uploaded_media(self, target, temporary, filename):\n  return None",
        "class ModernMonitor:\n manual_uploads = lambda self: {}",
        "def build_runtime():\n return monitor.media_target_thread_lock",
        "def build_runtime():\n return monitor.media_lock_dir",
    ],
)
def test_gate_rejects_legacy_upload_rules_including_composition_and_lock_escape(tmp_path, source):
    import runpy

    root = Path(__file__).resolve().parents[1]
    gate = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    path = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    path.parent.mkdir(parents=True)
    path.write_text(source)
    violations = gate["find_violations"](path, tmp_path)
    assert any("upload" in value for value in violations), violations


def test_gate_protects_fixed_facades_from_becoming_policy_owners(tmp_path):
    import runpy

    root = Path(__file__).resolve().parents[1]
    gate = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    inspect_owner = gate["upload_installation_ownership_violations"]
    assert inspect_owner(root) == []
    original = (root / "ab_bangumi_monitor.py").read_text()
    assert "return self.upload_installation.manual_uploads()" in original
    replacement = original.replace(
        "return self.upload_installation.manual_uploads()", 'return self.cache.get_any("manual_uploads", "files")'
    )
    (tmp_path / "ab_bangumi_monitor.py").write_text(replacement)
    assert any("duplicate upload installation owner" in value for value in inspect_owner(tmp_path))


def test_independent_processes_install_and_record_without_loading_old_core(tmp_path):
    import os
    import subprocess
    import sys

    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.engine.dispose()

    root = Path(__file__).resolve().parents[1]
    program = """
import sys,time
from pathlib import Path
from ab_monitor.repositories.state import StateRepository
from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.uploads.installation import UploadInstallationService
source=Path(sys.argv[1]).resolve();directory=Path(sys.argv[2]).resolve();name=sys.argv[3]
assert Path(sys.modules['ab_monitor.uploads.installation'].__file__).resolve()==source/'backend/ab_monitor/uploads/installation.py'
assert Path(sys.modules['ab_monitor.integrations.legacy'].__file__).resolve()==source/'backend/ab_monitor/integrations/legacy.py'
repository=StateRepository(directory/'state.db');repository.initialize()
owner=UploadInstallationService(cache=SqliteCacheAdapter(repository),root=lambda:directory)
(directory/('ready-'+name)).touch()
deadline=time.monotonic()+10
while not all((directory/('ready-'+v)).exists() for v in ['a','b']):
 assert time.monotonic()<deadline
 time.sleep(.01)
for index in range(40):
 owner.record_manual_upload(directory/(name+str(index)+'.mkv'),index,name+'.mkv')
temporary=directory/('.'+name+'.part');data=name.encode()*1024;temporary.write_bytes(data)
owner.install_uploaded_media(directory/'shared.mkv',temporary,'shared.mkv')
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
repository.engine.dispose()
"""
    env = {**os.environ, "PYTHONPATH": str(root / "backend")}
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", program, str(root), str(tmp_path), name],
            cwd=tmp_path,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for name in ["a", "b"]
    ]
    try:
        results = []
        for process in processes:
            out, error = process.communicate(timeout=20)
            results.append((process.returncode, out, error))
        assert all(code == 0 for code, _, _ in results), results
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
    repository = StateRepository(tmp_path / "state.db")
    try:
        value = repository.get_cache_entry("manual_uploads", "files")["value"]
        assert len(value) == 81
        for name in ["a", "b"]:
            for index in range(40):
                assert value[str(tmp_path / (name + str(index) + ".mkv"))]["size"] == index
        assert (tmp_path / "shared.mkv").read_bytes() in [b"a" * 1024, b"b" * 1024]
        assert value[str(tmp_path / "shared.mkv")]["size"] == 1024
        assert not list(tmp_path.glob(".*.abupl-backup-*")) and not list(tmp_path.glob(".ab-upload-journals/*.json"))
        assert not (tmp_path / ".a.part").exists() and not (tmp_path / ".b.part").exists()
    finally:
        repository.engine.dispose()


@pytest.mark.parametrize("outcome", ["success", "error"])
@pytest.mark.parametrize("interruption", ["cancel", "reclaim"])
def test_blocked_install_file_io_does_not_hold_job_store_or_continue_after_lost_execution(
    tmp_path, outcome, interruption
):
    import threading

    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.uploads.files import LocalUploadFiles
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / "media"
    root.mkdir()
    graph_for(runtime).settings.downloads_host = root
    jobs = jobs_for(runtime)
    identifier = jobs.submit(
        JobSubmission(job_type="upload_finalize", title="Upload", actor=JobActor(user_id="owner"), payload={})
    ).job["id"]
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered = threading.Event()
    release = threading.Event()
    errors = []
    observed = []
    original = root / "Show.mkv"
    original.write_bytes(b"original")
    temporary = root / ".upload.part"
    temporary.write_bytes(b"uploaded")

    class Files(LocalUploadFiles):
        def sync_file(self, path):
            entered.set()
            assert release.wait(5)
            if outcome == "error":
                raise OSError("late file error")
            super().sync_file(path)

    runtime.upload_installation.files = Files()

    def run():
        try:
            with external_execution(context.checkpoint, context.commit):
                runtime.upload_installation.install_uploaded_media(original, temporary, "Show.mkv")
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    query = threading.Thread(target=lambda: observed.append(jobs.get(identifier)))
    thread.start()
    try:
        assert entered.wait(3)
        query.start()
        query.join(1)
        assert not query.is_alive(), "file I/O held task-store lock"
        assert observed[0]["status"] == "running"
        if interruption == "reclaim":
            jobs.recover_after_restart(requeue=True)
            new = jobs.claim(identifier)
            assert new.ok and new.token != claim.token
        else:
            assert jobs.job_action({"job_id": identifier, "action": "cancel"}, JobActor(user_id="owner"))["ok"]
    finally:
        release.set()
        thread.join(5)
        if query.ident:
            query.join(2)
    try:
        assert not thread.is_alive() and len(errors) == 1 and isinstance(errors[0], InterruptedError), errors
        assert original.read_bytes() == b"original" and temporary.read_bytes() == b"uploaded"
        assert runtime.repository.get_cache_entry("manual_uploads", "files") is None
        assert not list(root.glob(".ab-upload-journals/*.json"))
    finally:
        runtime.close()


def test_install_refuses_to_replace_another_subscriptions_bound_upload(tmp_path):
    from ab_monitor.uploads.ownership import UploadBinding

    target = tmp_path / "video.mkv"
    first = tmp_path / ".first.part"
    second = tmp_path / ".second.part"
    first.write_bytes(b"original")
    second.write_bytes(b"replacement")
    cache = ManualCache()
    owner = old_or_new(tmp_path, cache)
    owner.install_uploaded_media(target, first, "video.mkv", binding=UploadBinding(7, 1, "tv"))
    with pytest.raises(ValueError, match="其他订阅"):
        owner.install_uploaded_media(target, second, "video.mkv", binding=UploadBinding(8, 1, "tv"))
    assert target.read_bytes() == b"original" and second.read_bytes() == b"replacement"
    assert cache.value[str(target)]["binding"]["subscription_id"] == 7


def test_upload_record_does_not_transfer_binding_to_concurrent_same_size_file(tmp_path, monkeypatch):
    from ab_monitor.uploads.ownership import UploadBinding, verified_upload_binding

    target = tmp_path / "video.mkv"
    stage = tmp_path / ".original.part"
    stage.write_bytes(b"original")
    cache = ManualCache()
    owner = old_or_new(tmp_path, cache)
    write = owner.record_manual_upload

    def replace_before_record(*args, **kwargs):
        target.rename(target.with_suffix(".old"))
        target.write_bytes(b"external")
        write(*args, **kwargs)

    monkeypatch.setattr(owner, "record_manual_upload", replace_before_record)
    with pytest.raises(RuntimeError, match="target changed"):
        owner.install_uploaded_media(target, stage, "video.mkv", binding=UploadBinding(7, 1, "tv"))
    assert target.read_bytes() == b"external"
    assert list(owner.media_upload_journal_dir.glob("*.json"))
    record = cache.value[str(target)]
    assert verified_upload_binding(record, target) is None
    assert verified_upload_binding(record, target.with_suffix(".old")) == UploadBinding(7, 1, "tv")


def test_periodic_upload_recovery_skips_busy_target_and_cycles_to_it_later(tmp_path, monkeypatch):
    import threading

    owner = old_or_new(tmp_path, ManualCache())
    publish = owner.files.publish_exclusive
    planned = {}

    def fail_backup(source, destination):
        if source in planned:
            raise OSError("temporary NAS failure")
        return publish(source, destination)

    monkeypatch.setattr(owner.files, "publish_exclusive", fail_backup)
    for index in range(2):
        target = tmp_path / f"media-{index}.mkv"
        staged = tmp_path / f".staged-{index}.part"
        target.write_bytes(b"old")
        planned[target] = f"new-{index}".encode()
        staged.write_bytes(planned[target])
        with pytest.raises(OSError, match="temporary NAS failure"):
            owner.install_uploaded_media(target, staged, target.name)

    journals = sorted(owner.media_upload_journal_dir.glob("*.json"))
    first, second = (Path(owner.files.read_journal(path)["target"]) for path in journals)
    monkeypatch.setattr(owner.files, "publish_exclusive", publish)
    acquired, release = threading.Event(), threading.Event()

    def hold():
        with owner.media_target_lock(first):
            acquired.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert acquired.wait(1)
        cursor, recovered = owner.retry_interrupted_upload("")
        assert cursor == journals[0].name and not recovered
        assert first.read_bytes() == b"old"
        cursor, recovered = owner.retry_interrupted_upload(cursor)
        assert cursor == journals[1].name and recovered
        assert second.read_bytes() == planned[second]
    finally:
        release.set()
        holder.join(1)

    cursor, recovered = owner.retry_interrupted_upload(cursor)
    assert cursor == journals[0].name and recovered
    assert first.read_bytes() == planned[first]
    assert owner.retry_interrupted_upload(cursor) == ("", False)


def _prepared_journal_for_test(owner, target, stage):
    return {
        "version": 1,
        "target": str(target),
        "temporary": str(stage),
        "backup": str(target.with_name(f".{target.name}.abupl-backup-fixture")),
        "had_target": target.exists(),
        "original_identity": list(owner.media_file_identity(target)) if target.exists() else None,
        "temporary_identity": list(owner.media_file_identity(stage)),
        "publication_tasks": {},
        "record": {"size": stage.stat().st_size, "filename": target.name},
    }


@pytest.mark.parametrize("entry", ["startup", "periodic", "wrong_key", "install", "explicit"])
def test_recovery_does_not_replay_a_journal_retargeted_to_another_file(tmp_path, monkeypatch, entry):
    root = tmp_path.resolve()
    owner = old_or_new(root, ManualCache())
    previous_records = owner.manual_uploads()
    target, foreign = (root / name for name in ("first.mkv", "second.mkv"))
    stage, foreign_stage = (root / name for name in (".first.part", ".second.part"))
    target.write_bytes(b"first-original")
    foreign.write_bytes(b"other-original")
    stage.write_bytes(b"first-stage")
    foreign_stage.write_bytes(b"other-stage")
    journal = owner._journal_for_target(root, target)
    first = _prepared_journal_for_test(owner, target, stage)
    second = _prepared_journal_for_test(owner, foreign, foreign_stage)
    owner.write_media_upload_journal(journal, first)
    read = owner.files.read_journal
    reads = 0

    def retarget(path):
        nonlocal reads
        reads += 1
        return second if reads > 1 or entry in {"install", "wrong_key"} else read(path)

    monkeypatch.setattr(owner.files, "read_journal", retarget)
    if entry in {"startup", "wrong_key"}:
        assert owner.recover_interrupted_media_uploads() == 0
    elif entry == "periodic":
        assert owner.retry_interrupted_upload("") == (journal.name, False)
    elif entry == "explicit":
        with pytest.raises(ValueError, match="target"):
            owner.recover_media_upload_journal(journal)
    else:
        new_stage = root / ".new.part"
        new_stage.write_bytes(b"another upload")
        with pytest.raises(ValueError, match="target"):
            owner.install_uploaded_media(target, new_stage, target.name)

    assert foreign.read_bytes() == b"other-original"
    assert target.read_bytes() == b"first-original"
    assert foreign_stage.read_bytes() == b"other-stage"
    assert stage.read_bytes() == b"first-stage"
    assert journal.exists()
    assert owner.manual_uploads() == previous_records


def test_recovery_preserves_the_media_when_temporary_path_equals_the_target(tmp_path):
    root = tmp_path.resolve()
    owner = old_or_new(root, ManualCache())
    previous_records = owner.manual_uploads()
    target = root / "media.mkv"
    target.write_bytes(b"keep the published media")
    journal = owner._journal_for_target(root, target)
    owner.write_media_upload_journal(journal, _prepared_journal_for_test(owner, target, target))

    with pytest.raises(ValueError, match="distinct"):
        owner.recover_media_upload_journal(journal)
    assert target.read_bytes() == b"keep the published media"
    assert journal.exists()
    assert owner.manual_uploads() == previous_records


@pytest.mark.parametrize("unverified", ["temporary", "backup"])
def test_recovery_preserves_existing_artifacts_without_recorded_identity(tmp_path, unverified):
    root = tmp_path.resolve()
    owner = old_or_new(root, ManualCache())
    target, stage = root / "media.mkv", root / ".stage.part"
    target.write_bytes(b"original")
    stage.write_bytes(b"uploaded")
    journal = owner._journal_for_target(root, target)
    record = _prepared_journal_for_test(owner, target, stage)
    backup = Path(record["backup"])
    target.replace(backup)
    key = "temporary_identity" if unverified == "temporary" else "original_identity"
    record.pop(key)
    owner.write_media_upload_journal(journal, record)

    with pytest.raises(RuntimeError, match=unverified):
        owner.recover_media_upload_journal(journal)
    assert not target.exists()
    assert journal.exists()
    assert backup.read_bytes() == b"original"
    assert stage.read_bytes() == b"uploaded"


def test_resumed_publication_replays_the_same_record_it_validated(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    owner = old_or_new(root, ManualCache())
    target, other = root / "media.mkv", root / "foreign.mkv"
    stage, foreign_stage = root / ".stage.part", root / ".foreign.part"
    stage.write_bytes(b"intended")
    foreign_stage.write_bytes(b"foreign")
    record = _prepared_journal_for_test(owner, target, stage)
    other_record = _prepared_journal_for_test(owner, other, foreign_stage)
    journal = owner._journal_for_target(root, target)
    owner.write_media_upload_journal(journal, record)
    reads = 0

    def changing_record(path):
        nonlocal reads
        reads += 1
        return record if reads == 1 else other_record

    monkeypatch.setattr(owner.files, "read_journal", changing_record)
    assert owner.recover_prepared_publication(record)
    assert reads == 1
    assert target.read_bytes() == b"intended"
    assert not other.exists()
    assert foreign_stage.read_bytes() == b"foreign"


@pytest.mark.parametrize(("phase", "changed"), [
    ("install", "temporary"), ("install", "target"),
    ("replay", "temporary"), ("replay", "target"), ("restore", "backup"),
])
def test_upload_publication_rechecks_file_identity_after_qb_confirmation(tmp_path, phase, changed):
    root = tmp_path.resolve()
    owner = old_or_new(root, ManualCache())
    target, stage = root / "media.mkv", root / ".stage.part"
    target.write_bytes(b"original")
    stage.write_bytes(b"uploaded")
    record = _prepared_journal_for_test(owner, target, stage)
    backup = Path(record["backup"])
    journal = owner._journal_for_target(root, target)
    if phase == "restore":
        target.replace(backup)
        stage.unlink()
    monitored = {"temporary": stage, "target": target, "backup": backup}
    tasks = {"a" * 40: {}}

    def change(_tasks):
        replacement = root / ".external.part"
        replacement.write_bytes(b"external")
        replacement.replace(monitored[changed])

    owner._verify_publication_tasks = change
    with pytest.raises(RuntimeError, match=f"{changed}.*changed"):
        if phase == "install":
            owner.install_uploaded_media(target, stage, target.name, publication_tasks=tasks)
        else:
            record["publication_tasks"] = tasks
            owner.write_media_upload_journal(journal, record)
            owner.recover_media_upload_journal(journal)
    assert monitored[changed].read_bytes() == b"external"
    if phase == "restore":
        assert not target.exists()
    else:
        assert not backup.exists()
        assert target.read_bytes() == (b"external" if changed == "target" else b"original")
        assert stage.read_bytes() == (b"external" if changed == "temporary" else b"uploaded")


def test_publication_does_not_delete_backup_replaced_while_recording_upload(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    owner = old_or_new(root, ManualCache())
    target, stage = root / "media.mkv", root / ".stage.part"
    target.write_bytes(b"original")
    stage.write_bytes(b"uploaded")
    replay = owner.replay_media_upload_record

    def replace_then_record(journal, path):
        other = root / ".external.part"
        other.write_bytes(b"external")
        other.replace(Path(journal["backup"]))
        replay(journal, path)

    monkeypatch.setattr(owner, "replay_media_upload_record", replace_then_record)
    with pytest.raises(RuntimeError, match=r"backup.*changed"):
        owner.install_uploaded_media(target, stage, target.name)

    backup, = root.glob(".media.mkv.abupl-backup-*")
    assert backup.read_bytes() == b"external"
    assert target.read_bytes() == b"uploaded"
    assert list(owner.media_upload_journal_dir.glob("*.json"))


def test_upload_does_not_record_unrelated_file_inserted_right_after_publication(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    owner = old_or_new(root, ManualCache())
    target, stage = root / "media.mkv", root / ".stage.part"
    target.write_bytes(b"original")
    stage.write_bytes(b"uploaded")
    before = owner.manual_uploads()
    sync = owner.files.sync_directory

    def sync_after_swap(path):
        if target.exists() and target.read_bytes() == b"uploaded":
            replace = root / ".external.part"
            replace.write_bytes(b"external")
            replace.replace(target)
        sync(path)

    monkeypatch.setattr(owner.files, "sync_directory", sync_after_swap)
    with pytest.raises(RuntimeError, match=r"target.*changed"):
        owner.install_uploaded_media(target, stage, target.name)
    assert target.read_bytes() == b"external"
    assert owner.manual_uploads() == before
    backup, = root.glob(".media.mkv.abupl-backup-*")
    assert backup.read_bytes() == b"original"
    assert list(owner.media_upload_journal_dir.glob("*.json"))
