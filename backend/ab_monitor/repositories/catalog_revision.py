"""Transaction-owned SQLite invalidation for the playback catalog dependencies.

All root/item/file columns and every franchise cache mutation participate.
Legacy or incompletely tracked databases retain the full content hash path.
"""
from __future__ import annotations

import re
import uuid

from sqlalchemy import Connection, Engine, text
from sqlalchemy.orm import Session

_TABLE = 'aniplayer_catalog_revision_v1'
_ROOT_TABLE = 'aniplayer_root_visibility_revision_v1'
_TRIGGER_PREFIX = 'aniplayer_catalog_revision_v1_'
_DEPENDENCIES = ('media_roots', 'media_items', 'media_files')


def _trigger_definitions() -> dict[str, str]:
    definitions = {}
    for table in (*_DEPENDENCIES, 'cache_entries'):
        for operation in ('INSERT', 'UPDATE', 'DELETE'):
            name = _TRIGGER_PREFIX + table + '_' + operation.lower()
            condition = ''
            timing = 'AFTER'
            if table == 'cache_entries':
                references = ('NEW', 'OLD') if operation == 'UPDATE' else (('OLD',) if operation == 'DELETE' else ('NEW',))
                condition = ' WHEN ' + ' OR '.join(reference + ".namespace = 'series_franchise'" for reference in references)
                if operation != 'DELETE':
                    # REPLACE deletes conflicting rows without DELETE triggers
                    # for legacy writers with recursive_triggers disabled. Inspect
                    # the target primary key before that implicit deletion.
                    timing = 'BEFORE'
                    condition += " OR EXISTS (SELECT 1 FROM cache_entries WHERE id=NEW.id AND namespace='series_franchise')"
            definitions[name] = (f'CREATE TRIGGER IF NOT EXISTS "{name}" {timing} {operation} ON "{table}"'
                                 + condition + f' BEGIN UPDATE "{_TABLE}" SET generation = generation + 1 WHERE singleton = 1; END')
    return definitions


_DEFINITIONS = _trigger_definitions()
_ROOT_PATH_POLICY_FIELDS = (
    'id', 'enabled', 'is_primary', 'host_path', 'downloader_path', 'mount_type',
    'smb_server', 'smb_share', 'smb_vers',
)
_ROOT_CHANGE = ' OR '.join(f'NEW.{field} IS NOT OLD.{field}' for field in _ROOT_PATH_POLICY_FIELDS)
_ROOT_DEFINITIONS = {
    f'{_ROOT_TABLE}_{operation.lower()}': (
        f'CREATE TRIGGER IF NOT EXISTS "{_ROOT_TABLE}_{operation.lower()}" AFTER {operation} ON media_roots'
        + (f' WHEN {_ROOT_CHANGE}' if operation == 'UPDATE' else '')
        + f' BEGIN UPDATE "{_ROOT_TABLE}" SET generation=generation+1 WHERE singleton=1; END'
    )
    for operation in ('INSERT', 'UPDATE', 'DELETE')
}


def install_catalog_revision(engine: Engine) -> None:
    """Additive migration, called only by the normal state initializer.

    A missing trigger can have missed committed writes. A new epoch fences
    any old in-process cached revision when initialization repairs tracking.
    """
    with engine.begin() as connection:
        _install_revision(connection, _TABLE, _DEFINITIONS)
        _install_revision(connection, _ROOT_TABLE, _ROOT_DEFINITIONS)


def _install_revision(connection: Connection, table: str, definitions: dict[str, str]) -> None:
    connection.execute(text(f'CREATE TABLE IF NOT EXISTS "{table}" ('
                            'singleton INTEGER PRIMARY KEY CHECK (singleton = 1), '
                            'epoch TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 0)'))
    connection.execute(text(f'INSERT OR IGNORE INTO "{table}" (singleton,epoch,generation) VALUES (1,:epoch,0)'),
                       {'epoch': uuid.uuid4().hex})
    bindings = {f't{index}': name for index, name in enumerate(definitions)}
    placeholders = ','.join(':' + key for key in bindings)
    existing: set[str] = set(connection.execute(text(
        f"SELECT name FROM sqlite_master WHERE type='trigger' AND name IN ({placeholders})"), bindings).scalars())
    if existing != set(definitions):
        connection.execute(text(f'UPDATE "{table}" SET epoch=:epoch WHERE singleton=1'), {'epoch': uuid.uuid4().hex})
        for definition in definitions.values():
            connection.execute(text(definition))


def read_catalog_revision(session: Session) -> str | None:
    """Read a small transactional marker; never admit incomplete tracking.

    Database/query failures propagate. An absent legacy schema or tracking
    channel returns None so the existing all-column hash remains authoritative.
    """
    return _read_revision(session, _TABLE, _DEFINITIONS, 'catalog-v1')


def read_root_visibility_revision(session: Session) -> str | None:
    """Read only root path and visibility changes, independent of scan writes."""
    return _read_revision(session, _ROOT_TABLE, _ROOT_DEFINITIONS, 'root-visibility-v1')


def _read_revision(session: Session, table: str, definitions: dict[str, str], prefix: str) -> str | None:
    exists = session.scalar(text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:name"), {'name': table})
    if not exists:
        return None
    bindings = {f't{index}': name for index, name in enumerate(definitions)}
    placeholders = ','.join(':' + key for key in bindings)
    row = session.execute(text(
        f'SELECT epoch,generation,(SELECT count(*) FROM sqlite_master '
        f"WHERE type='trigger' AND name IN ({placeholders})) "
        f'FROM "{table}" WHERE singleton=1'), bindings).one_or_none()
    if row is None or row[2] != len(definitions):
        return None
    epoch, generation = row[0], row[1]
    if not isinstance(epoch, str) or re.fullmatch('[0-9a-f]{32}', epoch) is None or type(generation) is not int or generation < 0:
        raise RuntimeError('invalid catalog change marker')
    return f'{prefix}:{epoch}:{generation}'
