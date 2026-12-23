from __future__ import annotations

import contextlib
import copy
import json
import threading
from pathlib import Path
from typing import Any

from ..persistence.locks import ProcessFileRLock
from ..services.qb_queue_policy import DEPRECATED_FIELDS
from .ports import ConfigurationRepository, ConfigurationSecrets
from .push import merge_push_config
from .secrets import FileSecretStore
from .service import AppSettingsStore, rotate_pikpak_window
from .storage import SqliteConfigurationStorage


class DeferredSecrets:
    """Validate the whole update before changing the separate credential file."""
    def __init__(self, source: ConfigurationSecrets) -> None:
        self.source = source
        self.original_exists = source.exists()
        self.original = source.read() if self.original_exists else ''
        self.pending: str | None = None
        self.changed = False

    def exists(self) -> bool:
        return self.pending is not None if self.changed else self.original_exists

    def read(self) -> str:
        return (self.pending or '') if self.changed else self.original

    def write(self, value: str) -> None:
        self.pending = value
        self.changed = True

    def delete(self) -> None:
        self.pending = None
        self.changed = True

    def migrate(self, value: dict[str, Any]) -> None:
        self.source.migrate(value)

    def apply(self) -> None:
        if self.changed:
            if self.pending is None:
                self.source.delete()
            else:
                self.source.write(self.pending)

    def rollback(self) -> None:
        if self.changed:
            if self.original_exists:
                self.source.write(self.original)
            else:
                self.source.delete()


class SqliteSettingsStore(AppSettingsStore):
    def __init__(self, repository: ConfigurationRepository, legacy_path: Path, *, lock_path: Path,
                 secret_store: ConfigurationSecrets | None = None) -> None:
        self.path = legacy_path
        self.repository = repository
        self.storage = SqliteConfigurationStorage(repository)
        self.secret_store = secret_store if secret_store is not None else FileSecretStore(legacy_path)
        self.process_lock = ProcessFileRLock(lock_path)
        self.lock = threading.Lock()
        self.data = self.default_data()
        with self.process_lock:
            value = self.storage.read()
            if value is None and legacy_path.exists():
                try:
                    value = json.loads(legacy_path.read_text(encoding='utf-8'))
                except Exception:
                    value = None
            if isinstance(value, dict):
                with contextlib.suppress(Exception):
                    self.secret_store.migrate(value)
                self.storage.write(value)
                self.merge(value)
            if self.storage.read() is None:
                self.storage.write(self.data)

    def load(self) -> None:
        return None

    def save(self) -> None:
        with self.process_lock:
            deferred = self.secret_store if isinstance(self.secret_store, DeferredSecrets) else None
            try:
                if deferred is not None:
                    deferred.apply()
                self.storage.write(self.data)
            except BaseException:
                if deferred is not None:
                    deferred.rollback()
                raise

    def _adopt(self, value: dict[str, Any]) -> None:
        with self.lock:
            self.data = self.default_data()
            self.merge(value)

    def select_subtitle_font_family(self, family: str) -> None:
        with self.process_lock:
            value = self.storage.read() or self.default_data()
            value.setdefault("subtitles", {})["font_family"] = family
            self.storage.write(value)
            self._adopt(value)

    def patch_services(self, values: dict[str, Any]) -> None:
        values = {key: value for key, value in values.items() if key not in DEPRECATED_FIELDS}
        if not values:
            return
        with self.process_lock:
            value = self.storage.read() or self.default_data()
            services = value.setdefault("services", {})
            rotate_pikpak_window(services, values)
            services.update(values)
            self.storage.write(value)
            self._adopt(value)

    def patch_push(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self.process_lock:
            value = self.storage.read() or self.default_data()
            current = merge_push_config(value.get('push'), patch)
            value['push'] = current
            self.storage.write(value)
            self._adopt(value)
        return copy.deepcopy(current)

    def refresh(self) -> None:
        with self.process_lock:
            value = self.storage.read()
            if isinstance(value, dict):
                self._adopt(value)

    def private_payload(self) -> dict[str, Any]:
        with self.process_lock:
            self.refresh()
            return copy.deepcopy(self.data)

    def update_from_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.process_lock:
            self.refresh()
            secrets = self.secret_store
            self.secret_store = DeferredSecrets(secrets)
            try:
                return super().update_from_payload(payload)
            except BaseException:
                self.refresh()
                raise
            finally:
                self.secret_store = secrets
