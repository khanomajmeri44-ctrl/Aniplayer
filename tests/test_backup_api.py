import io
import json
import sqlite3
from pathlib import Path

import pytest
from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from fastapi.testclient import TestClient

LEGACY = Path(__file__).resolve().parents[1] / 'ab_bangumi_monitor.py'
PASSWORD = 'synthetic-export-password'


def make_app(tmp_path: Path, name: str) -> TestClient:
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    config = AppConfig(
        root_dir=root,
        legacy_module=LEGACY,
        state_db=root / 'state.db',
        frontend_dist=root / 'frontend-dist',
        upload_dir=root / 'uploads',
        app_releases_dir=root / 'app-releases',
        host='127.0.0.1',
        port=0,
        public_https=False,
        worker_poll_seconds=0.25,
        worker_concurrency=2,
    )
    return TestClient(create_app(config))


def _setup_admin(client: TestClient, username: str = 'owner', password: str = 'synthetic-owner-pass') -> None:
    response = client.post('/api/auth/setup', json={'username': username, 'password': password})
    assert response.status_code == 200, response.text


def test_backup_routes_require_admin(tmp_path: Path) -> None:
    with make_app(tmp_path, 'a') as client:
        _setup_admin(client)
        # 登出态:全部 401。
        anonymous = TestClient(client.app)
        assert anonymous.post('/api/v1/backup/export', json={'password': 'x' * 12}).status_code == 401


def test_export_import_over_http_to_fresh_deployment(tmp_path: Path) -> None:
    with make_app(tmp_path, 'source') as client:
        _setup_admin(client)
        # 写入带敏感键的设置与一个普通用户, 导出应完整携带。
        saved = client.post('/api/settings', json={'services': {'qb_password': 'synthetic-qb-secret'}})
        assert saved.status_code == 200, saved.text
        created = client.post('/api/users', json={
            'username': 'friend', 'password': 'synthetic-friend-pass', 'permissions': [],
        })
        assert created.status_code == 200, created.text

        response = client.post('/api/v1/backup/export', json={'password': PASSWORD})
        assert response.status_code == 200, response.text
        assert response.headers['content-type'].startswith('application/octet-stream')
        assert 'attachment; filename="aniplayer-backup-' in response.headers.get('content-disposition', '')
        blob = response.content

        # 短密码被拒绝。
        assert client.post('/api/v1/backup/export', json={'password': 'short'}).status_code == 400
        # 导出的 blob 是密文:任何账户口令字样不得出现在文件里。
        assert b'synthetic-qb-secret' not in blob
        assert b'synthetic-owner-pass' not in blob

    # 全新部署 B:首管引导 → 导入 A 的备份 → 原账户体系应完整接管。
    with make_app(tmp_path, 'fresh') as fresh:
        _setup_admin(fresh, username='fresh-owner', password='synthetic-fresh-pass')
        files = {'file': ('backup.anipbk', io.BytesIO(blob), 'application/octet-stream')}
        inspect = fresh.post('/api/v1/backup/inspect', files=files, data={'password': PASSWORD})
        assert inspect.status_code == 200, inspect.text
        summary = inspect.json()
        assert summary['ok'] is True
        assert summary['tables'].get('users') == 2

        wrong = fresh.post('/api/v1/backup/import', files={
            'file': ('backup.anipbk', io.BytesIO(blob), 'application/octet-stream'),
        }, data={'password': 'wrong-password-123'})
        assert wrong.status_code == 400
        assert '密码错误' in wrong.text

        applied = fresh.post('/api/v1/backup/import', files={
            'file': ('backup.anipbk', io.BytesIO(blob), 'application/octet-stream'),
        }, data={'password': PASSWORD})
        assert applied.status_code == 200, applied.text
        result = applied.json()
        assert result['restart_required'] is True
        assert result['safety_backup']

    # “重启” = 用同一 root_dir 重新建 app:导入的账户与密钥设置全部生效。
    with make_app(tmp_path, 'fresh') as restarted:
        login = restarted.post('/api/auth/login', json={'username': 'owner', 'password': 'synthetic-owner-pass'})
        assert login.status_code == 200, login.text
        settings = restarted.get('/api/settings').json()
        services = settings.get('services', {})
        assert services.get('qb_password_set') is True

        db = sqlite3.connect(f"file:{tmp_path / 'fresh' / 'state.db'}?mode=ro", uri=True)
        raw = db.execute('SELECT value_json FROM app_settings').fetchone()[0]
        db.close()
        assert json.loads(raw)['services']['qb_password'] == 'synthetic-qb-secret'


def test_import_accepts_large_bundle_beyond_default_body_cap(tmp_path: Path) -> None:
    # 默认部署 max_body_bytes=64MiB, 真实备份 ~80MiB: 备份路由须有独立更高的上限。
    with make_app(tmp_path, 'cap') as client:
        _setup_admin(client)
        assert client.app.state.runtime.config.max_body_bytes == 64 * 1024 * 1024
        blob = b"x" * (65 * 1024 * 1024)
        response = client.post(
            '/api/v1/backup/import',
            files={'file': ('backup.anipbk', io.BytesIO(blob), 'application/octet-stream')},
            data={'password': 'password-1234'},
        )
        # 过了体积门(非 413), 在鉴权后的备份解析层以密码/格式错误被拒。
        assert response.status_code == 400, response.text
        assert response.json()['detail']


@pytest.mark.parametrize("interleave", [False, True])
def test_online_restore_keeps_wal_and_sidecar_consistent(tmp_path, monkeypatch, interleave):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing

    from ab_monitor.backup.service import BackupService

    with make_app(tmp_path, "online") as client:
        _setup_admin(client)
        runtime = client.app.state.runtime
        path = runtime.config.state_db
        secret = runtime.config.root_dir / "secrets" / "fixture"
        secret.parent.mkdir(exist_ok=True)

        def read():
            with closing(sqlite3.connect(path)) as db:
                return db.execute("SELECT value FROM meta_entries WHERE key='restore_test'").fetchone()[0]

        runtime.repository.set_meta("restore_test", "wanted")
        secret.write_text("wanted")
        response = client.post("/api/v1/backup/export", json={"password": PASSWORD})
        assert response.status_code == 200
        runtime.repository.set_meta("restore_test", "old")
        secret.write_text("old")
        finalize = BackupService._finalize_state_swap

        def sync(service):
            if interleave:
                with ThreadPoolExecutor(1) as pool:
                    assert pool.submit(read).result(timeout=5) == "old"
            finalize(service)

        monkeypatch.setattr(BackupService, "_finalize_state_swap", sync)
        result = client.post("/api/v1/backup/import", data={"password": PASSWORD},
                             files={"file": ("test.anipbk", response.content)})
        assert result.status_code == 200 and result.json()["ok"]
        assert runtime.repository.get_meta("restore_test") == "wanted"
    assert read() == secret.read_text() == "wanted"


def test_oversize_upload_is_rejected_before_reading_into_memory(tmp_path, monkeypatch):
    from ab_monitor.backup import api
    from starlette.datastructures import UploadFile

    with make_app(tmp_path, "limit") as client:
        _setup_admin(client)
        monkeypatch.setattr(api, "MAX_BUNDLE_BYTES", 80)
        original = UploadFile.read
        reads = []

        async def record_read(upload, size=-1):
            reads.append(size)
            return await original(upload, size)

        monkeypatch.setattr(UploadFile, "read", record_read)
        for route in ("inspect", "import"):
            for size, status in ((81, 413), (80, 400), (0, 422)):
                response = client.post(f"/api/v1/backup/{route}", data={"password": PASSWORD},
                                       files={"file": ("sample.anipbk", b"x" * size)})
                assert response.status_code == status
        assert reads == [81, 81, 81, 81]
