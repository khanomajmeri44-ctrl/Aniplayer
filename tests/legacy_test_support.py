"""Explicit standalone-core test fixtures; modern assembly never imports this."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from ab_monitor.configuration.sqlite import SqliteSettingsStore


def load_legacy_module(path: Path) -> ModuleType:
    name = 'ab_monitor_legacy_core'
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'cannot load standalone test module: {path}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def sqlite_settings_store(legacy, repository, legacy_path):
    del legacy
    return SqliteSettingsStore(repository, legacy_path, lock_path=repository.path.with_name('settings.lock'))
