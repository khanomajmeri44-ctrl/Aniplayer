"""Tests for the embedded builtin proxy (opt-in, proxy.py based)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.services.builtin_proxy import BuiltinProxyManager


def _manager(tmp_path: Path, services: dict | None = None) -> BuiltinProxyManager:
    settings_store = SimpleNamespace(
        services=dict(services or {}),
        private_payload=lambda: {"services": dict(getattr(settings_store, "services", services or {}))},
        patch_services=lambda values: setattr(
            settings_store, "services", {**getattr(settings_store, "services", {}), **values}
        ),
    )
    runtime = SimpleNamespace(configuration=settings_store, repository=None, refresh_clients=lambda: None)
    return BuiltinProxyManager(runtime, SimpleNamespace(root_dir=tmp_path))


def _free_port() -> int:
    import socket
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_default_is_off_and_nothing_binds(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    status = manager.status()
    assert status["enabled"] is False
    assert status["running"] is False
    assert status["hostname"] == "127.0.0.1"
    assert manager.start() == {"running": False, "enabled": False, "reason": "disabled"}


def test_settings_roundtrip_and_port_validation(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.save_settings({"enabled": True, "port": 7898, "use_for_app": True})
    cfg = manager.settings()
    assert cfg["enabled"] is True
    assert cfg["port"] == 7898
    assert cfg["use_for_app"] is True

    with pytest.raises(ValueError, match="1024"):
        manager.save_settings({"port": 80})


def test_lan_mode_requires_credentials(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    with pytest.raises(ValueError, match="账号与密码"):
        manager.save_settings({"enabled": True, "allow_lan": True, "auth_user": "u"})
    # loopback mode is fine without credentials
    manager.save_settings({"enabled": True})
    assert manager.settings()["hostname"] == "127.0.0.1"


def test_real_settings_store_roundtrip(tmp_path: Path) -> None:
    """Regression for the merge-whitelist bug: builtin_proxy_* services keys
    were absent from AppSettingsStore.default_data(), so patch_services()
    persisted them to SQLite while settings() read back defaults forever (and
    consecutive saves lost each other's fields). Fake stores above can not
    catch this - only the real store can."""
    from ab_monitor.repositories.state import StateRepository
    from legacy_test_support import load_legacy_module, sqlite_settings_store

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    legacy = load_legacy_module(Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    store = sqlite_settings_store(legacy, repository, tmp_path / "settings.json")
    runtime = SimpleNamespace(configuration=store, repository=None, refresh_clients=lambda: None)
    manager = BuiltinProxyManager(runtime, SimpleNamespace(root_dir=tmp_path))

    assert manager.settings()["enabled"] is False
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir(exist_ok=True)
    import subprocess
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", str(tls_dir / "tls.key"), "-out", str(tls_dir / "tls.crt"),
                    "-days", "1", "-subj", "/CN=aniplayer-test"], check=True,
                   capture_output=True)
    (tls_dir / "tls.key").chmod(0o600)
    manager.save_settings({"enabled": True, "port": 7899, "auth_user": "u", "auth_password": "p",
                           "allow_lan": True, "lan_host": "10.0.2.2", "lan_port": 8443,
                           "tls_certfile": str(tls_dir / "tls.crt"),
                           "tls_keyfile": str(tls_dir / "tls.key")})
    cfg = manager.settings()
    assert cfg["enabled"] is True
    assert cfg["port"] == 7899
    assert cfg["auth_user"] == "u"
    assert cfg["auth_ok"] is True
    # A second save must not lose the first one's fields (settings() feeds
    # save_settings() its current values).
    manager.save_settings({"allow_lan": True})
    cfg = manager.settings()
    assert cfg["port"] == 7899
    assert cfg["allow_lan"] is True
    assert cfg["lan_host"] == "10.0.2.2"
    repository.engine.dispose()


def test_lan_mode_rejects_wildcard_even_with_credentials(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    with pytest.raises(ValueError, match="通配"):
        manager.save_settings({"enabled": True, "allow_lan": True, "lan_host": "0.0.0.0", "auth_user": "u", "auth_password": "p"})
    assert manager.settings()["hostname"] == "127.0.0.1"


def test_child_args_and_cred_file_keep_password_off_argv(tmp_path: Path) -> None:
    import os as os_module

    manager = _manager(tmp_path)
    manager.save_settings({"enabled": True, "allow_lan": False, "auth_user": "mediauser", "auth_password": "S3cret!Pass", "port": 17898})
    args = manager._child_args(manager.settings())
    assert Path(args[args.index("--data-dir") + 1]) == tmp_path / "runtime" / "proxy-local"
    lan = manager._child_args(manager._lan_config(manager.settings()))
    assert Path(lan[lan.index("--data-dir") + 1]) == tmp_path / "runtime" / "proxy-lan"
    joined = " ".join(args)
    assert "S3cret!Pass" not in joined, "password must never appear in argv"
    assert "--plugins ab_monitor.proxy_guard.ProxyGuardPlugin" in joined
    env = manager._child_env(manager.settings())
    assert Path(env["HOME"]) == tmp_path / "runtime"
    cred = env["ANIPLAYER_PROXYGUARD_CREDFILE"]
    assert (os_module.stat(cred).st_mode & 0o777) == 0o600
    cred_content = Path(cred).read_text()
    assert "mediauser" in cred_content and "S3cret!Pass" in cred_content


def test_save_keeps_existing_user_when_card_saves_without_credentials(tmp_path: Path) -> None:
    """The settings card only sends auth_user/auth_password when the admin
    retypes them; a save without them must keep the stored pair instead of
    wiping the username while the password file survives (which would drop
    basic-auth on the next spawn and turn the proxy into an open relay)."""
    manager = _manager(tmp_path)
    manager.save_settings({"enabled": True, "allow_lan": False,
                           "auth_user": "mediauser", "auth_password": "s3cret"})
    # Card save without retyping credentials: neither key present in patch.
    manager.save_settings({"enabled": True, "port": 17899})
    assert manager.settings()["auth_user"] == "mediauser"
    assert manager.settings()["auth_ok"] is True


def test_stop_skips_pids_it_does_not_own(tmp_path: Path) -> None:
    import os as os_module

    manager = _manager(tmp_path)
    # A live process we do NOT own (this test interpreter itself): the manager
    # must refuse to signal it even if a stale pid file points at it.
    victim = os_module.getpid()
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    (runtime_dir / "builtin-proxy.pid").write_text(str(victim))
    result = manager.stop()
    assert result["stopped"] is False
    assert manager._pid_alive(victim)


def test_start_on_taken_port_does_not_recurse(tmp_path: Path) -> None:
    import socket as socket_module

    blocker = socket_module.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    taken = blocker.getsockname()[1]

    manager = _manager(tmp_path)
    manager.save_settings({"enabled": True, "port": taken})
    status = manager.start()
    # The child cannot bind a taken port: the manager must tear it down and
    # report not-running instead of leaving a zombie that claims to serve.
    assert status["running"] is False
    blocker.close()
    assert manager._owned_pids == set() or all(
        not manager._pid_alive(pid) for pid in manager._owned_pids
    )


def test_real_start_stop_cycle(tmp_path: Path) -> None:
    proxy_py = pytest.importorskip("proxy")
    assert proxy_py is not None

    import socket as socket_module

    manager = _manager(tmp_path)
    # find a genuinely free port to avoid collisions
    probe = socket_module.socket()
    probe.bind(("127.0.0.1", 0))
    free = probe.getsockname()[1]
    probe.close()
    manager.save_settings({"enabled": True, "port": free})

    status = manager.start()
    assert status["running"] is True
    assert status.get("listener_ready") is True
    try:
        # proxy actually accepts connections on the loopback listener
        sock = socket_module.create_connection(("127.0.0.1", free), timeout=3)
        sock.close()
    finally:
        stopped = manager.stop()
        assert stopped["stopped"] is True
    assert manager.is_running() is False


def test_proxy_auth_and_private_target_blocking(tmp_path: Path) -> None:
    """Integration: authenticated loopback + auth plugin must (a) reject
    credential-less clients with 407, (b) block private targets (the proxy must
    not become a bridge to the server's own internal services)."""
    import http.client
    import http.server
    import threading

    pytest.importorskip("proxy")

    manager = _manager(tmp_path)
    manager.save_settings({
        "enabled": True, "allow_lan": False, "port": _free_port(),
        "auth_user": "family", "auth_password": "family-secret",
    })

    # internal target: a tiny HTTP server only reachable on loopback
    class Quiet(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"internal-secret")

        def log_message(self, *args):
            pass

    target = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=target.serve_forever, daemon=True).start()
    target_port = target.server_address[1]

    status = manager.start()
    assert status["running"], status
    proxy_port = int(status["port"])
    try:
        # (a) no credentials -> 407 from the hardening plugin
        conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=10)
        conn.request("GET", f"http://127.0.0.1:{target_port}/x")
        resp = conn.getresponse()
        assert resp.status == 407, resp.status
        resp.read()
        conn.close()

        # (b) correct credentials but PRIVATE target -> blocked (403)
        import base64
        conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=10)
        token = base64.b64encode(b"family:family-secret").decode()
        conn.request("GET", f"http://127.0.0.1:{target_port}/x",
                     headers={"Proxy-Authorization": f"Basic {token}"})
        resp = conn.getresponse()
        assert resp.status == 403, f"private target must be blocked, got {resp.status}"
        resp.read()
        conn.close()
    finally:
        manager.stop()
        target.shutdown()
