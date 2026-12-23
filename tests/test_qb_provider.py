from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from runtime_test_support import graph_for


def test_qb_provider_owns_requests_and_replays_baseline(tmp_path: Path) -> None:
    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import Clock, scenarios

    def factory(config, transport):
        return QbClient(configuration=config, credentials=QbCredentialsFile(config), save_paths=QbPathAliases(config),
                        transport=transport, clock=Clock(), boundary_factory=lambda: 'fixture-boundary')

    fixture = json.loads((Path(__file__).parent / 'fixtures/qb_parity_transcript.json').read_text())
    assert scenarios(factory, tmp_path) == fixture


def test_qb_provider_import_source_and_rules_are_independent(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from test_qb_provider import test_qb_provider_owns_requests_and_replays_baseline
test_qb_provider_owns_requests_and_replays_baseline(Path(sys.argv[1]))
from ab_monitor.integrations.qb import QbClient
assert Path(inspect.getfile(QbClient)).resolve() == Path(sys.argv[2]).resolve()
assert 'ab_bangumi_monitor' not in sys.modules
assert 'ab_monitor_legacy_core' not in sys.modules
'''
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(root / 'backend'), str(root / 'tests')]))
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), str(root / 'backend/ab_monitor/integrations/qb.py')],
                            env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_cancel_after_login_response_does_not_mark_authenticated_and_closes_body(tmp_path: Path) -> None:
    import io

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import configuration

    canceled = False

    class Response(io.BytesIO):
        def read(self, *args):
            nonlocal canceled
            canceled = True
            return super().read(*args)

    response = Response(b'Ok.')

    class Transport:
        def open(self, request, *, timeout):
            return response

    def check():
        if canceled:
            raise InterruptedError('execution lost while reading')

    config = configuration(tmp_path)
    client = QbClient(configuration=config, credentials=QbCredentialsFile(config), save_paths=QbPathAliases(config), transport=Transport())
    with external_execution(check):
        try:
            with pytest.raises(InterruptedError):
                client.torrents()
        finally:
            canceled = False
    assert client.authed_at == 0
    assert response.closed


def test_canceled_authenticated_client_does_not_submit_mutation(tmp_path: Path) -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import Clock, Transport, configuration

    config = configuration(tmp_path)
    transport = Transport([])
    client = QbClient(configuration=config, credentials=QbCredentialsFile(config), save_paths=QbPathAliases(config), transport=transport, clock=Clock())
    client.authed_at = 1000
    armed = False

    def check():
        if armed:
            raise InterruptedError('canceled mutation')

    with external_execution(check):
        armed = True
        try:
            with pytest.raises(InterruptedError):
                client.delete('hash', True)
        finally:
            armed = False
    assert transport.calls == []


def test_runtime_qb_rebuild_uses_independent_provider_and_current_configuration(tmp_path: Path, monkeypatch) -> None:
    import inspect

    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.integrations.qb import QbClient
    from qb_parity_scenarios import Transport
    from test_modern_architecture import config_for

    monkeypatch.setenv('AB_MONITOR_AB_CONFIG', str(tmp_path / 'missing-fixture-config.json'))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.configuration.patch_services({'qb_username': 'fixture-user', 'qb_password': 'fixture-password'})
        runtime.refresh_clients()
        current = graph_for(runtime).clients.qb
        assert isinstance(current, QbClient)
        assert inspect.getfile(current.torrents).endswith('integrations/qb.py')
        transport = Transport([b'Ok.', b'[{"hash":"before"}]'])
        current.opener = transport
        assert runtime.episode_queue.qb.torrents()[0]['hash'] == 'before'
        runtime.configuration.patch_services({'qb_url': 'http://changed.example.test'})
        runtime.refresh_clients()
        rebuilt = graph_for(runtime).clients.qb
        assert rebuilt is not current
        replacement = Transport([b'Ok.', b'[{"hash":"after"}]'])
        rebuilt.opener = replacement
        assert runtime.episode_queue.qb.torrents()[0]['hash'] == 'after'
        assert all(call['url'].startswith('http://changed.example.test') for call in replacement.calls)
    finally:
        runtime.close()


def test_login_lost_during_response_close_cannot_set_auth_cache(tmp_path: Path) -> None:
    import io

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import Clock, configuration

    canceled = False

    class Response(io.BytesIO):
        def close(self):
            nonlocal canceled
            super().close()
            canceled = True

    class Transport:
        def open(self, request, *, timeout):
            return Response(b'Ok.')

    def check():
        if canceled:
            raise InterruptedError('lost during close')

    config = configuration(tmp_path)
    client = QbClient(configuration=config, credentials=QbCredentialsFile(config), save_paths=QbPathAliases(config), transport=Transport(), clock=Clock())
    with external_execution(check):
        try:
            with pytest.raises(InterruptedError):
                client.login()
        finally:
            canceled = False
    assert client.authed_at == 0


def test_canceled_existing_empty_alias_cannot_mount(tmp_path: Path, monkeypatch) -> None:
    import hashlib

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations import qb_paths
    from qb_parity_scenarios import configuration

    config = configuration(tmp_path)
    value = '/downloads/示例'
    slug = 'path-' + hashlib.sha1(value.encode()).hexdigest()[:16]
    (tmp_path / '.qb-aliases' / slug).mkdir(parents=True)
    mounted = []
    canceled = False

    def compare(left, right):
        nonlocal canceled
        canceled = True
        return False

    monkeypatch.setattr(qb_paths, 'path_samefile', compare)

    def check():
        if canceled:
            raise InterruptedError('lost while inspecting alias')

    service = qb_paths.QbPathAliases(config, mount=lambda *args: mounted.append(args) or True)
    with external_execution(check):
        try:
            with pytest.raises(InterruptedError):
                service.resolve(value)
        finally:
            canceled = False
    assert mounted == []


def test_native_transport_keeps_cookie_reuses_login_and_refreshes_after_ttl(tmp_path: Path, monkeypatch) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import configuration

    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == '/api/v2/auth/login'
            calls.append(('login', self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response(200)
            self.send_header('Set-Cookie', 'SID=fixture-session; Path=/')
            self.end_headers()
            self.wfile.write(b'Ok.')

        def do_GET(self):
            calls.append(('query', self.headers.get('Cookie')))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'[]')

        def log_message(self, *args):
            pass

    class Clock:
        now = 1000.0

        def time(self):
            return self.now

    # Ambient proxy settings must not route qB traffic outside its direct transport.
    monkeypatch.setenv('http_proxy', 'http://127.0.0.1:1')
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:1')
    monkeypatch.setenv('no_proxy', '')
    monkeypatch.setenv('NO_PROXY', '')
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        config = configuration(tmp_path)
        config.qb_url = f'http://127.0.0.1:{server.server_port}'
        clock = Clock()
        client = QbClient(configuration=config, credentials=QbCredentialsFile(config), save_paths=QbPathAliases(config), clock=clock)
        assert client.torrents() == []
        clock.now += 299
        assert client.torrents() == []
        clock.now += 1
        assert client.torrents() == []
        assert [kind for kind, _ in calls] == ['login', 'query', 'query', 'login', 'query']
        assert all(value == 'SID=fixture-session' for kind, value in calls if kind == 'query')
        assert client.authed_at == 1300
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_alias_symlink_target_is_relative_and_portable(tmp_path: Path) -> None:
    """别名符号链接必须用相对目标: qB 容器里通常没有宿主机绝对前缀, 绝对目标
    会让真实 qB 拒绝该 savepath(生产 2026-10-19 已发生, 靠手工 setLocation 兜底)。"""
    import hashlib
    import shutil

    from ab_monitor.integrations import qb_paths
    from qb_parity_scenarios import configuration

    config = configuration(tmp_path)
    service = qb_paths.QbPathAliases(config)
    value = '/downloads/示例'
    slug = 'path-' + hashlib.sha1(value.encode('utf-8')).hexdigest()[:16]
    alias_returned = service.resolve(value)
    assert alias_returned == f'/downloads/.qb-aliases/{slug}'
    alias_path = tmp_path / '.qb-aliases' / slug
    assert alias_path.is_symlink()
    target = os.readlink(alias_path)
    assert not target.startswith('/'), target
    # 把整棵树(含符号链接)复制到另一个前缀模拟 qB 容器的挂载视图: 相对目标仍可解析。
    remounted = tmp_path.parent / (tmp_path.name + '-remounted')
    shutil.copytree(tmp_path, remounted, symlinks=True)
    try:
        assert (remounted / '.qb-aliases' / slug).resolve() == (remounted / '示例').resolve()
    finally:
        shutil.rmtree(remounted, ignore_errors=True)


def test_alias_preserves_trailing_space_in_target_directory(tmp_path: Path) -> None:
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from ab_monitor.rules.paths import save_path_matches
    from qb_parity_scenarios import configuration

    config = configuration(tmp_path)
    paths = QbPathAliases(config)
    ascii_path = "/downloads/Show "
    assert paths.resolve(ascii_path) == ascii_path
    padded, plain = "/downloads/示例 ", "/downloads/示例"
    padded_alias = paths.resolve(padded)
    plain_alias = paths.resolve(plain)
    assert padded_alias and padded_alias != plain_alias
    assert (tmp_path / padded_alias.removeprefix("/downloads/")).resolve() == tmp_path / "示例 "
    assert save_path_matches(config, padded_alias, padded)
    assert not save_path_matches(config, padded_alias, plain)


@pytest.mark.parametrize("prefix", ["/media-qb", "/downloads/primary"])
def test_primary_root_path_is_used_by_runtime_upload_and_catalog_mapping(tmp_path: Path, prefix: str) -> None:
    from ab_monitor.main import create_app
    from ab_monitor.rules.paths import host_path_from_container, qb_file_entries
    from fastapi.testclient import TestClient
    from test_modern_architecture import config_for

    media = (tmp_path / "primary").resolve()
    media.mkdir()
    origin = {"Origin": "http://testserver"}
    with TestClient(create_app(config_for(tmp_path)), base_url=origin["Origin"]) as client:
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "fixture-password-123",
        }).is_success
        runtime = client.app.state.runtime
        library = runtime.media_library
        [primary] = library.repository.list_roots()
        library.repository.patch_root(primary["id"], {"host_path": str(media), "downloader_path": "/downloads"})
        library.apply_primary_to_runtime(sync_external=False)
        updated = client.patch(f"/api/v1/media-roots/{primary['id']}", headers=origin, json={
            "downloader_path": prefix,
        })
        assert updated.is_success, updated.text

        graph = graph_for(runtime)
        path = prefix + "/Show/EP01.mkv"
        assert host_path_from_container(graph.settings, path) == media / "Show" / "EP01.mkv"
        assert graph.upload_execution._host_path(path) == media / "Show" / "EP01.mkv"
        [entry] = qb_file_entries(graph.settings, {"save_path": prefix + "/Show"}, [
            {"name": "EP01.mkv", "size": 11, "progress": 1.0, "index": 0},
        ])
        assert Path(entry["_host_path"]) == media / "Show" / "EP01.mkv"

        other = tmp_path / "other"
        other.mkdir()
        duplicate = client.post("/api/v1/media-roots", headers=origin, json={
            "name": "Conflicting mapping", "host_path": str(other), "downloader_path": prefix,
        })
        assert duplicate.status_code == 400 and "qB 容器路径" in duplicate.json()["message"]
        paused_path = tmp_path / "paused"
        paused_path.mkdir()
        paused = library.repository.create_root({
            "name": "Other archived media", "host_path": str(paused_path), "downloader_path": prefix, "enabled": False,
        })
        reenable = client.patch(f"/api/v1/media-roots/{paused['id']}", headers=origin, json={"enabled": True})
        assert reenable.status_code == 400 and not library.repository.get_root(paused["id"])["enabled"]

        # A legacy secondary root may claim the same qB prefix.
        legacy = library.repository.create_root({
            "name": "Old secondary mapping", "host_path": str(other),
            "downloader_path": prefix,
        })
        assert client.patch(f"/api/v1/media-roots/{legacy['id']}", headers=origin, json={"name": "Legacy"}).is_success
        assert host_path_from_container(graph.catalog_builder.config(), path) == media / "Show" / "EP01.mkv"
        assert host_path_from_container(graph.settings, "/downloads/Legacy/EP02.mkv") == media / "Legacy" / "EP02.mkv"


def test_unicode_alias_uses_configured_qb_root_and_resolves_inside_host_tree(tmp_path: Path) -> None:
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from ab_monitor.rules.paths import host_path_from_container, save_path_matches
    from qb_parity_scenarios import configuration

    config = configuration(tmp_path)
    config.downloader_path = "/media-qb"
    source = "/media-qb/示例 "
    alias = QbPathAliases(config).resolve(source)
    assert alias.startswith("/media-qb/.qb-aliases/")
    assert host_path_from_container(config, alias) == tmp_path / "示例 "
    assert save_path_matches(config, alias, source)
    assert not save_path_matches(config, alias, source.rstrip())


def test_explicit_host_alias_is_not_translated_again_under_the_configured_root(tmp_path: Path) -> None:
    from ab_monitor.rules.paths import host_path_from_container
    from qb_parity_scenarios import configuration

    config = configuration(tmp_path / "primary-host")
    config.downloader_path = str(tmp_path)
    archive = tmp_path / "other-host"
    config.path_aliases = {"/archive": str(archive), "/legacy": "/downloads/Legacy"}
    assert host_path_from_container(config, "/archive/Show.mkv") == archive / "Show.mkv"
    assert host_path_from_container(config, "/legacy/Show.mkv") == config.downloads_host / "Legacy" / "Show.mkv"


def test_existing_absolute_alias_is_relinked_relative(tmp_path: Path) -> None:
    """存量绝对目标符号链接在下次 resolve 时原子改写为相对目标。"""
    import hashlib

    from ab_monitor.integrations import qb_paths
    from qb_parity_scenarios import configuration

    config = configuration(tmp_path)
    value = '/downloads/示例'
    slug = 'path-' + hashlib.sha1(value.encode('utf-8')).hexdigest()[:16]
    target_dir = tmp_path / '示例'
    target_dir.mkdir(parents=True)
    alias_root = tmp_path / '.qb-aliases'
    alias_root.mkdir()
    alias_path = alias_root / slug
    alias_path.symlink_to(target_dir, target_is_directory=True)  # 旧机制: 绝对目标
    assert os.readlink(alias_path).startswith('/')

    service = qb_paths.QbPathAliases(config)
    assert service.resolve(value) == f'/downloads/.qb-aliases/{slug}'
    assert not os.readlink(alias_path).startswith('/')
    assert alias_path.resolve() == target_dir.resolve()


def test_qb_rejects_invalid_torrent_before_resolving_save_path(tmp_path: Path) -> None:
    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import Transport, configuration
    from upload_planning_parity_scenarios import encode

    config = configuration(tmp_path)
    for content in (
        b"<html>error</html>",
        b"d4:infod6:lengthi1e4:name2:..ee",
        b"d4:infod6:lengthi1e4:name5:a.mkv4:name5:b.mkvee",
        b"d4:infod6:lengthi1e4:name5:a.mkvee" + b"trailing",
        encode({b"info": {b"name": b"Show", b"files": [
            {b"length": 1, b"path": [b"a.mkv"], b"path.utf-8": [b"one.mkv"]},
            {b"length": 1, b"path": [b"a.mkv"], b"path.utf-8": [b"two.mkv"]},
        ]}}),
    ):
        transport = Transport([b"Ok.", b"Ok."])
        client = QbClient(configuration=config, credentials=QbCredentialsFile(config),
                          save_paths=QbPathAliases(config), transport=transport)
        with pytest.raises(ValueError, match="torrent"):
            client.add_torrent_bytes(content, "source.torrent", "/downloads/示例")
        assert transport.calls == []
        assert not (tmp_path / "示例").exists()


def test_qb_accepts_safe_v1_v2_and_hybrid_download_layouts(tmp_path: Path) -> None:
    import hashlib

    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from ab_monitor.rules.torrent_metadata import verify_torrent_source
    from qb_parity_scenarios import Transport, configuration
    from upload_planning_parity_scenarios import encode

    config = configuration(tmp_path)
    v1 = {b"name": b"a.mkv", b"length": 1, b"pieces": b"x" * 20, b"piece length": 16384}
    v2_fields = {
        b"meta version": 2,
        b"file tree": {b"a.mkv": {b"": {b"length": 1, b"pieces root": b"x" * 32}}},
    }
    for info, expect_v1, expect_v2 in (
        (v1, True, False),
        ({b"name": b"Title", b"piece length": 16384, **v2_fields}, False, True),
        ({**v1, **v2_fields}, True, True),
    ):
        info_bytes = encode(info)
        content = encode({b"info": info, **({b"piece layers": {}} if expect_v2 else {})})
        v1_hash = hashlib.sha1(info_bytes, usedforsecurity=False).hexdigest() if expect_v1 else None
        v2_hash = hashlib.sha256(info_bytes).hexdigest() if expect_v2 else None
        metadata = verify_torrent_source(content, v1_hash, v2_hash)
        assert metadata.v1_hash == v1_hash and metadata.v2_hash == v2_hash
        assert metadata.qb_id == (v2_hash[:40] if v2_hash else v1_hash)
        assert metadata.entries == [{"path": "a.mkv", "size": 1}]

        transport = Transport([b"Ok.", b"Ok."])
        client = QbClient(configuration=config, credentials=QbCredentialsFile(config),
                          save_paths=QbPathAliases(config), transport=transport)
        assert client.add_torrent_bytes(content, "source.torrent", "/downloads/Show") == "Ok."
        assert transport.calls[-1]["url"].endswith("/torrents/add")
        assert content.hex() in transport.calls[-1]["body"]


def test_qb_trial_tag_is_part_of_add_and_can_be_removed_separately(tmp_path: Path) -> None:
    from urllib.parse import parse_qs

    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import Transport, configuration

    config = configuration(tmp_path)
    transport = Transport([b"Ok.", b"Ok.", b"Ok.", b""])
    qb = QbClient(configuration=config, credentials=QbCredentialsFile(config),
                  save_paths=QbPathAliases(config), transport=transport)
    tag = "aniplayer-trial-fixture"
    qb.add_url("magnet:?xt=urn:btih:" + "a" * 40, "/downloads/Show", tag=tag)
    qb.add_torrent_bytes(b"d4:infod6:lengthi1e4:name8:Show.mkvee", "source.torrent", "/downloads/Show", tag=tag)
    qb.delete_tag_definition(tag)
    magnet_request, torrent_request, clear_request = transport.calls[1:]
    assert parse_qs(bytes.fromhex(magnet_request["body"]).decode())["tags"] == [tag]
    body = bytes.fromhex(torrent_request["body"])
    assert b'name="tags"\r\n\r\n' + tag.encode() + b"\r\n" in body
    assert clear_request["url"].endswith("/torrents/deleteTags")
    assert parse_qs(bytes.fromhex(clear_request["body"]).decode()) == {"tags": [tag]}


def test_qb_normalizes_exact_topics_before_submitting_hybrid_magnet(tmp_path: Path) -> None:
    from urllib.parse import parse_qs

    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import Transport, configuration

    config = configuration(tmp_path)
    transport = Transport([b"Ok.", b"Ok."])
    qb = QbClient(configuration=config, credentials=QbCredentialsFile(config),
                  save_paths=QbPathAliases(config), transport=transport)
    v1, v2 = "a" * 40, "b" * 64
    options = "&tr=https%3A%2F%2Ftracker.example.test%2Fannounce%3Fkey%3Da%2Bb&so=1-3"
    magnet = f"MAGNET:?XT.1=urn:btih:{v1.upper()}&x%74.2=urn%3Abtmh%3A1220{v2}{options}"
    qb.add_url(magnet, "/downloads/Show", tag="aniplayer-trial-fixture")
    posted = parse_qs(bytes.fromhex(transport.calls[-1]["body"]).decode())
    assert posted["urls"] == [f"magnet:?xt=urn:btih:{v1}&xt=urn:btmh:1220{v2}{options}"]
    assert posted["tags"] == ["aniplayer-trial-fixture"]


@pytest.mark.parametrize("source", [
    "magnet:?xt=urn:btih:" + "a" * 40 + "&XT.1=urn:btih:" + "b" * 40,
    "magnet:?xt=urn:btmh:1220" + "a" * 64 + "&XT.1=urn:btmh:1220" + "b" * 64,
    "magnet:?xt=urn:btih:" + "0" * 40,
    "https://example.test/release.torrent\nhttps://example.test/another.torrent",
])
def test_qb_rejects_ambiguous_url_before_resolving_save_path(tmp_path: Path, source: str) -> None:
    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import Transport, configuration

    config = configuration(tmp_path)
    transport = Transport([])
    qb = QbClient(configuration=config, credentials=QbCredentialsFile(config),
                  save_paths=QbPathAliases(config), transport=transport)
    with pytest.raises(ValueError):
        qb.add_url(source, "/downloads/示例")
    assert transport.calls == []
    assert not (tmp_path / "示例").exists()
