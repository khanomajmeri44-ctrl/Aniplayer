from __future__ import annotations

import contextlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.services.builtin_proxy import BuiltinProxyManager


def manager(tmp_path: Path, values: dict | None = None) -> BuiltinProxyManager:
    class Store:
        def __init__(self):
            self.data = dict(values or {})

        def private_payload(self):
            return {"services": self.data.copy()}

        def patch_services(self, value):
            self.data.update(value)

    return BuiltinProxyManager(SimpleNamespace(configuration=Store(), repository=None, refresh_clients=lambda: None), SimpleNamespace(root_dir=tmp_path))


def test_lan_requires_explicit_bind_and_tls_before_saving(tmp_path):
    proxy = manager(tmp_path)
    with pytest.raises(ValueError, match=r"TLS|监听"):
        proxy.save_settings({"enabled": True, "allow_lan": True, "auth_user": "audit", "auth_password": "synthetic-secret"})
    assert not proxy.settings()["enabled"]


@pytest.mark.parametrize("password", ["   ", "x\npassword = injected", "x\r", "x\x00"])
def test_invalid_password_never_saved(tmp_path, password):
    with pytest.raises(ValueError):
        manager(tmp_path).save_settings({"auth_user": "audit", "auth_password": password})


@pytest.mark.parametrize("username", ["a:b", "a\nusername = b", "a\x00"])
def test_invalid_username_never_saved(tmp_path, username):
    with pytest.raises(ValueError):
        manager(tmp_path).save_settings({"auth_user": username, "auth_password": "synthetic-secret"})


def test_existing_credentials_are_atomically_replaced_with_private_mode(tmp_path):
    proxy = manager(tmp_path, {"builtin_proxy_auth_password": "synthetic-secret"})
    credential = proxy._runtime_dir() / "builtin-proxy.cred"
    credential.write_text("old")
    credential.chmod(0o644)
    proxy._write_cred_file({"auth_user": "audit"})
    assert credential.stat().st_mode & 0o777 == 0o600
    assert "synthetic-secret" in credential.read_text()


def test_credentials_do_not_overwrite_symlink_target(tmp_path):
    proxy = manager(tmp_path, {"builtin_proxy_auth_password": "synthetic-secret"})
    victim = tmp_path / "keep.txt"
    victim.write_text("preserve")
    (proxy._runtime_dir() / "builtin-proxy.cred").symlink_to(victim)
    proxy._write_cred_file({"auth_user": "audit"})
    assert victim.read_text() == "preserve"
    assert not (proxy._runtime_dir() / "builtin-proxy.cred").is_symlink()


def test_filter_rules_are_passed_to_guard_not_unused_cli(tmp_path):
    proxy = manager(tmp_path)
    proxy.save_settings({"filtered_upstream_hosts": ["Example.COM.", "example.org"]})
    cfg = proxy.settings()
    assert "--filtered-upstream-hosts" not in proxy._child_args(cfg)
    env = proxy._child_env(cfg)
    import json
    assert json.loads(env["ANIPLAYER_PROXYGUARD_FILTERED_HOSTS"]) == ["example.com", "example.org"]


def test_child_environment_excludes_parent_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("SSH_PASSWORD", "synthetic-ssh-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-api-secret")
    monkeypatch.setenv("ANIPLAYER_PROXYGUARD_CREDFILE", "/stale/credential")
    proxy = manager(tmp_path)
    env = proxy._child_env(proxy.settings())
    assert "SSH_PASSWORD" not in env
    assert "OPENAI_API_KEY" not in env
    assert "ANIPLAYER_PROXYGUARD_CREDFILE" not in env


def test_pid_file_cannot_spoof_running_process(tmp_path):
    proxy = manager(tmp_path)
    proxy._pid_file().write_text(str(os.getpid()))
    assert proxy.is_running() is False


def test_boolean_strings_are_rejected(tmp_path):
    with pytest.raises(ValueError):
        manager(tmp_path).save_settings({"enabled": "false"})


def test_stop_cleans_owned_process_group_after_leader_crash(tmp_path):
    import signal
    import socket
    import time

    pytest.importorskip("proxy")
    if not hasattr(os, "killpg"):
        pytest.skip("POSIX process groups required")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    proxy = manager(tmp_path)
    proxy.save_settings({"enabled": True, "port": port})
    assert proxy.start()["running"]
    child = proxy.process
    assert child is not None
    try:
        os.kill(child.pid, signal.SIGKILL)
        child.wait(timeout=3)
        proxy.stop()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                    time.sleep(0.05)
            except OSError:
                break
        else:
            pytest.fail("owned acceptor remains after proxy leader crashed and proxy was stopped")
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
