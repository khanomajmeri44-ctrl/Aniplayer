from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.jobs.execution import ExecutionCanceled
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.quark import (
    FileDownloadAborted,
    IncompleteDownloadError,
    QuarkCliError,
    QuarkCliService,
    _redacted_cli_args,
)
from legacy_test_support import load_legacy_module, sqlite_settings_store

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def service(tmp_path):
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    legacy = load_legacy_module(ROOT / 'ab_bangumi_monitor.py')
    store = sqlite_settings_store(legacy, repository, tmp_path / 'settings.json')
    from ab_monitor.capabilities.netdisk import QuarkCapabilities
    runtime = SimpleNamespace(repository=repository,
                              quark=QuarkCapabilities(store, lambda: legacy.read_openlist_admin_password(store.path),
                                                       legacy.ab_safe_path_segment, lambda: str(tmp_path)),
                              test_settings=store)
    yield QuarkCliService(runtime)
    repository.engine.dispose()


def respond(monkeypatch, handler):
    def urlopen(request, **kwargs):
        value = handler(request)
        if isinstance(value, Exception):
            raise value
        return io.BytesIO(json.dumps(value).encode())
    monkeypatch.setattr('urllib.request.OpenerDirector.open', lambda _self, req, **kwargs: urlopen(req, **kwargs))


def seed(service, **values):
    password = values.pop('quark_openlist_admin_password', None)
    if password is not None:
        service.runtime.test_settings.update_from_payload(
            {'services': {'quark_openlist_admin_password': password}})
    service._persist_services({'quark_tv_device_id': 'test-device', 'quark_tv_query_token': 'test-query', **values})


def test_tv_settings_survive_refresh_and_do_not_overwrite_other_settings(service):
    current = service.repository.load_settings()
    current['services']['qb_url'] = 'http://new-qb.invalid'
    current['services']['future_setting'] = 'preserved'
    service.repository.save_settings(current)
    seed(service, quark_tv_refresh_token='secret-refresh', quark_tv_auth_code='secret-code')
    assert service.settings().tv_refresh_token == 'secret-refresh'
    private = service.runtime.test_settings.private_payload()
    assert private['services']['quark_tv_query_token'] == 'test-query'
    saved = service.repository.load_settings()
    assert saved['services']['qb_url'] == 'http://new-qb.invalid'
    assert saved['services']['future_setting'] == 'preserved'
    public = json.dumps(service.runtime.test_settings.public_payload())
    for secret in ['secret-refresh', 'secret-code', 'test-query', 'test-device']:
        assert secret not in public


def test_qr_contract_is_signed_and_persisted(service, monkeypatch):
    def handler(req):
        url = urllib.parse.urlsplit(req.full_url)
        params = urllib.parse.parse_qs(url.query, keep_blank_values=True)
        assert url.path == '/oauth/authorize'
        assert req.get_method() == 'GET'
        for key in ['x-pan-client-id', 'x-pan-tm', 'x-pan-token']:
            assert params[key][0] == req.get_header(key.capitalize())
        assert params['build_product'] == ['M2004J7AC']
        assert params['auth_type'] == ['code']
        return {'status': 0, 'qr_data': 'png-fixture', 'query_token': 'new-query'}
    respond(monkeypatch, handler)
    result = service.tv_login_qr()
    assert result['qr_data'] == 'png-fixture'
    assert result['session_id']
    assert 'new-query' not in json.dumps(result)
    assert service.runtime.test_settings.private_payload()['services']['quark_tv_query_token'] == 'new-query'


@pytest.mark.parametrize('errno,status', [(11003, 'pending'), (11002, 'expired')])
def test_poll_classifies_http_errors(service, monkeypatch, errno, status):
    seed(service)
    error = {'status': -1, 'errno': errno, 'error_info': 'upstream-private-text'}
    respond(monkeypatch, lambda req: urllib.error.HTTPError(req.full_url, 400, '', {}, io.BytesIO(json.dumps(error).encode())))
    result = service.tv_login_poll()
    assert result['status'] == status
    assert not result['ok']
    assert 'upstream-private-text' not in json.dumps(result)


def test_poll_reports_unknown_errors_without_leaking_url_or_body(service, monkeypatch):
    seed(service)
    respond(monkeypatch, lambda req: urllib.error.HTTPError(req.full_url, 400, '', {}, io.BytesIO(b'{"errno":10001,"status":-1,"error_info":"secret"}')))
    with pytest.raises(QuarkCliError) as exc:
        service.tv_login_poll()
    assert '10001' in str(exc.value)
    assert 'test-query' not in str(exc.value)
    assert 'secret' not in str(exc.value)


def test_exchange_persists_then_updates_openlist_using_jwt_and_200(service, monkeypatch):
    # OpenList 管理口令必须显式配置(硬编码回退已随 VULN-023 移除); 密码落 0600 密钥文件。
    seed(service)
    service.runtime.test_settings.update_from_payload(
        {'services': {'quark_openlist_admin_password': 'test-openlist-pass'}})
    current = {'id': 7, 'mount_path': '/quark-tv', 'driver': 'QuarkTV', 'cache_expiration': 77,
               'remark': 'keep', 'addition': json.dumps({'root_folder_id': '0', 'order_by': 'file_name'}), 'status': 'work'}
    calls = []
    def handler(req):
        path = urllib.parse.urlsplit(req.full_url).path
        body = json.loads(req.data) if req.data else {}
        calls.append(path)
        if path == '/oauth/code':
            assert urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)['query_token'] == ['test-query']
            return {'status': 0, 'code': 'one-time-code'}
        if path == '/quarkdrive/token':
            assert req.get_header('User-agent').startswith('Mozilla/')
            assert body['code'] == 'one-time-code'
            assert body['build_product'] == 'M2004J7AC'
            return {'code': 200, 'data': {'status': 0, 'errno': 0, 'refresh_token': 'tv-refresh', 'access_token': 'tv-access'}}
        if path == '/api/auth/login':
            assert body['username'] == 'admin'
            return {'code': 200, 'data': {'token': 'openlist-jwt'}}
        assert req.get_header('Authorization') == 'openlist-jwt'
        if path == '/api/admin/storage/list':
            return {'code': 200, 'data': {'content': [current], 'total': 1}}
        if path == '/api/admin/storage/update':
            assert service.repository.load_settings()['services']['quark_tv_refresh_token'] == 'tv-refresh'
            addition = json.loads(body['addition'])
            assert addition['query_token'] == 'test-query'
            assert addition['link_method'] == 'download'
            assert addition['order_by'] == 'file_name'
            assert body['remark'] == 'keep' and body['cache_expiration'] == 77
            return {'code': 200}
        if path == '/api/admin/storage/get':
            return {'code': 200, 'data': current | {'addition': json.dumps({'refresh_token': 'rotated-refresh'}), 'status': 'work'}}
        pytest.fail('Unexpected API path: ' + path)
    respond(monkeypatch, handler)
    result = service.tv_login_poll()
    assert result['status'] == 'ok'
    assert service.settings().tv_refresh_token == 'rotated-refresh'
    assert service.settings().webdav_base.endswith('/dav/quark-tv')
    before = len(calls)
    assert service.tv_login_poll()['status'] == 'ok'
    assert len(calls) == before
    assert 'one-time-code' not in json.dumps(service.repository.load_settings())


def test_exchange_failure_keeps_code_for_retry(service, monkeypatch):
    seed(service)
    count = 0
    def handler(req):
        nonlocal count
        path = urllib.parse.urlsplit(req.full_url).path
        if path == '/oauth/code':
            count += 1
            return {'status': 0, 'code': 'saved-one-time-code'}
        return urllib.error.HTTPError(req.full_url, 403, '', {}, io.BytesIO(b'<html>secret</html>'))
    respond(monkeypatch, handler)
    for _ in range(2):
        with pytest.raises(QuarkCliError, match='403'):
            service.tv_login_poll()
    assert count == 1
    assert service.runtime.test_settings.private_payload()['services']['quark_tv_auth_code'] == 'saved-one-time-code'


def test_stale_session_cannot_poll_replacement_qr(service, monkeypatch):
    seed(service)
    respond(monkeypatch, lambda req: pytest.fail('Stale page must not consume another QR session'))
    assert service.tv_login_poll(session_id='old-session')['status'] == 'superseded'


def test_webdav_listing_keeps_directories_and_skips_self(service, monkeypatch):
    seed(service, quark_webdav_base='http://127.0.0.1:5244/dav/quark-tv')
    xml = b'''<d:multistatus xmlns:d="DAV:">
    <d:response><d:href>/dav/quark-tv/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>
    <d:response><d:href>/dav/quark-tv/Shows/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>
    <d:response><d:href>/dav/quark-tv/E01.mkv</d:href><d:propstat><d:prop><d:getcontentlength>600000000</d:getcontentlength><d:getcontenttype>video/x-matroska</d:getcontenttype></d:prop></d:propstat></d:response>
    </d:multistatus>'''
    def urlopen(req, **kwargs):
        assert req.get_method() == 'PROPFIND'
        assert req.get_header('Depth') == '1'
        result = io.BytesIO(xml)
        result.status = 207
        return result
    monkeypatch.setattr('urllib.request.OpenerDirector.open', lambda _self, req, **kwargs: urlopen(req, **kwargs))
    rows = service._webdav_list_dir('/')
    assert [row['filename'] for row in rows] == ['Shows', 'E01.mkv']
    assert rows[0]['is_dir'] is True
    assert rows[1]['size'] == 600000000
    assert service._webdav_find_dir('Shows') == '/Shows'


def test_settings_accept_openlist_base_and_password(service):
    """OpenList 地址与密码: 密码只落 0600 密钥文件, 设置存储仅保留 _set 标志。"""
    store = service.runtime.test_settings
    store.update_from_payload({'services': {
        'quark_openlist_base': 'http://127.0.0.1:5244/',
        'quark_openlist_admin_password': 'pw-secret',
    }})
    services = store.private_payload()['services']
    assert services['quark_openlist_base'] == 'http://127.0.0.1:5244'
    assert services['quark_openlist_admin_password_set'] is True
    assert 'quark_openlist_admin_password' not in services
    secret_file = store.path.parent / 'secrets' / 'openlist-admin-password'
    assert secret_file.read_text() == 'pw-secret'
    # GET 视图只暴露 _set 标志, 不回传密码本身。
    public = store.public_payload()['services']
    assert public['quark_openlist_admin_password_set'] is True
    assert 'quark_openlist_admin_password' not in public
    # 非法地址拒绝; 留空提交不清空已存密码(与 UI「留空表示不修改」一致)。
    with pytest.raises(ValueError):
        store.update_from_payload({'services': {'quark_openlist_base': 'notaurl'}})
    store.update_from_payload({'services': {'quark_openlist_admin_password': ''}})
    assert secret_file.read_text() == 'pw-secret'
    assert store.private_payload()['services']['quark_openlist_admin_password_set'] is True
    # 显式 clear 键删除密码文件并复位标志。
    store.update_from_payload({'services': {'quark_openlist_clear_admin_password': True}})
    assert not secret_file.exists()
    assert store.private_payload()['services']['quark_openlist_admin_password_set'] is False
    # 再次提交非空值仍可轮换密码。
    store.update_from_payload({'services': {'quark_openlist_admin_password': 'pw-next'}})
    assert secret_file.read_text() == 'pw-next'


def test_settings_migrates_legacy_openlist_password_plaintext(service, tmp_path):
    """进程启动语义: DB 里的存量明文密码在 store 构造时迁入 0600 密钥文件并移除明文。"""
    from legacy_test_support import load_legacy_module, sqlite_settings_store

    current = service.repository.load_settings()
    current['services']['quark_openlist_admin_password'] = 'legacy-plaintext'
    service.repository.save_settings(current)

    # 模拟进程重启: 新 store 实例加载 DB 时执行迁移。
    legacy = load_legacy_module(ROOT / 'ab_bangumi_monitor.py')
    repository = StateRepository(tmp_path / 'state.db')
    store2 = sqlite_settings_store(legacy, repository, tmp_path / 'settings.json')
    secret_file = tmp_path / 'secrets' / 'openlist-admin-password'

    assert secret_file.read_text() == 'legacy-plaintext'
    services = store2.private_payload()['services']
    assert 'quark_openlist_admin_password' not in services
    assert services['quark_openlist_admin_password_set'] is True


def test_settings_accept_openlist_admin_username(service):
    """管理员用户名可配置; 缺省回落 admin; 控制字符被剥离。"""
    store = service.runtime.test_settings
    store.update_from_payload({'services': {'quark_openlist_admin_username': ' chief\x00'}})
    assert store.private_payload()['services']['quark_openlist_admin_username'] == 'chief'
    # 空 services 合并不重置已存值(与密码同语义, 显式空串才清空)。
    store.update_from_payload({'services': {}})
    assert store.private_payload()['services']['quark_openlist_admin_username'] == 'chief'
    # settings() 构造读到配置的用户名, 密码缺省回落 admin。
    assert service.settings().openlist_admin_username == 'chief'
    assert service.settings().openlist_admin_password == ''  # 该用例未配置密码


def test_openlist_connection_uses_configured_username(service, monkeypatch):
    """连接测试用配置的用户名+密码真实登录 OpenList, 返回耗时与身份。"""
    seed(service, quark_openlist_admin_username='chief',
         quark_openlist_admin_password='pw-secret',
         quark_openlist_base='http://127.0.0.1:5244')
    seen = []

    def urlopen(req, **kwargs):
        seen.append((req.get_method(), req.full_url, json.loads(req.data.decode())))
        return io.BytesIO(json.dumps({'code': 200, 'message': 'ok', 'data': {'token': 'jwt'}}).encode())

    monkeypatch.setattr('urllib.request.OpenerDirector.open', lambda _self, req, **kwargs: urlopen(req, **kwargs))
    result = service.test_openlist_connection()
    assert result['ok'] is True
    assert result['username'] == 'chief'
    assert result['base'] == 'http://127.0.0.1:5244'
    assert isinstance(result['elapsed_ms'], int)
    assert seen == [('POST', 'http://127.0.0.1:5244/api/auth/login', {'username': 'chief', 'password': 'pw-secret'})]

    # 凭据错误(code!=200) → 明确失败信息。
    def bad(req, **kwargs):
        return io.BytesIO(json.dumps({'code': 401, 'message': 'wrong'}).encode())
    monkeypatch.setattr('urllib.request.OpenerDirector.open', lambda _self, req, **kwargs: bad(req, **kwargs))
    with pytest.raises(Exception, match='OpenList 连接失败'):
        service.test_openlist_connection()



def test_webdav_connection_refused_becomes_diagnosable_error(service, monkeypatch):
    """连接被拒曾以裸 URLError 冒到工具层(小寻只看到「连续网络错误」);
    现转成带目标地址的业务文案。"""
    seed(service, quark_webdav_base='http://10.220.110.35:5244/dav/quark-tv')

    def refuse(_self, req, **kwargs):
        raise urllib.error.URLError(ConnectionRefusedError(111, 'Connection refused'))

    monkeypatch.setattr('urllib.request.OpenerDirector.open', refuse)
    with pytest.raises(QuarkCliError) as excinfo:
        service._webdav_request('/', method='PROPFIND')
    message = str(excinfo.value)
    assert '连接失败' in message and '10.220.110.35:5244' in message
    assert '确认 OpenList 服务正在运行' in message


def test_webdav_list_dir_raises_on_auth_failure(service, monkeypatch):
    """401 曾静默返回空列表: 密码失效会伪装成「网盘里没有这部番」。"""
    seed(service, quark_webdav_base='http://127.0.0.1:5244/dav/quark-tv')

    def unauthorized(_self, req, **kwargs):
        raise urllib.error.HTTPError(req.full_url, 401, 'Unauthorized', {}, io.BytesIO(b''))

    monkeypatch.setattr('urllib.request.OpenerDirector.open', unauthorized)
    with pytest.raises(QuarkCliError) as excinfo:
        service._webdav_list_dir('/')
    assert '认证失败' in str(excinfo.value) and '401' in str(excinfo.value)


def test_webdav_list_dir_raises_on_server_error(service, monkeypatch):
    seed(service, quark_webdav_base='http://127.0.0.1:5244/dav/quark-tv')

    def broken(_self, req, **kwargs):
        raise urllib.error.HTTPError(req.full_url, 502, 'Bad Gateway', {}, io.BytesIO(b''))

    monkeypatch.setattr('urllib.request.OpenerDirector.open', broken)
    with pytest.raises(QuarkCliError) as excinfo:
        service._webdav_list_dir('/')
    assert 'HTTP 502' in str(excinfo.value)


def test_netdisk_search_tool_surfaces_business_message(monkeypatch):
    """工具层曾把业务文案吞成类型名; 现原文带出(仍不外泄其他异常详情)。"""
    from ab_monitor.agents.builtin_tools import QuarkNetdiskSearchTool
    from ab_monitor.services.quark import QuarkCliError as QCE

    class AuthFailQuark:
        @staticmethod
        def settings():
            return SimpleNamespace(enabled=True)

        @staticmethod
        def find_netdisk_dirs(query):
            raise QCE('OpenList WebDAV 认证失败（HTTP 401），请检查网盘设置中的 WebDAV 用户与密码')

    tool = QuarkNetdiskSearchTool(lambda value, limit=500: str(value or '')[:limit])
    context = SimpleNamespace(service=SimpleNamespace(quark=AuthFailQuark()))
    result = tool.execute({'query': '天降之物'}, context)
    assert result['ok'] is False
    assert '认证失败' in result['error'] and '401' in result['error']
    # 非业务异常仍只给类型名(不外泄内部详情)。
    class BoomQuark:
        @staticmethod
        def settings():
            return SimpleNamespace(enabled=True)

        @staticmethod
        def find_netdisk_dirs(query):
            raise RuntimeError('internal detail with secret')

    result = tool.execute({'query': '天降之物'}, SimpleNamespace(service=SimpleNamespace(quark=BoomQuark())))
    assert 'internal detail' not in result['error'] and 'RuntimeError' in result['error']


def test_is_video_attachment_matches_ncop_nced_only(service):
    from ab_monitor.services.quark import QuarkCliService

    for name in ('[NCOP01]', 'NCOP1-13', 'nced01 [720p]', '（NCED2）', 'Sora no Otoshimono NCOP'):
        assert QuarkCliService._is_video_attachment(name), name
    for name in ('[VCB-Studio] Sora no Otoshimono - 01 [Hi10p_1080p].mkv',
                 'Gekijouban Sora no Otoshimono - Tokei Jikake no Angeloid.mkv',
                 '[VCB-Studio] Sora no Otoshimono [SP01].mkv',
                 'Sora no Otoshimono f - 12 [Finale].mkv'):
        assert not QuarkCliService._is_video_attachment(name), name


def test_collect_videos_main_only_filters_attachments(service, monkeypatch):
    """main_only=True 时 NCOP/NCED 不进取回清单, 正片与电影保留。"""
    rows = [
        {'filename': '[VCB-Studio] Sora no Otoshimono - 01.mkv', 'size': 1, 'format_type': ''},
        {'filename': '[NCOP01].mkv', 'size': 1, 'format_type': ''},
        {'filename': 'NCOP1-13.mp4', 'size': 1, 'format_type': ''},
        {'filename': 'Gekijouban - Tokei Jikake no Angeloid.mkv', 'size': 1, 'format_type': ''},
        {'filename': 'NCED01.mkv', 'size': 1, 'format_type': ''},
    ]
    monkeypatch.setattr(service, '_webdav_list_dir', lambda _dir: rows)
    full = service._webdav_collect_videos('/')
    assert [row['filename'] for row in full] == [row['filename'] for row in rows]
    main = service._webdav_collect_videos('/', main_only=True)
    assert [row['filename'] for row in main] == [
        '[VCB-Studio] Sora no Otoshimono - 01.mkv',
        'Gekijouban - Tokei Jikake no Angeloid.mkv',
    ]


def test_submit_netdisk_fetch_job_distinguishes_main_only(service, tmp_path):
    """main_only 进 payload 且进幂等键: 同目录「整包」与「只取正片」是两个任务,
    过滤参数不能被去重静默吞掉。"""
    from job_domain_test_support import build_job_service

    jobs = build_job_service()
    runtime = SimpleNamespace(
        repository=StateRepository(tmp_path / 'state.db'),
        quark=service.runtime.quark,
        jobs=jobs.capabilities(),
        test_settings=service.runtime.test_settings,
    )
    netdisk = QuarkCliService(runtime)
    owner = {'id': 'u1'}
    full = netdisk.submit_netdisk_fetch_job(owner=owner, folder='/天降之物', title='天降之物')
    main = netdisk.submit_netdisk_fetch_job(owner=owner, folder='/天降之物', title='天降之物', main_only=True)
    assert full['payload']['main_only'] is False
    assert main['payload']['main_only'] is True
    assert full['id'] != main['id']
    again = netdisk.submit_netdisk_fetch_job(owner=owner, folder='/天降之物', title='天降之物', main_only=True)
    assert again['id'] == main['id']


def _fetch_service(service, tmp_path):
    """带真实 jobs 端口的 QuarkCliService(供 submit/locate/cancel 用)。"""
    from job_domain_test_support import build_job_service

    jobs = build_job_service()
    runtime = SimpleNamespace(
        repository=service.repository,
        quark=service.runtime.quark,
        jobs=jobs.capabilities(),
        test_settings=service.runtime.test_settings,
    )
    return QuarkCliService(runtime)


def test_list_netdisk_videos_marks_attachments(service, monkeypatch):
    rows = [
        {'filename': '[VCB-Studio] Sora no Otoshimono - 01.mkv', 'size': 1_400_000_000, 'format_type': ''},
        {'filename': '[NCOP01].mkv', 'size': 60_000_000, 'format_type': ''},
    ]
    monkeypatch.setattr(service, '_webdav_list_dir', lambda _dir: rows)
    listing = service.list_netdisk_videos('/天降之物')
    assert listing[0]['filename'] == '[VCB-Studio] Sora no Otoshimono - 01.mkv'
    assert listing[0]['is_attachment'] is False
    assert listing[1]['is_attachment'] is True
    assert listing[0]['size_gb'] == 1.4


def _stub_collect(service, rows):
    service._webdav_collect_videos = lambda folder, **kwargs: list(rows)


def test_fetch_selected_files_whitelist(service, tmp_path, monkeypatch):
    """files 白名单: 只下载清单内文件, 其余不碰。"""
    _stub_collect(service, [
        {'filename': 'E01.mkv', 'remote': '/sora/E01.mkv', 'size': 0},
        {'filename': 'E02.mkv', 'remote': '/sora/E02.mkv', 'size': 0},
        {'filename': '[NCOP01].mkv', 'remote': '/sora/[NCOP01].mkv', 'size': 0},
    ])
    downloads: list[str] = []
    monkeypatch.setattr(service, '_webdav_download', lambda remote, out, **kwargs: downloads.append(remote) or str(Path(out) / remote.rsplit('/', 1)[-1]))
    result = service.netdisk_fetch_to_dir('/sora', str(tmp_path / 'out'), selected_files=['E02.mkv'])
    assert downloads == ['/sora/E02.mkv']
    assert result['files_downloaded'] == 1 and result['total_videos'] == 1


def test_fetch_honors_exact_folder_and_file_names(service, tmp_path, monkeypatch):
    folder = "/Show  A "
    exact = folder + "/E01.mkv "
    other = folder + "/E01.mkv"
    downloads = []

    def list_videos(path, **kwargs):
        assert path == folder
        return [{"filename": item.rsplit("/", 1)[-1], "remote": item, "size": 0} for item in (other, exact)]

    service._webdav_collect_videos = list_videos
    monkeypatch.setattr(service, "_webdav_download", lambda remote, out, **kwargs: downloads.append(remote) or remote)
    result = service.netdisk_fetch_to_dir(folder, str(tmp_path / "out"), selected_files=[exact])
    assert downloads == [exact]
    assert result["files_downloaded"] == 1


def test_fetch_cancels_only_exact_file_name(service, tmp_path, monkeypatch):
    exact, other = "/sora/E01.mkv ", "/sora/E01.mkv"
    _stub_collect(service, [{"filename": item.rsplit("/", 1)[-1], "remote": item, "size": 0} for item in (other, exact)])
    downloads = []
    monkeypatch.setattr(service, "_webdav_download", lambda remote, out, **kwargs: downloads.append(remote) or remote)
    result = service.netdisk_fetch_to_dir(
        "/sora", str(tmp_path / "out"), cancel_probe=lambda: {"mode": "files", "files": ["E01.mkv "]},
    )
    assert downloads == [other]
    assert result["skipped_canceled"] == ["E01.mkv "]


def test_fetch_cancel_skips_pending_files(service, tmp_path, monkeypatch):
    """运行中部分取消: 未开始文件在文件边界跳过, 其余继续。"""
    _stub_collect(service, [
        {'filename': 'E01.mkv', 'remote': '/sora/E01.mkv', 'size': 0},
        {'filename': 'E02.mkv', 'remote': '/sora/E02.mkv', 'size': 0},
        {'filename': 'E03.mkv', 'remote': '/sora/E03.mkv', 'size': 0},
    ])
    downloads: list[str] = []
    monkeypatch.setattr(service, '_webdav_download', lambda remote, out, **kwargs: downloads.append(remote) or str(Path(out) / remote.rsplit('/', 1)[-1]))
    probe_calls = {'n': 0}

    def probe() -> dict:
        # E01 处理完后取消清单才出现(E02/E03 被取消)。
        probe_calls['n'] += 1
        if probe_calls['n'] >= 2:
            return {'mode': 'files', 'files': ['E02.mkv']}
        return {}

    result = service.netdisk_fetch_to_dir('/sora', str(tmp_path / 'out'), cancel_probe=probe)
    assert downloads == ['/sora/E01.mkv', '/sora/E03.mkv']
    assert result['skipped_canceled'] == ['E02.mkv']
    assert result['files_downloaded'] == 2


def test_fetch_cancel_aborts_inflight_file_and_removes_partial(service, tmp_path, monkeypatch):
    """下载中的文件被取消: 块边界中止、半截文件删除、其余文件继续。"""
    import urllib.request

    rows = [{'filename': 'big.mkv', 'remote': '/sora/big.mkv', 'size': 0}]
    _stub_collect(service, rows)
    out_dir = tmp_path / 'out'
    canceled = {'flag': False}

    class FakeStream:
        def __init__(self) -> None:
            self.status = 200
            self.reads = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _size: int):
            self.reads += 1
            if self.reads >= 2:
                canceled['flag'] = True  # 第一块落盘后取消清单生效
            if self.reads >= 3:
                return b''
            return b'x' * 16

    def fake_open(_self, request, **kwargs):
        assert 'big.mkv' in request.full_url
        return FakeStream()

    monkeypatch.setattr(urllib.request.OpenerDirector, 'open', fake_open)
    downloads: list[str] = []
    monkeypatch.setattr(service, '_webdav_download', service._webdav_download)  # 用真实下载循环

    def probe() -> dict:
        return {'mode': 'files', 'files': ['big.mkv']} if canceled['flag'] else {}

    result = service.netdisk_fetch_to_dir('/sora', str(out_dir), cancel_probe=probe)
    assert canceled['flag'] is True
    assert not (out_dir / 'big.mkv').exists(), '半截文件必须被删除'
    assert not (out_dir / 'big.mkv.part').exists(), '取消后 .part 也必须删除'
    assert result['skipped_canceled'] == ['big.mkv'] and result['files_downloaded'] == 0
    del downloads


def test_fetch_cancel_all_raises_execution_canceled(service, tmp_path):
    _stub_collect(service, [{'filename': 'E01.mkv', 'remote': '/sora/E01.mkv', 'size': 0}])
    with pytest.raises(ExecutionCanceled):
        service.netdisk_fetch_to_dir('/sora', str(tmp_path / 'out'), cancel_probe=lambda: {'mode': 'all'})


def test_partial_cancel_does_not_abort_unrelated_inflight_file(service, tmp_path, monkeypatch):
    """取消 E02 时正在下载的 E01 不能被误中止。"""
    _stub_collect(service, [
        {'filename': 'E01.mkv', 'remote': '/sora/E01.mkv', 'size': 0},
        {'filename': 'E02.mkv', 'remote': '/sora/E02.mkv', 'size': 0},
    ])
    state = {'request': {}}

    def fake_download(remote, out, *, should_abort=None, **kwargs):
        assert remote.endswith('E01.mkv')
        assert should_abort is not None
        assert should_abort() is False
        state['request'] = {'mode': 'files', 'files': ['E02.mkv']}
        assert should_abort() is False, 'E01 is not in the cancel list and must continue'
        return str(Path(out) / 'E01.mkv')

    monkeypatch.setattr(service, '_webdav_download', fake_download)
    result = service.netdisk_fetch_to_dir('/sora', str(tmp_path / 'out'), cancel_probe=lambda: state['request'])
    assert result['files_downloaded'] == 1
    assert result['skipped_canceled'] == ['E02.mkv']


def test_cancel_all_aborts_the_file_already_downloading(service, tmp_path, monkeypatch):
    """整任务取消必须打断当前文件, 而不是等它下载完。"""
    _stub_collect(service, [{'filename': 'E01.mkv', 'remote': '/sora/E01.mkv', 'size': 0}])
    state = {'request': {}}

    def fake_download(remote, out, *, should_abort=None, **kwargs):
        state['request'] = {'mode': 'all'}
        assert should_abort is not None and should_abort() is True
        raise FileDownloadAborted('E01.mkv')

    monkeypatch.setattr(service, '_webdav_download', fake_download)
    with pytest.raises(ExecutionCanceled):
        service.netdisk_fetch_to_dir('/sora', str(tmp_path / 'out'), cancel_probe=lambda: state['request'])


def test_cli_args_redact_login_token_for_logs():
    assert _redacted_cli_args(['login', '--token', 'CAC-secret-code']) == ['login', '--token', '***']
    assert _redacted_cli_args(['saveas', '--url', 'https://pan.quark.cn/s/x']) == [
        'saveas', '--url', 'https://pan.quark.cn/s/x'
    ]
    assert _redacted_cli_args(['x', '--token=abc']) == ['x', '--token=***']


def test_fetch_share_downloads_more_than_24_videos(service, tmp_path, monkeypatch):
    """分享取回不能静默只取前 24 个: 30 集必须全部取回并如实报告剩余。"""
    videos = [
        {'filename': f'E{index:02d}.mkv', 'remote': f'/sora/E{index:02d}.mkv', 'size': 1}
        for index in range(1, 31)
    ]
    monkeypatch.setattr(service, '_saved_dir', lambda *_args, **_kwargs: {'fid': 'dir1', 'name': 'sora'})
    monkeypatch.setattr(service, '_webdav_ready', lambda: True)
    monkeypatch.setattr(service, '_webdav_find_dir', lambda _name: '/sora')
    monkeypatch.setattr(service, '_webdav_collect_videos', lambda *_args, **_kwargs: list(videos))

    def download(_self, _request, **_kwargs):
        return _ChunkStream([b"x"], content_length=1)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", download)
    receipts = {}
    result = service.fetch_share_to_dir('https://pan.quark.cn/s/abc', str(tmp_path / 'out'), receipts=receipts)
    assert list(receipts) == result["webdav_files"]
    assert len(receipts) == 30
    assert result['files_total'] == 30
    assert result['files_downloaded'] == 30
    assert result['files_remaining'] == 0


def test_netdisk_browse_lists_files_and_folders(service, monkeypatch):
    seed(service, quark_webdav_base='http://127.0.0.1:5244/dav/quark-tv')
    monkeypatch.setattr(service, '_webdav_list_dir', lambda _dir: [
        {'filename': 'Season 2', 'is_dir': True, 'size': 0},
        {'filename': 'E01.mkv', 'is_dir': False, 'size': 1024},
        {'filename': 'cover.jpg', 'is_dir': False, 'size': 10},
    ])
    result = service.list_netdisk_entries('/anime')
    assert result['folder'] == '/anime'
    assert [row['kind'] for row in result['entries']] == ['folder', 'file', 'video']
    assert result['entries'][0]['path'] == '/anime/Season 2'


def test_netdisk_browse_preserves_folder_and_filenames_with_spaces(service, monkeypatch):
    seed(service, quark_webdav_base="http://testserver/dav/library")
    calls = []

    def list_dir(path):
        calls.append(path)
        return [{"filename": " E  01.mkv ", "size": 6, "is_dir": False}]

    monkeypatch.setattr(service, "_webdav_list_dir", list_dir)
    result = service.list_netdisk_entries("/Show  A ")
    assert calls == ["/Show  A /"]
    assert result["entries"][0]["name"] == " E  01.mkv "
    assert result["entries"][0]["path"] == "/Show  A / E  01.mkv "


def test_netdisk_delete_sends_exact_encoded_path(service, monkeypatch):
    seed(service, quark_webdav_base="http://testserver/dav/library")
    urls = []

    class DeletedResponse(io.BytesIO):
        status = 204

    def open_request(_self, request, **kwargs):
        urls.append(request.full_url)
        return DeletedResponse()

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_request)
    assert service.delete_netdisk_path("/Show  A /E%20#?.mkv ")["ok"]
    assert urls == ["http://testserver/dav/library/Show%20%20A%20/E%2520%23%3F.mkv%20"]


def test_netdisk_webdav_file_operations(service, monkeypatch):
    calls = []

    def fake_request(path, **kwargs):
        calls.append((path, kwargs.get('method'), kwargs.get('headers')))
        if kwargs.get('method') == 'MKCOL':
            return 201, b''
        if kwargs.get('method') == 'MOVE':
            return 201, b''
        return 204, b''

    monkeypatch.setattr(service, '_webdav_request', fake_request)
    assert service.delete_netdisk_path('/anime/E01.mkv')['ok'] is True
    moved = service.move_netdisk_path('/anime/E01.mkv', '/anime/E02.mkv')
    assert moved['ok'] is True
    assert service.create_netdisk_folder('/anime/Extras')['ok'] is True
    assert calls[0][1] == 'DELETE'
    assert calls[1][1] == 'MOVE'
    assert calls[1][2]['Destination'].endswith('/anime/E02.mkv')
    assert calls[1][2]['Overwrite'] == 'F'
    assert calls[2][1] == 'MKCOL'


@pytest.mark.parametrize("method", ["DELETE", "MOVE"])
def test_netdisk_multistatus_does_not_report_full_success(service, monkeypatch, method):
    response = (
        b'<D:multistatus xmlns:D="DAV:"><D:response><D:href>/dav/anime/episode.mkv</D:href>'
        b'<D:status>HTTP/1.1 423 Locked</D:status></D:response></D:multistatus>'
    )
    monkeypatch.setattr(service, "_webdav_request", lambda *args, **kwargs: (207, response))

    with pytest.raises(QuarkCliError, match="未全部完成") as error:
        if method == "DELETE":
            service.delete_netdisk_path("/anime")
        else:
            service.move_netdisk_path("/anime", "/archive")
    assert "/dav/" not in str(error.value)


def test_quark_move_uses_same_verified_mount_for_source_and_destination(service, monkeypatch):
    from dataclasses import replace

    cfg = replace(service.settings(), enabled=True, webdav_user="first", webdav_password="test")
    mount = service._file_operation_mount(cfg)
    updated = replace(cfg, webdav_base="http://changed.invalid/dav/other", webdav_user="second")
    configurations = iter([cfg, updated])
    monkeypatch.setattr(service, "settings", lambda: next(configurations))
    requests = []

    class CreatedResponse(io.BytesIO):
        status = 201

    def open_request(_self, request, **_kwargs):
        requests.append((request.full_url, request.get_header("Destination")))
        return CreatedResponse()

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_request)
    assert service.move_netdisk_path("/anime/E01.mkv", "/anime/E02.mkv", expected_mount=mount)["ok"]
    assert requests == [(f"{cfg.webdav_base}/anime/E01.mkv", f"{cfg.webdav_base}/anime/E02.mkv")]
    with pytest.raises(ValueError, match="挂载或账号已变化"):
        service.delete_netdisk_path("/anime/E01.mkv", expected_mount=mount)
    assert len(requests) == 1


def _version_response(href: str, etag: str, status: int = 200) -> bytes:
    return (
        '<D:multistatus xmlns:D="DAV:"><D:response>'
        f'<D:href>{href}</D:href><D:propstat><D:prop><D:getetag>{etag}</D:getetag></D:prop>'
        f'<D:status>HTTP/1.1 {status} Test</D:status></D:propstat></D:response></D:multistatus>'
    ).encode()


@pytest.mark.parametrize(("href", "etag", "status"), [
    ("/dav/library/anime/Other.mkv", '"v1"', 200),
    ("/dav/library/anime/E01.mkv", 'W/"v1"', 200),
    ("/dav/library/anime/E01.mkv", '"v1"', 404),
    ("/dav/library/anime/%FF.mkv", '"v1"', 200),
])
def test_netdisk_resource_version_rejects_unverified_propfind(service, monkeypatch, href, etag, status):
    seed(service, quark_enabled=True, quark_webdav_base="http://testserver/dav/library",
         quark_webdav_user="reader", quark_webdav_password="secret-fixture")
    mount = service.file_operation_mount()
    monkeypatch.setattr(service, "_webdav_request", lambda *args, **kwargs: (207, _version_response(href, etag, status)))
    with pytest.raises(ValueError, match="版本"):
        service.file_operation_resource("/anime/E01.mkv", expected_mount=mount)


def test_netdisk_delete_sends_source_version_precondition(service, monkeypatch):
    seed(service, quark_enabled=True, quark_webdav_base="http://testserver/dav/library",
         quark_webdav_user="reader", quark_webdav_password="secret-fixture")
    mount = service.file_operation_mount()
    requests = []

    def request(_self, req, **_kwargs):
        requests.append((req.get_method(), req.get_header("Depth"), req.get_header("If")))
        if req.get_method() == "PROPFIND":
            response = io.BytesIO(_version_response("/dav/library/anime/E01.mkv", '"v1"'))
            response.status = 207
            return response
        raise urllib.error.HTTPError(req.full_url, 412, "Changed", {}, io.BytesIO())

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", request)
    with pytest.raises(QuarkCliError, match="版本已变化"):
        service.delete_netdisk_path("/anime/E01.mkv", expected_mount=mount, expected_source_etag='"v1"')
    assert requests == [("PROPFIND", "0", None), ("DELETE", None, '(["v1"])')]


@pytest.mark.parametrize("destination_version", [None, '"target-v1"', '"target-v2"'])
def test_netdisk_move_only_overwrites_an_existing_approved_destination(service, monkeypatch, destination_version):
    seed(service, quark_enabled=True, quark_webdav_base="http://testserver/dav/library",
         quark_webdav_user="reader", quark_webdav_password="secret-fixture")
    mount = service.file_operation_mount()
    requests = []

    def request(path, *, method, headers, **kwargs):
        requests.append((path, method, headers))
        if method == "PROPFIND":
            if path.endswith("E02.mkv"):
                if destination_version is None:
                    return 404, b""
                return 207, _version_response("/dav/library/anime/E02.mkv", destination_version)
            return 207, _version_response("/dav/library/anime/E01.mkv", '"v1"')
        return 412, b""

    monkeypatch.setattr(service, "_webdav_request", request)
    expected_target = None if destination_version is None else '"target-v1"'
    source, target = "/anime/E01.mkv", "/anime/E02.mkv"
    if destination_version == '"target-v2"':
        with pytest.raises(ValueError, match="目标文件已变化"):
            service.move_netdisk_path(
                source, target, overwrite=True, expected_mount=mount, expected_source_etag='"v1"',
                expected_destination_etag=expected_target,
            )
        assert [request[1] for request in requests] == ["PROPFIND", "PROPFIND"]
        return
    with pytest.raises(QuarkCliError, match="目标路径已存在"):
        service.move_netdisk_path(
            source, target, overwrite=True, expected_mount=mount, expected_source_etag='"v1"',
            expected_destination_etag=expected_target,
        )
    assert requests[-1][1] == "MOVE"
    assert requests[-1][2]["Overwrite"] == ("F" if expected_target is None else "T")
    if expected_target is None:
        assert requests[-1][2]["If"] == '(["v1"])'
    else:
        assert requests[-1][2]["If"] == (
            '<http://testserver/dav/library/anime/E01.mkv> (["v1"]) '
            '<http://testserver/dav/library/anime/E02.mkv> (["target-v1"])'
        )


def test_netdisk_move_overwrite_rejects_destination_change_via_tagged_if_header(service, monkeypatch):
    seed(service, quark_enabled=True, quark_webdav_base="http://testserver/dav/library",
         quark_webdav_user="reader", quark_webdav_password="secret-fixture")
    mount = service.file_operation_mount()
    captured = []

    def request(path, *, method, headers, **kwargs):
        captured.append((path, method, dict(headers or {})))
        if method == "PROPFIND":
            return 207, _version_response("/dav/library/anime/E02.mkv", '"target-v1"')
        # Simulate WebDAV server rejecting MOVE because destination changed to target-v2 after PROPFIND.
        return 412, b""

    monkeypatch.setattr(service, "_webdav_request", request)
    with pytest.raises(QuarkCliError, match="版本已变化"):
        service.move_netdisk_path(
            "/anime/E01.mkv",
            "/anime/E02.mkv",
            overwrite=True,
            expected_mount=mount,
            expected_destination_etag='"target-v1"',
        )
    assert captured[-1][1] == "MOVE"
    assert captured[-1][2]["If"] == '<http://testserver/dav/library/anime/E02.mkv> (["target-v1"])'


def test_netdisk_file_operations_reject_root_and_traversal(service):
    with pytest.raises(QuarkCliError):
        service.delete_netdisk_path('/')
    with pytest.raises(QuarkCliError):
        service.delete_netdisk_path('/anime/../x')
    with pytest.raises(QuarkCliError):
        service.move_netdisk_path('/anime/E01.mkv', '/anime/../x')
    with pytest.raises(QuarkCliError):
        service.create_netdisk_folder('/anime/..')


def test_netdisk_folder_rejects_traversal(service, tmp_path):
    with pytest.raises(QuarkCliError):
        service.list_netdisk_videos('/sora/../etc')
    with pytest.raises(QuarkCliError):
        service.submit_netdisk_fetch_job(owner={'id': 'u1'}, folder='/sora/../etc', title='sora')


def test_submit_fetch_files_idempotency(service, tmp_path):
    """files 变化产生不同任务; 相同 files 重放幂等。"""
    netdisk = _fetch_service(service, tmp_path)
    owner = {'id': 'u1'}
    a = netdisk.submit_netdisk_fetch_job(owner=owner, folder='/sora', title='sora', files=['E01.mkv'])
    b = netdisk.submit_netdisk_fetch_job(owner=owner, folder='/sora', title='sora', files=['E01.mkv', 'E02.mkv'])
    a2 = netdisk.submit_netdisk_fetch_job(owner=owner, folder='/sora', title='sora', files=['E01.mkv'])
    assert a['payload']['files'] == ['E01.mkv']
    assert b['payload']['files'] == ['E01.mkv', 'E02.mkv']
    assert a['id'] != b['id'] and a['id'] == a2['id']
    first = netdisk.submit_netdisk_fetch_job(owner=owner, folder="/sora", title="sora", files=["A|B", "C"])
    second = netdisk.submit_netdisk_fetch_job(owner=owner, folder="/sora", title="sora", files=["A", "B|C"])
    exact = netdisk.submit_netdisk_fetch_job(owner=owner, folder="/sora ", title="sora", files=["E01.mkv "])
    assert first["id"] != second["id"]
    assert exact["payload"]["folder"] == "/sora "
    assert exact["payload"]["files"] == ["E01.mkv "]
    with pytest.raises(QuarkCliError, match='不能为空'):
        netdisk.submit_netdisk_fetch_job(owner=owner, folder='/sora', title='sora', files=[])


def test_cancel_request_roundtrip_and_locate(service, tmp_path):
    from job_domain_test_support import build_job_service

    jobs = build_job_service()
    runtime = SimpleNamespace(repository=service.repository, quark=service.runtime.quark,
                              jobs=jobs.capabilities(), test_settings=service.runtime.test_settings)
    netdisk = QuarkCliService(runtime)
    owner = {'id': 'owner-x'}
    job = netdisk.submit_netdisk_fetch_job(owner=owner, folder='/sora', title='sora files')
    located = netdisk.locate_running_netdisk_fetch(job_id='', owner_id='owner-x', is_admin=False)
    assert located is not None and located[0] == job['id'] and located[2] == 'owner-x'
    assert netdisk.locate_running_netdisk_fetch(job_id='', owner_id='other', is_admin=False) is None
    netdisk.write_cancel_request(job['id'], mode='files', files=['E01.mkv'])
    assert netdisk.read_cancel_request(job['id']) == {'mode': 'files', 'files': ['E01.mkv']}
    netdisk.clear_cancel_request(job['id'])
    assert netdisk.read_cancel_request(job['id']) == {}


def test_active_netdisk_fetches_exposes_files_for_single_episode_cancel(service, tmp_path):
    netdisk = _fetch_service(service, tmp_path)
    job = netdisk.submit_netdisk_fetch_job(
        owner={'id': 'u1'},
        folder='/sora',
        title='sora',
        files=['E01.mkv'],
    )
    rows = netdisk.active_netdisk_fetches(owner_id='u1', is_admin=False)
    assert rows and rows[0]['job_id'] == job['id']
    assert rows[0]['folder'] == '/sora'
    assert rows[0]['files'] == ['E01.mkv']
    assert netdisk.active_netdisk_fetches(owner_id='other', is_admin=False) == []


def test_primary_media_root_host_path_prefers_primary_enabled():
    from ab_monitor.capabilities.netdisk import primary_media_root_host_path

    roots = [
        {"id": 2, "host_path": "/mnt/library/Bangumi", "enabled": 1, "is_primary": 0},
        {"id": 1, "host_path": "/mnt/nas-download/Anime", "enabled": 1, "is_primary": 1},
        {"id": 3, "host_path": "/disabled", "enabled": 0, "is_primary": 0},
    ]
    assert primary_media_root_host_path(roots) == "/mnt/nas-download/Anime"
    assert primary_media_root_host_path([{"id": 1, "host_path": "", "enabled": 1, "is_primary": 1}]) == ""
    assert primary_media_root_host_path([]) == ""
    assert primary_media_root_host_path(None) == ""


@pytest.mark.parametrize("replace_before_intake", [False, True])
def test_run_netdisk_fetch_job_lands_under_fetch_output_root(service, tmp_path, monkeypatch, replace_before_intake):
    """取回落点必须是 fetch_output_root(媒体根 host_path, 可被片库扫描),
    而不是 download_root(qB 视角, 本容器未挂载→文件进可写层随重建丢失)。"""
    from job_domain_test_support import build_job_service

    media_root = tmp_path / "media-root"
    runtime = SimpleNamespace(
        repository=service.repository,
        quark=SimpleNamespace(
            configuration=service.runtime.quark.configuration,
            openlist_password=service.runtime.quark.openlist_password,
            safe_segment=lambda value: str(value),
            download_root=lambda: "/downloads",
            fetch_output_root=lambda: str(media_root),
        ),
        jobs=build_job_service().capabilities(),
        test_settings=service.runtime.test_settings,
    )
    netdisk = QuarkCliService(runtime)
    job = netdisk.submit_netdisk_fetch_job(owner={"id": "u1"}, folder="/sora", title="[VCB-Studio] Sora no Otoshimono")
    netdisk._webdav_list_dir = lambda _dir: [
        {"filename": "E01.mkv", "size": 4, "format_type": ""},
    ]
    netdisk._ensure_disk_space = lambda *_args, **_kwargs: None

    class FakeStream:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _size):
            return b"" if getattr(self, "done", False) else b"data"

    import urllib.request as _ur

    monkey_at = urllib.request.OpenerDirector.open
    monkey_patch_called = {}

    def fake_open(_self, request, **kwargs):
        monkey_patch_called["url"] = request.full_url
        stream = FakeStream()
        stream.done = False

        def read(size):
            if stream.done:
                return b""
            stream.done = True
            return b"data"

        stream.read = read
        return stream

    landed = media_root / "Sora no Otoshimono" / "E01.mkv"
    if replace_before_intake:
        fetch = netdisk.netdisk_fetch_to_dir

        def replace_after_fetch(*args, **kwargs):
            result = fetch(*args, **kwargs)
            replacement = tmp_path / "unrelated.mkv"
            replacement.write_bytes(b"fake")
            replacement.replace(landed)
            return result

        monkeypatch.setattr(netdisk, "netdisk_fetch_to_dir", replace_after_fetch)
    _ur.OpenerDirector.open = fake_open
    try:
        netdisk.run_netdisk_fetch_job(job["id"])
    finally:
        _ur.OpenerDirector.open = monkey_at
    assert landed.exists(), f"file must land directly under media root (no quark/ layer), got {monkey_patch_called}"
    finished = netdisk.jobs.queries.get(job["id"])
    assert finished is not None
    if replace_before_intake:
        assert landed.read_bytes() == b"fake"
        assert finished["status"] == "failed"
        return
    assert finished["status"] == "succeeded"
    metrics = finished["netdisk"]
    assert metrics["files_done"] == metrics["files_total"] == 1
    assert metrics["bytes_done"] == metrics["bytes_total"] == 4


class _ChunkStream:
    def __init__(self, chunks, *, status=200, content_length=None):
        self.chunks = list(chunks)
        self.status = status
        self.headers = {"Content-Length": str(content_length)} if content_length is not None else {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, _size):
        return self.chunks.pop(0) if self.chunks else b""


def test_webdav_download_keeps_part_and_never_finalizes_truncated_stream(service, tmp_path, monkeypatch):
    """断流只留 .part: 旧实现直接写终名, 10 字节只到 4 字节也算下载成功。"""
    import urllib.request

    out = tmp_path / "out"
    monkeypatch.setattr(urllib.request.OpenerDirector, "open",
                        lambda _self, request, **kwargs: _ChunkStream([b"0123"], content_length=10))
    with pytest.raises(IncompleteDownloadError):
        service._webdav_download("/sora/E01.mkv", str(out), expected_size=10)
    assert not (out / "E01.mkv").exists()
    assert next(out.glob("*.part")).read_bytes() == b"0123"


def test_webdav_download_resumes_part_with_range(service, tmp_path, monkeypatch):
    import urllib.request

    out = tmp_path / "out"
    out.mkdir()
    transfer = service._webdav_transfer("/sora/E01.mkv", str(out), 10)
    with transfer.open_part(0, {"ETag": '"original"'}) as stream:
        stream.write(b"0123")
    seen = {}

    def fake_open(_self, request, **kwargs):
        seen["range"] = request.headers.get("Range")
        seen["validator"] = request.headers.get("If-range")
        response = _ChunkStream([b"456789"], status=206, content_length=6)
        response.headers.update({"Content-Range": "bytes 4-9/10", "ETag": '"original"'})
        return response

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake_open)
    path = service._webdav_download("/sora/E01.mkv", str(out), expected_size=10)
    assert Path(path).read_bytes() == b"0123456789"
    assert seen == {"range": "bytes=4-", "validator": '"original"'}
    assert not transfer.part.exists()
    assert service._webdav_download("/sora/E01.mkv", str(out), expected_size=10) == path


@pytest.mark.parametrize("existing", [b"0123", b"0123456789", b"01234567890"])
def test_webdav_download_preserves_unowned_final_file(service, tmp_path, monkeypatch, existing):
    out = tmp_path / "out"
    out.mkdir()
    target = out / "E01.mkv"
    target.write_bytes(existing)
    def unexpected(*_args, **_kwargs):
        pytest.fail("existing unowned file should be checked before network access")
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", unexpected)
    with pytest.raises(ValueError, match="无法确认"):
        service._webdav_download("/sora/E01.mkv", str(out), expected_size=10)
    assert target.read_bytes() == existing


def test_quark_cli_download_uses_private_directory_and_checks_size(service, tmp_path, monkeypatch):
    name = "E01.mkv"
    contents = b"123"
    def cli(args, **_kwargs):
        assert "--overwrite" not in args
        staged = Path(args[args.index("--output-dir") + 1])
        assert staged != tmp_path
        (staged / name).write_bytes(contents)
        return []

    monkeypatch.setattr(service, "_run_cli", cli)
    with pytest.raises(IncompleteDownloadError):
        service.download_files([{"fid": "1", "file_name": name, "size": 4}], str(tmp_path))
    assert not (tmp_path / name).exists()
    contents = b"1234"
    receipts = {}
    assert service.download_files([{"fid": "1", "file_name": name, "size": 4}], str(tmp_path), receipts=receipts)
    assert (tmp_path / name).read_bytes() == contents
    assert receipts[str(tmp_path / name)][2] == len(contents)


def test_netdisk_fetch_reports_bytes_for_speed_eta(service, tmp_path, monkeypatch):
    service._webdav_collect_videos = lambda *_args, **_kwargs: [
        {"filename": "E01.mkv", "remote": "/sora/E01.mkv", "size": 10},
        {"filename": "E02.mkv", "remote": "/sora/E02.mkv", "size": 20},
    ]
    monkeypatch.setattr(service, "_ensure_disk_space", lambda *_args, **_kwargs: None)

    def fake_download(remote, output_dir, *, expected_size=0, stop=None, should_abort=None, on_bytes=None, expected_etag=""):
        target = Path(output_dir) / Path(remote).name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x" * int(expected_size))
        if on_bytes is not None:
            on_bytes(int(expected_size) // 2)
            on_bytes(int(expected_size))
        return str(target)

    monkeypatch.setattr(service, "_webdav_download", fake_download)
    calls: list[tuple[int, int, int, int]] = []

    def progress(done, total, _name, _current, *, bytes_done=0, bytes_total=0):
        calls.append((done, total, bytes_done, bytes_total))

    result = service.netdisk_fetch_to_dir("/sora", str(tmp_path / "out"), progress=progress)

    assert result["files_downloaded"] == 2 and result["total_videos"] == 2
    assert calls[-1] == (2, 2, 30, 30)
    assert any(done == 0 and total == 2 and bytes_done == 0 and bytes_total == 30 for done, total, bytes_done, bytes_total in calls)


def test_netdisk_fetch_fails_when_stream_stays_truncated(service, tmp_path, monkeypatch):
    """连续截断必须让取回失败并保留 .part, 而不是计入 files_downloaded。"""
    import urllib.request

    _stub_collect(service, [{"filename": "E01.mkv", "remote": "/sora/E01.mkv", "size": 10}])
    monkeypatch.setattr("ab_monitor.services.quark.time.sleep", lambda _seconds: None)
    calls = {"n": 0}

    def fake_open(_self, request, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return _ChunkStream([b"0123"], status=200, content_length=10)
        return _ChunkStream([], status=200, content_length=10)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake_open)
    out = tmp_path / "out"
    with pytest.raises(IncompleteDownloadError):
        service.netdisk_fetch_to_dir("/sora", str(out))
    assert not (out / "E01.mkv").exists()
    assert any(out.glob("*.part"))
    assert calls["n"] == 3


def test_collect_videos_recurses_all_subfolders_without_video_count_cap(service, monkeypatch):
    """顶层已有 64+ 视频时仍要下钻全部子目录(旧实现静默丢子目录)。"""
    root_rows = [{"filename": f"E{index:02d}.mkv", "size": 1, "format_type": ""} for index in range(64)]
    root_rows += [{"filename": f"dir{index}", "size": 0, "format_type": ""} for index in range(10)]

    def list_dir(path):
        if path == "/":
            return root_rows
        return [{"filename": f"X{Path(path).name}.mkv", "size": 1, "format_type": ""}]

    monkeypatch.setattr(service, "_webdav_list_dir", list_dir)
    videos = service._webdav_collect_videos("/")
    assert len(videos) == 64 + 10


def test_run_netdisk_fetch_job_reports_truncated_download_as_failed(service, tmp_path, monkeypatch):
    """任务层语义: 截断文件最终必须 failed + 续传提示, 不能完成。"""
    import urllib.request

    from job_domain_test_support import build_job_service, read_job_rows

    media_root = tmp_path / "media-root"
    jobs_service = build_job_service()
    runtime = SimpleNamespace(
        repository=service.repository,
        quark=SimpleNamespace(
            configuration=service.runtime.quark.configuration,
            openlist_password=service.runtime.quark.openlist_password,
            safe_segment=lambda value: str(value),
            download_root=lambda: "/downloads",
            fetch_output_root=lambda: str(media_root),
        ),
        jobs=jobs_service.capabilities(),
        test_settings=service.runtime.test_settings,
    )
    netdisk = QuarkCliService(runtime)
    job = netdisk.submit_netdisk_fetch_job(owner={"id": "u1"}, folder="/sora", title="Show")
    netdisk._webdav_list_dir = lambda _dir: [{"filename": "E01.mkv", "size": 10, "format_type": ""}]
    monkeypatch.setattr("ab_monitor.services.quark.time.sleep", lambda _seconds: None)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open",
                        lambda _self, request, **kwargs: _ChunkStream([b"0123"], content_length=10))
    netdisk.run_netdisk_fetch_job(job["id"])
    rows = read_job_rows(jobs_service)
    row = rows[job["id"]]
    assert row["status"] == "failed"
    assert "未完成" in row["message"] and ".part" in row["message"]
    assert not (media_root / "Show" / "E01.mkv").exists()


def test_netdisk_fetch_rejects_insufficient_disk_space(service, tmp_path, monkeypatch):
    """盘面不足时在下载前失败, 不制造半截文件。"""
    _stub_collect(service, [{"filename": "E01.mkv", "remote": "/sora/E01.mkv", "size": 10_000_000}])
    monkeypatch.setattr("ab_monitor.services.quark.shutil.disk_usage", lambda _path: SimpleNamespace(free=1024))
    with pytest.raises(QuarkCliError, match="磁盘空间不足"):
        service.netdisk_fetch_to_dir("/sora", str(tmp_path / "out"))
    assert not (tmp_path / "out" / "E01.mkv").exists()


def _webdav_mount_xml(path: str = '/dav/quark-tv') -> bytes:
    return f'''<d:multistatus xmlns:d="DAV:">
    <d:response><d:href>{path}/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>
    <d:response><d:href>{path}/E01.mkv</d:href><d:propstat><d:prop><d:getcontentlength>1024</d:getcontentlength><d:getcontenttype>video/x-matroska</d:getcontenttype></d:prop></d:propstat></d:response>
    </d:multistatus>'''.encode()


def _openlist_mount_handler(service, monkeypatch, *, mount_path: str, init_base: str, status: str = 'work'):
    seed(
        service,
        quark_webdav_base=init_base,
        quark_openlist_base='http://10.220.110.35:5244',
        quark_openlist_admin_password='pw-secret',
        quark_tv_refresh_token='refresh-secret',
        quark_tv_device_id='device-secret',
        quark_tv_query_token='query-secret',
    )
    calls: list[str] = []
    propfinds: list[str] = []
    xml = _webdav_mount_xml(f'/dav{mount_path}')

    def opener(_self, req, **kwargs):
        url = req.full_url
        if url.endswith('/api/auth/login'):
            calls.append('login')
            return io.BytesIO(json.dumps({'code': 200, 'data': {'token': 'jwt'}}).encode())
        if '/api/admin/storage/list' in url:
            calls.append('storage-list')
            return io.BytesIO(json.dumps({'code': 200, 'data': {
                'content': [{
                    'id': 1, 'mount_path': mount_path, 'driver': 'QuarkTV',
                    'status': status, 'disabled': False, 'addition': '{}',
                }],
                'total': 1,
            }}).encode())
        if '/api/admin/storage/update' in url:
            calls.append('storage-update')
            return io.BytesIO(json.dumps({'code': 200, 'message': 'ok'}).encode())
        if '/api/admin/storage/get' in url:
            calls.append('storage-get')
            return io.BytesIO(json.dumps({'code': 200, 'data': {
                'status': 'work', 'disabled': False, 'addition': '{}',
            }}).encode())
        if req.get_method() == 'PROPFIND':
            propfinds.append(url)
            if url == init_base.rstrip('/') + '/':
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, io.BytesIO(b''))
            response = io.BytesIO(xml)
            response.status = 207
            return response
        raise AssertionError(f'unexpected request {req.get_method()} {url}')

    monkeypatch.setattr('urllib.request.OpenerDirector.open', opener)
    return calls, propfinds


def test_webdav_404_repairs_default_dav_base_to_openlist_mount(service, monkeypatch):
    """默认 /dav 或旧路径 404 时, 自动发现 /quark-tv 挂载并持久化正确 base。"""
    calls, propfinds = _openlist_mount_handler(
        service, monkeypatch,
        mount_path='/quark-tv',
        init_base='http://10.220.110.35:5244/dav',
    )

    rows = service._webdav_list_dir('/')

    assert [row['filename'] for row in rows] == ['E01.mkv']
    # 默认 /dav 先用现有 WebDAV 凭据探测规范挂载, 不需要管理员密码。
    assert calls == []
    assert propfinds == [
        'http://10.220.110.35:5244/dav/',
        'http://10.220.110.35:5244/dav/',
        'http://10.220.110.35:5244/dav/quark-tv/',
        'http://10.220.110.35:5244/dav/quark-tv/',
    ]
    assert service.settings().webdav_base == 'http://10.220.110.35:5244/dav/quark-tv'


def test_webdav_404_repairs_renamed_mount_path(service, monkeypatch):
    calls, propfinds = _openlist_mount_handler(
        service, monkeypatch,
        mount_path='/quark-v2',
        init_base='http://10.220.110.35:5244/dav/quark-tv',
    )

    rows = service._webdav_list_dir('/')

    assert [row['filename'] for row in rows] == ['E01.mkv']
    assert calls[:2] == ['login', 'storage-list']
    # 触发修复的调用方已见到 404, 即使 OpenList 报 work 也要强制重推一次。
    assert 'storage-update' in calls and 'storage-get' in calls
    assert propfinds[-1] == 'http://10.220.110.35:5244/dav/quark-v2/'
    assert service.settings().webdav_base == 'http://10.220.110.35:5244/dav/quark-v2'


def test_webdav_default_dav_base_probes_canonical_mount_without_admin(service, monkeypatch):
    """默认 /dav 404 时用现有 WebDAV 凭据探测 /dav/quark-tv, 不依赖 OpenList 管理员密码。"""
    seed(service, quark_webdav_base='http://10.220.110.35:5244/dav')
    xml = _webdav_mount_xml('/dav/quark-tv')
    seen: list[str] = []

    def opener(_self, req, **kwargs):
        if req.get_method() != 'PROPFIND':
            raise AssertionError('unexpected non-PROPFIND request')
        seen.append(req.full_url)
        if req.full_url == 'http://10.220.110.35:5244/dav/':
            raise urllib.error.HTTPError(req.full_url, 404, 'Not Found', {}, io.BytesIO(b''))
        response = io.BytesIO(xml)
        response.status = 207
        return response

    monkeypatch.setattr('urllib.request.OpenerDirector.open', opener)
    rows = service._webdav_list_dir('/')

    assert [row['filename'] for row in rows] == ['E01.mkv']
    assert service.settings().webdav_base == 'http://10.220.110.35:5244/dav/quark-tv'
    assert seen[0] == 'http://10.220.110.35:5244/dav/'
    assert any(url.startswith('http://10.220.110.35:5244/dav/quark-tv/') for url in seen[1:])


def test_webdav_404_without_openlist_admin_password_is_actionable(service, monkeypatch):
    seed(service, quark_webdav_base='http://10.220.110.35:5244/dav')

    def not_found(_self, req, **kwargs):
        raise urllib.error.HTTPError(req.full_url, 404, 'Not Found', {}, io.BytesIO(b''))

    monkeypatch.setattr('urllib.request.OpenerDirector.open', not_found)
    with pytest.raises(QuarkCliError) as excinfo:
        service._webdav_list_dir('/')
    message = str(excinfo.value)
    assert 'HTTP 404' in message and '自动修复失败' in message and '管理密码' in message


def test_subfolder_404_does_not_trigger_openlist_repair(service, monkeypatch):
    seed(service, quark_webdav_base='http://10.220.110.35:5244/dav/quark-tv')
    calls: list[str] = []

    def not_found(_self, req, **kwargs):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 404, 'Not Found', {}, io.BytesIO(b''))

    monkeypatch.setattr('urllib.request.OpenerDirector.open', not_found)
    with pytest.raises(QuarkCliError, match='HTTP 404'):
        service._webdav_list_dir('/missing')
    assert len(calls) == 1


def test_netdisk_search_skips_stale_subfolder_404(service, monkeypatch):
    seed(service, quark_webdav_base='http://127.0.0.1:5244/dav/quark-tv')

    def list_dir(path: str):
        if path == '/':
            return [{'filename': '天降之物', 'is_dir': True, 'size': 0, 'format_type': ''}]
        raise QuarkCliError('OpenList WebDAV 请求失败（HTTP 404）')

    monkeypatch.setattr(service, '_webdav_list_dir', list_dir)
    assert service.find_netdisk_dirs('天降之物') == []


def test_netdisk_search_surfaces_repair_failure_instead_of_empty(service, monkeypatch):
    seed(service, quark_webdav_base='http://10.220.110.35:5244/dav')

    def fail(*, force_refresh: bool = False):
        assert force_refresh is True
        raise QuarkCliError('OpenList WebDAV 挂载自动修复失败：QuarkTV 尚未就绪')

    monkeypatch.setattr(service, 'repair_webdav_mount', fail)
    with pytest.raises(QuarkCliError, match='自动修复失败'):
        service.find_netdisk_dirs('天降之物')


def test_webdav_mount_child_404_repairs_and_retries_new_root(service, monkeypatch):
    seed(service, quark_webdav_base='http://10.220.110.35:5244/dav')
    xml = _webdav_mount_xml('/dav/quark-tv')
    calls: list[tuple[str, str]] = []

    def fake_request(path, *, method='GET', timeout=60, headers=None, base=None):
        target = (base or service.settings().webdav_base).rstrip('/')
        calls.append((target, path))
        if target.endswith('/dav') and path == '/quark-tv/':
            return 404, b''
        if target.endswith('/dav/quark-tv') and path == '/':
            return 207, xml
        raise AssertionError(f'unexpected request {target} {path}')

    repaired: list[bool] = []

    def fake_repair(*, force_refresh: bool = False):
        repaired.append(force_refresh)
        service._persist_services({'quark_webdav_base': 'http://10.220.110.35:5244/dav/quark-tv'})
        return {'ok': True, 'base': 'http://10.220.110.35:5244/dav/quark-tv',
                'mount': '/quark-tv', 'driver': 'QuarkTV'}

    monkeypatch.setattr(service, '_webdav_request', fake_request)
    monkeypatch.setattr(service, 'repair_webdav_mount', fake_repair)
    rows = service._webdav_list_dir('/quark-tv')

    assert [row['filename'] for row in rows] == ['E01.mkv']
    assert repaired == [True]
    assert calls[-1] == ('http://10.220.110.35:5244/dav/quark-tv', '/')
    assert service.settings().webdav_base.endswith('/dav/quark-tv')


def test_netdisk_browse_repairs_root_base_before_listing(service, monkeypatch):
    seed(service, quark_webdav_base='http://10.220.110.35:5244/dav')
    repaired: list[bool] = []

    def fake_repair(*, force_refresh: bool = False):
        repaired.append(force_refresh)
        service._persist_services({'quark_webdav_base': 'http://10.220.110.35:5244/dav/quark-tv'})
        return {'ok': True, 'base': 'http://10.220.110.35:5244/dav/quark-tv',
                'mount': '/quark-tv', 'driver': 'QuarkTV'}

    monkeypatch.setattr(service, 'repair_webdav_mount', fake_repair)
    monkeypatch.setattr(service, '_webdav_list_dir', lambda _dir: [
        {'filename': '文件', 'is_dir': True, 'size': 0},
    ])
    result = service.list_netdisk_entries('/quark-tv')

    assert repaired == [True]
    # 旧挂载名不是用户目录; 修复后应浏览真实网盘根。
    assert result['folder'] == '/'
    assert result['entries'][0]['name'] == '文件'


def test_webdav_404_refreshes_disabled_quarktv_storage(service, monkeypatch):
    """存储状态非 work 时用已存 TV 令牌自动 update 驱动, 再重试 WebDAV。"""
    seed(
        service,
        quark_webdav_base='http://10.220.110.35:5244/dav/quark-tv',
        quark_openlist_base='http://10.220.110.35:5244',
        quark_openlist_admin_password='pw-secret',
        quark_tv_refresh_token='refresh-secret',
        quark_tv_device_id='device-secret',
        quark_tv_query_token='query-secret',
    )
    calls: list[str] = []
    propfinds: list[str] = []
    updates: list[dict[str, object]] = []
    xml = _webdav_mount_xml('/dav/quark-tv')

    def opener(_self, req, **kwargs):
        url = req.full_url
        if url.endswith('/api/auth/login'):
            calls.append('login')
            return io.BytesIO(json.dumps({'code': 200, 'data': {'token': 'jwt'}}).encode())
        if '/api/admin/storage/list' in url:
            calls.append('storage-list')
            return io.BytesIO(json.dumps({'code': 200, 'data': {
                'content': [{
                    'id': 1, 'mount_path': '/quark-tv', 'driver': 'QuarkTV',
                    'status': 'error', 'disabled': True, 'addition': '{}',
                }], 'total': 1,
            }}).encode())
        if '/api/admin/storage/update' in url:
            calls.append('storage-update')
            updates.append(json.loads(req.data))
            return io.BytesIO(json.dumps({'code': 200, 'message': 'ok'}).encode())
        if '/api/admin/storage/get' in url:
            calls.append('storage-get')
            return io.BytesIO(json.dumps({'code': 200, 'data': {
                'status': 'work', 'disabled': False, 'addition': '{}',
            }}).encode())
        if req.get_method() == 'PROPFIND':
            propfinds.append(url)
            if len(propfinds) == 1:
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, io.BytesIO(b''))
            response = io.BytesIO(xml)
            response.status = 207
            return response
        raise AssertionError(f'unexpected request {req.get_method()} {url}')

    monkeypatch.setattr('urllib.request.OpenerDirector.open', opener)
    rows = service._webdav_list_dir('/')

    assert [row['filename'] for row in rows] == ['E01.mkv']
    assert 'storage-update' in calls
    # 手动停用/驱动报错后必须重新启用并标记 work, 否则 WebDAV 永远 404。
    assert updates and updates[0]['disabled'] is False and updates[0]['status'] == 'work'
    assert propfinds[-1] == 'http://10.220.110.35:5244/dav/quark-tv/'


def test_webdav_receipt_is_bound_to_the_listed_remote_version(service, tmp_path, monkeypatch):
    out = tmp_path / "out"
    requests = []

    def open_response(_self, request, **_kwargs):
        requests.append(request)
        response = _ChunkStream([b"0123456789"], content_length=10)
        response.headers["ETag"] = '"first"'
        return response

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_response)
    target = Path(service._webdav_download("/series/E01.mkv", str(out), expected_size=10, expected_etag='"first"'))
    assert requests[0].headers["If-match"] == '"first"'
    with pytest.raises(ValueError, match="无法确认"):
        service._webdav_download("/series/E01.mkv", str(out), expected_size=10, expected_etag='"second"')
    assert len(requests) == 1
    assert target.read_bytes() == b"0123456789"


def test_webdav_rejects_equal_output_names_across_remote_directories(service, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "_webdav_collect_videos", lambda *_args, **_kwargs: [
        {"remote": "/Show/A/E01.mkv", "filename": "E01.mkv", "size": 10},
        {"remote": "/Show/B/e01.mkv", "filename": "e01.mkv", "size": 10},
    ])
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="重名"):
        service.netdisk_fetch_to_dir("/Show", str(out))
    assert not out.exists()


def test_webdav_retry_reports_relocated_file_without_network(service, tmp_path, monkeypatch):
    collection = tmp_path / "Collection"
    names = ("Example Saga - 01.mkv", "Example Saga II - 01.mkv")
    requests = []

    def download(_self, request, **_kwargs):
        requests.append(request)
        return _ChunkStream([b"data"], content_length=4)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", download)
    result = {"files": [
        service._webdav_download(f"/Series/{name}", str(collection), expected_size=4) for name in names
    ]}
    receipts = {}
    for name in names:
        service._webdav_transfer(f"/Series/{name}", str(collection), 4).collect_completion(receipts)
    service._finish_local_fetch(str(tmp_path), str(collection), result, lambda: None, receipts)
    expected = [str(tmp_path / work / name) for work, name in zip(("Example Saga", "Example Saga II"), names, strict=True)]
    assert result["files"] == expected
    assert result["output_dirs"] == sorted(str(Path(path).parent) for path in expected)
    assert service._webdav_download(f"/Series/{names[0]}", str(collection), expected_size=4) == expected[0]
    assert not any(collection.glob("*.mkv"))
    collection.mkdir(exist_ok=True)
    (collection / names[0]).write_bytes(b"fake")
    assert service._webdav_download(f"/Series/{names[0]}", str(collection), expected_size=4) == expected[0]
    assert (collection / names[0]).read_bytes() == b"fake"
    assert len(requests) == 2
