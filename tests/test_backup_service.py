import json
import os
import sqlite3
import time
from pathlib import Path

import pytest
from ab_monitor.backup.service import BackupService, BackupServiceError
from ab_monitor.backup.vault import MAGIC, BackupVaultError, encrypt_bundle
from ab_monitor.configuration.sqlite import SqliteSettingsStore
from ab_monitor.repositories.models import (
    InviteCode,
    MediaFile,
    MediaItem,
    MediaRoot,
    MetaEntry,
    UserPreference,
    UserRecord,
)
from ab_monitor.repositories.state import StateRepository

PASSWORD = "synthetic-export-password"
NOW = time.time()


def _make_service(root: Path) -> BackupService:
    return BackupService(
        state_db=root / "data" / "state.db",
        secrets_dir=root / "secrets",
        backups_dir=root / "data" / "backups",
    )


def _seed(root: Path) -> StateRepository:
    root.mkdir(parents=True, exist_ok=True)
    (root / "secrets").mkdir(exist_ok=True)
    (root / "secrets" / "openlist-admin-password").write_text("synthetic-openlist-pass")
    repo = StateRepository(root / "data" / "state.db")
    repo.initialize()
    with repo.session() as db, db.begin():
        db.merge(MetaEntry(key="session_secret", value="synthetic-session-secret"))
        db.merge(UserRecord(
            id="u-1", username="owner", role="admin", password_hash="pbkdf2_sha256$260000$abc$def",
            permissions_json='["admin"]', created_at="2026-01-01", session_epoch=3,
        ))
        db.merge(UserRecord(
            id="u-2", username="friend", role="user", password_hash="pbkdf2_sha256$260000$xyz$uvw",
        ))
        db.merge(UserPreference(user_id="u-2", value_json='{"watch_progress":{}}', updated_at=NOW))
        root_row = MediaRoot(
            id=1, name="主媒体目录", host_path="/mnt/media", is_primary=True,
            created_at=NOW, updated_at=NOW,
        )
        db.merge(root_row)
        db.merge(MediaItem(
            id=7, root_id=1, library_key="media-7", relative_path="Show [1080p]",
            folder_name="Show [1080p]", title="测试番剧", first_seen_at=NOW, last_seen_at=NOW,
            created_at=NOW, updated_at=NOW, scrape_state="matched",
        ))
        db.merge(MediaFile(
            id=99, item_id=7, relative_path="Show [1080p]/01.mkv", filename="01.mkv",
            fingerprint="fp-1", episode=1.0, first_seen_at=NOW, last_seen_at=NOW,
            created_at=NOW, updated_at=NOW,
        ))
        db.merge(InviteCode(code="INV001", created_by="u-1", created_at=NOW))
    store = SqliteSettingsStore(repo, root / "app-settings.json", lock_path=root / "settings.lock")
    store.patch_services({
        "qb_url": "http://qb:8080",
        "qb_password": "synthetic-qb-secret",
        "quark_webdav_password": "synthetic-webdav-secret",
    })
    return repo


def _table_rows(path: Path, table: str) -> list[dict[str, object]]:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in db.execute(f"SELECT * FROM {table}")]
    finally:
        db.close()


def test_export_import_round_trip_to_fresh_deployment(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    _seed(source_root)
    service = _make_service(source_root)
    filename, blob = service.export_bundle(PASSWORD)
    assert filename.endswith(".anipbk")
    assert blob[: len(MAGIC)] == MAGIC

    # 全新部署:独立目录、空状态, 只有初始化后的空库。
    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh_repo = StateRepository(fresh_root / "data" / "state.db")
    fresh_repo.initialize()
    fresh_service = _make_service(fresh_root)

    summary = fresh_service.inspect_bundle(blob, PASSWORD)
    assert summary["ok"] is True
    assert summary["tables"]["users"] == 2
    assert summary["tables"]["media_items"] == 1
    assert summary["secret_files"] == ["openlist-admin-password"]

    result = fresh_service.import_bundle(blob, PASSWORD)
    assert result["restart_required"] is True
    assert result["safety_backup"] and Path(str(result["safety_backup"])).exists()

    source_db, fresh_db = source_root / "data" / "state.db", fresh_root / "data" / "state.db"
    assert _table_rows(fresh_db, "users") == _table_rows(source_db, "users")
    assert _table_rows(fresh_db, "media_files") == _table_rows(source_db, "media_files")
    assert _table_rows(fresh_db, "meta_entries") == _table_rows(source_db, "meta_entries")
    fresh_settings = json.loads(_table_rows(fresh_db, "app_settings")[0]["value_json"])
    source_settings = json.loads(_table_rows(source_db, "app_settings")[0]["value_json"])
    assert fresh_settings == source_settings
    assert fresh_settings["services"]["qb_password"] == "synthetic-qb-secret"
    assert (fresh_root / "secrets" / "openlist-admin-password").read_text() == "synthetic-openlist-pass"
    assert os.stat(fresh_root / "secrets" / "openlist-admin-password").st_mode & 0o777 == 0o600

    # 导入后的库可以被正常仓储重新打开并跑增量迁移(模拟服务重启)。
    reopened = StateRepository(fresh_db)
    reopened.initialize()
    assert len(_table_rows(fresh_db, "users")) == 2
    reopened.engine.dispose()


def test_import_with_wrong_password_leaves_current_state_untouched(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    _seed(source_root)
    _, blob = _make_service(source_root).export_bundle(PASSWORD)

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh_repo = StateRepository(fresh_root / "data" / "state.db")
    fresh_repo.initialize()
    before = _table_rows(fresh_root / "data" / "state.db", "users")
    fresh_service = _make_service(fresh_root)
    with pytest.raises(BackupVaultError):
        fresh_service.import_bundle(blob, "wrong-password-123")
    assert _table_rows(fresh_root / "data" / "state.db", "users") == before
    assert not (fresh_root / "secrets" / "openlist-admin-password").exists()


def test_import_rejects_foreign_encrypted_payload(tmp_path: Path) -> None:
    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    StateRepository(fresh_root / "data" / "state.db").initialize()
    blob = encrypt_bundle(b"junk", "password-1234", header={"format": "something-else", "version": 9})
    with pytest.raises(BackupServiceError) as exc:
        _make_service(fresh_root).import_bundle(blob, "password-1234")
    assert "不是 AniPlayer 全量备份" in str(exc.value)


def test_import_rejects_snapshot_missing_core_tables(tmp_path: Path) -> None:
    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh_repo = StateRepository(fresh_root / "data" / "state.db")
    fresh_repo.initialize()
    # 构造一个有效 SQLite 但缺 users 表的“状态库”。
    bad = sqlite3.connect(":memory:")
    bad.execute("CREATE TABLE app_settings (id INTEGER PRIMARY KEY, value_json TEXT, updated_at REAL)")
    bad.commit()
    payload = bad.serialize()
    bad.close()
    inner = json.dumps({"format": "aniplayer-backup-inner", "inner_version": 1, "secrets": {}}).encode()
    blob = encrypt_bundle(inner + b"\n" + bytes(payload), "password-1234",
                          header={"format": "aniplayer-backup", "version": 1})
    with pytest.raises(BackupServiceError) as exc:
        _make_service(fresh_root).import_bundle(blob, "password-1234")
    assert "核心数据表" in str(exc.value)
    # 拒绝后现有状态保持原样, 也没有留下 staging 目录。
    assert _table_rows(fresh_root / "data" / "state.db", "users") == []
    leftovers = list((fresh_root / "data" / "backups").glob(".import-staging-*"))
    assert leftovers == []


def test_export_requires_state_database(tmp_path: Path) -> None:
    empty_root = tmp_path / "empty"
    empty_root.mkdir()
    with pytest.raises(BackupServiceError):
        _make_service(empty_root).export_bundle(PASSWORD)


def test_inspect_bundle_cleans_up_decrypted_staging_directory(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    _seed(source_root)
    _, blob = _make_service(source_root).export_bundle(PASSWORD)

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    StateRepository(fresh_root / "data" / "state.db").initialize()
    fresh_service = _make_service(fresh_root)

    summary = fresh_service.inspect_bundle(blob, PASSWORD)
    assert summary["ok"] is True
    leftovers = list((fresh_root / "data" / "backups").glob(".import-staging-*"))
    assert leftovers == []


def test_concurrent_import_and_inspect_same_second_do_not_cross_contaminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root_a = tmp_path / "source_a"
    _seed(root_a)
    (root_a / "secrets" / "openlist-admin-password").write_text("secret-A")
    _, blob_a = _make_service(root_a).export_bundle(PASSWORD)

    root_b = tmp_path / "source_b"
    repo_b = _seed(root_b)
    with repo_b.session() as db, db.begin():
        db.merge(UserRecord(
            id="u-b", username="from-b", role="user", password_hash="pbkdf2_sha256$260000$bbb$bbb",
        ))
    (root_b / "secrets" / "openlist-admin-password").write_text("secret-B")
    _, blob_b = _make_service(root_b).export_bundle(PASSWORD)

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    StateRepository(fresh_root / "data" / "state.db").initialize()
    fresh_service = _make_service(fresh_root)

    # Pin timestamp to same second to reproduce the old directory collision.
    monkeypatch.setattr("ab_monitor.backup.service._now_stamp", lambda: "20261214-120000")

    orig_backup = fresh_service._backup_current_state

    def interleave_inspect(*args, **kwargs):
        # Simulate concurrent inspect(B) running mid-import(A) in the same second.
        summary_b = fresh_service.inspect_bundle(blob_b, PASSWORD)
        assert summary_b["tables"]["users"] == 3
        return orig_backup(*args, **kwargs)

    monkeypatch.setattr(fresh_service, "_backup_current_state", interleave_inspect)
    result = fresh_service.import_bundle(blob_a, PASSWORD)
    assert result["ok"] is True

    # Imported DB and secrets must both come from A (2 users, secret-A), never mixed with B.
    users = _table_rows(fresh_root / "data" / "state.db", "users")
    assert len(users) == 2
    assert (fresh_root / "secrets" / "openlist-admin-password").read_text() == "secret-A"
    assert list((fresh_root / "data" / "backups").glob(".import-staging-*")) == []


def test_same_second_consecutive_imports_preserve_distinct_safety_backups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "source"
    _seed(source_root)
    _, blob = _make_service(source_root).export_bundle(PASSWORD)

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    StateRepository(fresh_root / "data" / "state.db").initialize()
    fresh_service = _make_service(fresh_root)

    monkeypatch.setattr("ab_monitor.backup.service._now_stamp", lambda: "20261214-120000")
    first = fresh_service.import_bundle(blob, PASSWORD)
    second = fresh_service.import_bundle(blob, PASSWORD)

    assert first["safety_backup"] and second["safety_backup"]
    assert first["safety_backup"] != second["safety_backup"]
    assert Path(str(first["safety_backup"])).exists()
    assert Path(str(second["safety_backup"])).exists()


def test_secret_commit_failure_rolls_back_db_and_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "source"
    _seed(source_root)
    (source_root / "secrets" / "openlist-admin-password").write_text("new-secret")
    _, blob = _make_service(source_root).export_bundle(PASSWORD)

    target_root = tmp_path / "target"
    target_root.mkdir()
    (target_root / "secrets").mkdir()
    (target_root / "secrets" / "openlist-admin-password").write_text("old-secret")
    target_repo = StateRepository(target_root / "data" / "state.db")
    target_repo.initialize()
    before_users = _table_rows(target_root / "data" / "state.db", "users")
    assert before_users == []

    service = _make_service(target_root)

    def fail_commit(_staged):
        raise OSError("simulated secret replace failure")

    monkeypatch.setattr(service, "_commit_secret_files", fail_commit)
    with pytest.raises(OSError, match="simulated secret replace failure"):
        service.import_bundle(blob, PASSWORD)

    # Both DB and secret file must be rolled back to pre-import state.
    assert _table_rows(target_root / "data" / "state.db", "users") == before_users
    assert (target_root / "secrets" / "openlist-admin-password").read_text() == "old-secret"
    assert list((target_root / "data" / "backups").glob(".import-staging-*")) == []


def test_failed_db_replace_preserves_live_wal_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "source"
    _seed(source_root)
    _, blob = _make_service(source_root).export_bundle(PASSWORD)

    target_root = tmp_path / "target"
    target_root.mkdir()
    target_db = target_root / "data" / "state.db"
    target_repo = StateRepository(target_db)
    target_repo.initialize()

    # Keep a live WAL connection open with an uncheckpointed write.
    wal_conn = sqlite3.connect(target_db)
    wal_conn.execute("PRAGMA journal_mode=WAL")
    wal_conn.execute("INSERT OR REPLACE INTO meta_entries (key, value) VALUES ('wal_marker', 'alive')")
    wal_conn.commit()
    wal_path = Path(f"{target_db}-wal")
    assert wal_path.exists()

    service = _make_service(target_root)
    def fail_db_replace():
        raise OSError("simulated replace failure")

    monkeypatch.setattr(service, "_finalize_state_swap", fail_db_replace)
    try:
        with pytest.raises(OSError, match="simulated replace failure"):
            service.import_bundle(blob, PASSWORD)
        assert wal_path.exists()
        # A fresh reader must still see the WAL-committed row with zero disk I/O error.
        rows = _table_rows(target_db, "meta_entries")
        assert any(r["key"] == "wal_marker" and r["value"] == "alive" for r in rows)
    finally:
        wal_conn.close()


def test_post_replace_chmod_failure_rolls_back_db_and_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "source"
    _seed(source_root)
    (source_root / "secrets" / "openlist-admin-password").write_text("new-secret")
    _, blob = _make_service(source_root).export_bundle(PASSWORD)

    target_root = tmp_path / "target"
    target_root.mkdir()
    (target_root / "secrets").mkdir()
    (target_root / "secrets" / "openlist-admin-password").write_text("old-secret")
    StateRepository(target_root / "data" / "state.db").initialize()
    before_users = _table_rows(target_root / "data" / "state.db", "users")

    service = _make_service(target_root)
    real_chmod = os.chmod
    failed_once = False

    def fail_chmod_once(path, mode):
        nonlocal failed_once
        if not failed_once and Path(path) == service.state_db:
            failed_once = True
            raise OSError("simulated chmod failure after os.replace")
        return real_chmod(path, mode)

    monkeypatch.setattr("ab_monitor.backup.service.os.chmod", fail_chmod_once)
    with pytest.raises(OSError, match="simulated chmod failure"):
        service.import_bundle(blob, PASSWORD)

    assert _table_rows(target_root / "data" / "state.db", "users") == before_users
    assert (target_root / "secrets" / "openlist-admin-password").read_text() == "old-secret"
    assert list((target_root / "data").glob(".state.db.restore-*")) == []


def test_secret_staging_failure_cleans_up_staged_db_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "source"
    _seed(source_root)
    _, blob = _make_service(source_root).export_bundle(PASSWORD)

    target_root = tmp_path / "target"
    target_root.mkdir()
    StateRepository(target_root / "data" / "state.db").initialize()
    service = _make_service(target_root)

    monkeypatch.setattr(service, "_stage_secret_files", lambda _payloads: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        service.import_bundle(blob, PASSWORD)

    assert list((target_root / "data").glob(".state.db.restore-*")) == []
    assert list((target_root / "data" / "backups").glob(".import-staging-*")) == []


def test_concurrent_export_and_import_produce_consistent_bundle(tmp_path: Path) -> None:
    import threading

    root = tmp_path / "live"
    _seed(root)
    (root / "secrets" / "openlist-admin-password").write_text("old-secret")
    service = _make_service(root)

    # Prepare a distinct bundle with 3 users and "new-secret"
    new_root = tmp_path / "new_src"
    new_repo = _seed(new_root)
    with new_repo.session() as db, db.begin():
        db.merge(UserRecord(
            id="u-3", username="third", role="user", password_hash="pbkdf2_sha256$260000$333$333",
        ))
    (new_root / "secrets" / "openlist-admin-password").write_text("new-secret")
    _, new_blob = _make_service(new_root).export_bundle(PASSWORD)

    export_started = threading.Event()
    orig_snapshot = service._snapshot_state

    def slow_snapshot() -> bytes:
        data = orig_snapshot()
        export_started.set()
        time.sleep(0.05)
        return data

    service._snapshot_state = slow_snapshot  # type: ignore[method-assign]
    exported: list[bytes] = []

    def do_export() -> None:
        _, blob = service.export_bundle(PASSWORD)
        exported.append(blob)

    t_export = threading.Thread(target=do_export)
    t_export.start()
    assert export_started.wait(2.0)
    # Import starts while export is between snapshot and reading secrets; must wait for lock.
    t_import = threading.Thread(target=service.import_bundle, args=(new_blob, PASSWORD))
    t_import.start()
    t_export.join(5.0)
    t_import.join(5.0)
    assert len(exported) == 1

    # Import the exported bundle into a blank instance and verify DB + secrets match the SAME state!
    verify_root = tmp_path / "verify"
    verify_root.mkdir()
    StateRepository(verify_root / "data" / "state.db").initialize()
    _make_service(verify_root).import_bundle(exported[0], PASSWORD)
    users_count = len(_table_rows(verify_root / "data" / "state.db", "users"))
    secret_val = (verify_root / "secrets" / "openlist-admin-password").read_text()
    assert (users_count, secret_val) in {(2, "old-secret"), (3, "new-secret")}


@pytest.mark.parametrize("phase", ["preview", "secret"])
def test_chmod_error_removes_owned_plaintext(tmp_path, monkeypatch, phase):
    _seed(tmp_path)
    service = _make_service(tmp_path)
    _, blob = service.export_bundle(PASSWORD)
    chmod = os.chmod

    def fail(path, mode):
        path = Path(path)
        if ((phase == "preview" and path.parent.name.startswith(".import-staging-") and path.name == "state.db")
                or (phase == "secret" and ".tmp-" in path.name)):
            raise PermissionError("synthetic chmod error")
        chmod(path, mode)

    monkeypatch.setattr(os, "chmod", fail)
    with pytest.raises(PermissionError, match="synthetic"):
        if phase == "preview":
            service.inspect_bundle(blob, PASSWORD)
        else:
            service.import_bundle(blob, PASSWORD)
    assert not list(service.backups_dir.glob(".import-staging-*"))
    assert not list(service.secrets_dir.glob(".*.tmp-*"))
    assert (service.secrets_dir / "openlist-admin-password").is_file()


@pytest.mark.parametrize("read_during", [True, False])
def test_restore_with_live_pool_and_concurrent_reader(tmp_path, monkeypatch, read_during):
    import contextlib
    from concurrent.futures import ThreadPoolExecutor

    repo = _seed(tmp_path)
    service = _make_service(tmp_path)
    repo.set_meta("value", "desired")
    _, blob = service.export_bundle(PASSWORD)
    repo.set_meta("value", "old")
    inode = service.state_db.stat().st_ino
    finalize = service._finalize_state_swap

    def read():
        with contextlib.closing(sqlite3.connect(service.state_db, timeout=0.1)) as db:
            assert db.execute("SELECT value FROM meta_entries WHERE key='value'").fetchone() == ("old",)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                db.execute("BEGIN IMMEDIATE")

    def during():
        if read_during:
            with ThreadPoolExecutor(1) as executor:
                executor.submit(read).result(timeout=5)
        finalize()

    monkeypatch.setattr(service, "_finalize_state_swap", during)
    assert service.import_bundle(blob, PASSWORD)["ok"]
    assert service.state_db.stat().st_ino == inode
    assert repo.get_meta("value") == "desired"
    repo.set_meta("value", "after")
    repo.engine.dispose()
    assert StateRepository(service.state_db).get_meta("value") == "after"


@pytest.mark.parametrize("committed", [False, True])
def test_restart_recovers_interrupted_restore(tmp_path, committed):
    import subprocess
    import sys

    repo = _seed(tmp_path)
    service = _make_service(tmp_path)
    secret = service.secrets_dir / "openlist-admin-password"
    secret.write_text("desired")
    repo.set_meta("value", "desired")
    (tmp_path / "bundle").write_bytes(service.export_bundle(PASSWORD)[1])
    repo.set_meta("value", "old")
    secret.write_text("old")
    script = """
import os,sys
from pathlib import Path
from test_backup_service import _make_service, PASSWORD
root = Path(sys.argv[1])
svc = _make_service(root)
publish, recover = svc._commit_secret_files, svc._recover_locked
def crash_before_commit(files):
    publish(files)
    os._exit(42)
def crash_after_commit():
    if svc._journal.exists():
        os._exit(42)
    return recover()
if sys.argv[2] == "True":
    svc._recover_locked = crash_after_commit
else:
    svc._commit_secret_files = crash_before_commit
svc.import_bundle((root / "bundle").read_bytes(), PASSWORD)
"""
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path), str(committed)], timeout=20,
                            env={**os.environ, "PYTHONPATH": os.pathsep.join([str(root / "tests"), str(root / "backend")])})
    assert result.returncode == 42
    assert service._journal.exists()
    service.recover_pending()
    expected = "desired" if committed else "old"
    assert repo.get_meta("value") == secret.read_text() == expected
    assert not service._journal.exists()
    assert not list(service.backups_dir.glob(".import-staging-*"))
    assert list(service.backups_dir.glob("import-*/state.db"))


@pytest.mark.parametrize(("manifest", "overrides"), [
    ({"nested/name": "YWJj"}, {}),
    ({"partial": "YWJj", "broken": "!"}, {}),
    ({"unsafe\x00name": "YWJj"}, {}),
    ({"wrong-type": 11}, {}),
    ([], {}),
    ({}, {"secret_files": ["missing"]}),
    ({}, {"state_bytes": 1}),
    ({}, {"state_bytes": "123"}),
    ({}, {"version": 2}),
])
def test_preview_and_import_reject_inconsistent_manifest_before_restoring(tmp_path, manifest, overrides):
    _seed(tmp_path)
    service = _make_service(tmp_path)
    state = service._snapshot_state()
    before = _table_rows(service.state_db, "users")
    prior = service._read_secret_files()
    header = {"format": "aniplayer-backup", "version": 1, "state_bytes": len(state), **overrides}
    inner = {"format": "aniplayer-backup-inner", "inner_version": 1, "secrets": manifest}
    blob = encrypt_bundle(json.dumps(inner).encode() + b"\n" + state, PASSWORD, header=header)
    for read in (service.inspect_bundle, service.import_bundle):
        with pytest.raises(BackupServiceError):
            read(blob, PASSWORD)
        assert not list(service.backups_dir.glob("*staging-*"))
        assert not list(service.backups_dir.glob("import-*"))
        assert _table_rows(service.state_db, "users") == before
        assert service._read_secret_files() == prior


def test_invalid_database_is_a_validation_failure_and_cleans_up(tmp_path):
    _seed(tmp_path)
    service = _make_service(tmp_path)
    inner = {"format": "aniplayer-backup-inner", "inner_version": 1, "secrets": {}}
    blob = encrypt_bundle(json.dumps(inner).encode() + b"\nnot a sqlite database", PASSWORD,
                          header={"format": "aniplayer-backup", "version": 1})
    for read in (service.inspect_bundle, service.import_bundle):
        with pytest.raises(BackupServiceError, match="数据库"):
            read(blob, PASSWORD)
        assert not list(service.backups_dir.glob("*staging-*"))
        assert not list(service.backups_dir.glob("import-*"))


def test_import_refuses_to_replace_link_in_secret_directory(tmp_path):
    _seed(tmp_path)
    service = _make_service(tmp_path)
    _, blob = service.export_bundle(PASSWORD)
    secret = service.secrets_dir / "openlist-admin-password"
    existing = tmp_path / "existing"
    secret.rename(existing)
    secret.symlink_to(existing)
    with pytest.raises(BackupServiceError):
        service.import_bundle(blob, PASSWORD)
    assert secret.is_symlink()
    assert existing.read_text() == "synthetic-openlist-pass"
    assert not list(service.backups_dir.glob("*staging-*"))
    assert not list(service.backups_dir.glob("import-*"))


def test_streaming_checks_size_and_trailer_before_publishing(tmp_path, monkeypatch):
    import gzip

    from ab_monitor.backup import vault

    _seed(tmp_path)
    service = _make_service(tmp_path)
    _, blob = service.export_bundle(PASSWORD)
    before = _table_rows(service.state_db, "users")
    header, payload = vault.decrypt_bundle(blob, PASSWORD)
    monkeypatch.setattr(vault, "_CHUNK_BYTES", 1024)
    monkeypatch.setattr(vault, "MAX_PAYLOAD_BYTES", len(payload))
    assert service.inspect_bundle(blob, PASSWORD)["tables"]["users"] == 2
    with monkeypatch.context() as limits:
        limits.setattr(vault, "MAX_PAYLOAD_BYTES", len(payload) - 1)
        with pytest.raises(BackupVaultError, match="过大"):
            service.import_bundle(blob, PASSWORD)
    truncated = gzip.compress(vault._pack_plaintext(header, payload))[:-3]
    monkeypatch.setattr(vault, "_decrypt_compressed", lambda *_: truncated)
    with pytest.raises(BackupVaultError):
        service.import_bundle(blob, PASSWORD)
    assert not list(service.backups_dir.glob("*staging-*"))
    assert not list(service.backups_dir.glob("import-*"))
    assert _table_rows(service.state_db, "users") == before
