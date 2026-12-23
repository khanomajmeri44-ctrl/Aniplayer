"""Tests for the admin-configurable server port feature."""

from __future__ import annotations

from pathlib import Path

from ab_monitor.services.server_port import (
    configured_port,
    port_bindable,
    read_persisted_port_from_db,
    save_port,
)


class FakeSettings:
    def __init__(self) -> None:
        self.services: dict = {}

    def private_payload(self) -> dict:
        return {"services": dict(self.services)}

    def patch_services(self, values: dict) -> None:
        self.services.update(values)


class FakeMonitor:
    app_settings = FakeSettings()


class Runtime:
    configuration = FakeMonitor.app_settings
    repository = object()


def test_configured_port_roundtrip_and_validation(tmp_path: Path) -> None:
    runtime = Runtime()
    assert configured_port(runtime) is None
    save_port(runtime, 9001)
    assert configured_port(runtime) == 9001
    save_port(runtime, 70000)  # out of range values are ignored on read
    assert configured_port(runtime) is None
    # monitor settings object is shared between instances
    assert FakeMonitor.app_settings.services["server_port"] == 70000


def test_port_bindable_rejects_taken_port() -> None:
    import socket

    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # 通配地址占位: 探针与 uvicorn 一样带 SO_REUSEADDR, BSD 系(Mac)在
    # "具体地址已监听"时仍允许通配重绑, 只有通配对通配才会像 Linux 一样
    # 被 EADDRINUSE 拒绝——用通配对通配保证两平台语义一致。
    blocker.bind(("0.0.0.0", 0))
    blocker.listen(1)
    taken = blocker.getsockname()[1]
    try:
        ok, _reason = port_bindable(taken)
        assert not ok
    finally:
        blocker.close()
    # A fresh high port binds fine (loop until we find one free).
    free = None
    for candidate in range(20000, 20100):
        ok, _ = port_bindable(candidate)
        if ok:
            free = candidate
            break
    assert free is not None


def test_read_persisted_port_from_db(tmp_path: Path) -> None:
    from ab_monitor.repositories.state import StateRepository

    db = tmp_path / "state.db"
    state = StateRepository(db)
    state.initialize()
    assert read_persisted_port_from_db(db) is None
    # patch_services lives on the settings store; emulate its persisted shape.
    import json

    row = None
    with state.session() as db_session:
        from ab_monitor.repositories.models import AppSettingsRecord

        row = db_session.get(AppSettingsRecord, 1)
    value = json.loads(row.value_json) if row else {}
    services = value.get("services") or {}
    services["server_port"] = 9443
    value["services"] = services
    state.save_settings(value)
    assert read_persisted_port_from_db(db) == 9443
    # Missing database must degrade to None, never raise.
    assert read_persisted_port_from_db(tmp_path / "missing.db") is None


def test_real_settings_store_port_roundtrip(tmp_path: Path) -> None:
    """Regression for the merge-whitelist bug: AppSettingsStore.merge() drops
    services keys absent from default_data(), so save_port() persisted to
    SQLite while configured_port() read back None forever. Fake stores in the
    tests above can not catch this - only the real store can."""
    from types import SimpleNamespace

    from ab_monitor.repositories.state import StateRepository
    from legacy_test_support import load_legacy_module, sqlite_settings_store

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    legacy = load_legacy_module(Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    store = sqlite_settings_store(legacy, repository, tmp_path / "settings.json")
    runtime = SimpleNamespace(configuration=store, repository=object())

    assert configured_port(runtime) is None
    save_port(runtime, 9002)
    assert configured_port(runtime) == 9002
    repository.engine.dispose()
