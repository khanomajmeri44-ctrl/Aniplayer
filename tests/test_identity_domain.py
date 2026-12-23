from __future__ import annotations

import json
from pathlib import Path

from runtime_test_support import identity_for


def test_identity_rules_replay_unchanged_source(tmp_path: Path) -> None:
    from ab_monitor.identity import service
    from identity_parity_scenarios import scenarios

    expected = json.loads((Path(__file__).parent / 'fixtures/identity_parity_transcript.json').read_text())
    assert scenarios(service, service.AuthStore, tmp_path) == expected


def test_sqlite_identity_imports_current_service_without_old_core(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from ab_monitor.identity.sqlite import SqliteAuthStore
from ab_monitor.repositories.state import StateRepository
repository = StateRepository(Path(sys.argv[1]) / 'state.db')
repository.initialize()
store = SqliteAuthStore(repository, Path(sys.argv[1]) / 'auth.json', lock_path=repository.path.with_name('auth.lock'), public_https=True)
admin = store.create_first_user('owner', 'fixture-password')
assert store.verify_session(store.make_session(admin))['id'] == admin['id']
assert 'Secure' in store.session_cookie('fixture-token')
assert Path(inspect.getfile(inspect.unwrap(store.authenticate))).resolve() == Path(sys.argv[2]).resolve()
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), str(root / 'backend/ab_monitor/identity/service.py')],
                            env=dict(os.environ, PYTHONPATH=str(root / 'backend')), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_sqlite_identity_reads_preserve_history_and_do_not_write_auth(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.identity.service import AuthStore
    from ab_monitor.identity.sqlite import SqliteAuthStore
    from ab_monitor.repositories.state import StateRepository

    historical = AuthStore(tmp_path / 'source.json')
    historical.create_first_user('owner', 'fixture-password')
    viewer = historical.create_user('viewer', 'fixture-password')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    repository.save_auth(historical.data)
    store = SqliteAuthStore(repository, tmp_path / 'auth.json', lock_path=repository.path.with_name('auth.lock'), public_https=False)
    before = repository.load_auth()
    writes = []
    monkeypatch.setattr(repository, 'save_auth', lambda value: writes.append(value))
    token = store.make_session(store.user_by_id(viewer['id']))
    for _ in range(100):
        assert store.verify_session(token)['id'] == viewer['id']
        assert store.authenticate('viewer', 'fixture-password')['id'] == viewer['id']
        store.public_state(store.user_by_id(viewer['id']))
    assert writes == [] and repository.load_auth() == before
    assert store.data == before
    assert store.data['session_secret'] == historical.data['session_secret']
    assert 'Secure' not in store.session_cookie('fixture-token')


def test_two_sqlite_instances_session_revocation_and_user_creation_are_current(tmp_path: Path) -> None:
    from ab_monitor.identity.sqlite import SqliteAuthStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    first = SqliteAuthStore(repository, tmp_path / 'auth.json', lock_path=repository.path.with_name('auth.lock'))
    owner = first.create_first_user('owner', 'fixture-password')
    second = SqliteAuthStore(repository, tmp_path / 'auth.json', lock_path=repository.path.with_name('auth.lock'))
    token = first.make_session(owner)
    second.bump_session_epoch(owner['id'])
    assert first.verify_session(token) is None
    first.create_user('first', 'fixture-password')
    second.create_user('second', 'fixture-password')
    assert {row['username'] for row in repository.load_auth()['users']} == {'owner', 'first', 'second'}


def test_independent_sqlite_instances_create_users_concurrently_without_loss(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from ab_monitor.identity.sqlite import SqliteAuthStore
    from ab_monitor.repositories.state import StateRepository

    database_lock = tmp_path / 'auth.lock'
    first_repository = StateRepository(tmp_path / 'state.db')
    first_repository.initialize()
    first = SqliteAuthStore(first_repository, tmp_path / 'auth.json', lock_path=database_lock)
    first.create_first_user('owner', 'fixture-password')
    second_repository = StateRepository(tmp_path / 'state.db')
    second_repository.initialize()
    second = SqliteAuthStore(second_repository, tmp_path / 'auth.json', lock_path=database_lock)
    barrier = Barrier(2)

    def create(index):
        store = [first, second][index]
        barrier.wait(timeout=5)
        for sequence in range(4):
            store.create_user(f'viewer{index}_{sequence}', 'fixture-password')

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(create, [0, 1]))
    assert len(first_repository.load_auth()['users']) == 9


def test_first_account_race_creates_one_admin_and_preserves_session_secret(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from ab_monitor.identity.sqlite import SqliteAuthStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    stores = [SqliteAuthStore(repository, tmp_path / 'auth.json', lock_path=repository.path.with_name('auth.lock')) for _ in range(2)]
    barrier = Barrier(2)

    def setup(index):
        barrier.wait(timeout=5)
        try:
            return stores[index].create_first_user(f'owner{index}', 'fixture-password')['id']
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        created = list(pool.map(setup, [0, 1]))
    assert sum(value is not None for value in created) == 1
    assert len(repository.load_auth()['users']) == 1
    user = stores[0].list_users()[0]
    token = stores[0].make_session(stores[0].user_by_id(user['id']))
    assert stores[1].verify_session(token)['id'] == user['id']


def test_actual_runtime_uses_independent_sqlite_auth_and_single_lock_owner(tmp_path: Path, monkeypatch) -> None:
    import inspect

    from ab_monitor.identity.sqlite import SqliteAuthStore
    from ab_monitor.integrations.legacy import build_runtime
    from test_modern_architecture import config_for

    monkeypatch.setenv('AB_MONITOR_AB_CONFIG', str(tmp_path / 'missing-fixture-config.json'))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert isinstance(identity_for(runtime), SqliteAuthStore)
        assert all(cls.__module__ != 'ab_monitor_legacy_core' for cls in identity_for(runtime).__class__.__mro__)
        owner = runtime.web_auth.create_first_user('owner', 'fixture-password')
        token = runtime.web_auth.make_session(owner)
        assert runtime.web_auth.verify_session(token)['id'] == owner['id']
        assert Path(inspect.getfile(inspect.unwrap(identity_for(runtime).authenticate))).resolve() == Path(__file__).resolve().parents[1] / 'backend/ab_monitor/identity/service.py'
    finally:
        runtime.close()


def test_same_database_different_legacy_roots_share_auth_lock(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from ab_monitor.identity.sqlite import SqliteAuthStore
    from ab_monitor.repositories.state import StateRepository

    database = tmp_path / 'shared' / 'state.db'
    database.parent.mkdir()
    repositories = [StateRepository(database) for _ in range(2)]
    for repository in repositories:
        repository.initialize()
    stores = [SqliteAuthStore(repository, tmp_path / f'root{index}' / 'auth.json', lock_path=database.with_name('auth.lock'))
              for index, repository in enumerate(repositories)]
    assert all(store.process_lock.path == database.with_name('auth.lock') for store in stores)
    stores[0].create_first_user('owner', 'fixture-password')
    barrier = Barrier(2)

    def create(index):
        barrier.wait(timeout=5)
        for number in range(4):
            stores[index].create_user(f'viewer{index}_{number}', 'fixture-password')

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(create, [0, 1]))
        assert {row['username'] for row in repositories[0].load_auth()['users']} == {
            'owner', *(f'viewer{index}_{number}' for index in range(2) for number in range(4))}
    finally:
        for repository in repositories:
            repository.engine.dispose()


def test_cross_process_accounts_with_separate_roots_preserve_all_users(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    from ab_monitor.identity.sqlite import SqliteAuthStore
    from ab_monitor.repositories.state import StateRepository

    database = tmp_path / 'state.db'
    repository = StateRepository(database)
    repository.initialize()
    store = SqliteAuthStore(repository, tmp_path / 'auth.json', lock_path=database.with_name('auth.lock'))
    store.create_first_user('owner', 'fixture-password')
    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from ab_monitor.identity.sqlite import SqliteAuthStore
from ab_monitor.repositories.state import StateRepository
database, legacy, index, source = sys.argv[1:]
repository = StateRepository(Path(database))
repository.initialize()
store = SqliteAuthStore(repository, Path(legacy), lock_path=Path(database).with_name('auth.lock'))
assert Path(inspect.getfile(type(store))).resolve() == Path(source).resolve()
assert 'ab_monitor_legacy_core' not in sys.modules
sys.stdin.readline()
for number in range(3):
    store.create_user(f'viewer{index}_{number}', 'fixture-password')
repository.engine.dispose()
'''
    processes = [subprocess.Popen(
        [sys.executable, '-c', script, str(database), str(tmp_path / f'root{index}' / 'auth.json'), str(index),
         str(root / 'backend/ab_monitor/identity/sqlite.py')],
        env=dict(os.environ, PYTHONPATH=str(root / 'backend')), stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for index in range(2)]
    try:
        for process in processes:
            process.stdin.write('start\n')
            process.stdin.close()
            process.stdin = None
        for process in processes:
            _, stderr = process.communicate(timeout=20)
            assert process.returncode == 0, stderr
        assert {row['username'] for row in repository.load_auth()['users']} == {
            'owner', *(f'viewer{index}_{number}' for index in range(2) for number in range(3))}
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()
        repository.engine.dispose()


def test_normalize_users_tolerates_null_permissions_without_failing_construction(tmp_path: Path) -> None:
    """回归: 某普通用户 "permissions": null 时 get(key, default) 返回 None,
    迭代曾抛 TypeError——SqliteAuthStore 构造路径无 try 兜底, 整个 runtime
    起不来(legacy auth.json 回退分支直接 json.loads 畸形文件)。"""
    import json as json_module

    from ab_monitor.identity.policy import DEFAULT_USER_PERMISSIONS
    from ab_monitor.identity.sqlite import SqliteAuthStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    legacy = tmp_path / 'auth.json'
    legacy.write_text(json_module.dumps({
        'version': 1,
        'session_secret': 'fixture-secret',
        'users': [
            {'id': 'u-owner', 'username': 'owner', 'role': 'admin', 'enabled': True,
             'password_hash': 'x', 'permissions': ['monitor.view']},
            {'id': 'u-viewer', 'username': 'viewer', 'role': 'user', 'enabled': True,
             'password_hash': 'x', 'permissions': None},
        ],
    }), encoding='utf-8')
    store = SqliteAuthStore(repository, legacy, lock_path=repository.path.with_name('auth.lock'), public_https=False)
    viewer = store.user_by_id('u-viewer')
    assert viewer is not None
    assert viewer['permissions'] == list(DEFAULT_USER_PERMISSIONS)
    assert store.user_by_id('u-owner') is not None
