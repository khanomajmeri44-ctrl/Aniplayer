"""Proxy-core manager lifecycle against a stub core binary."""
from __future__ import annotations

import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.proxy_core.manager import AUTO_RESTART_MAX, ProxyCoreError, ProxyCoreManager

STUB_CORE = rf'''#!{sys.executable}
import json
import re
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def main() -> None:
    args = sys.argv[1:]
    if "-v" in args:
        print("Mihomo Meta v1.19.32 test-stub linux amd64")
        return
    text = open(args[args.index("-f") + 1], encoding="utf-8").read()
    mixed = int(re.search(r"mixed-port: (\d+)", text).group(1))
    controller = int(re.search(r"external-controller: 127\.0\.0\.1:(\d+)", text).group(1))
    match = re.search(r'secret: "(.*)"', text)
    secret = match.group(1) if match else ""
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", mixed))
    listener.listen(8)

    def accept_loop() -> None:
        while True:
            try:
                conn, _ = listener.accept()
                conn.close()
            except OSError:
                return

    threading.Thread(target=accept_loop, daemon=True).start()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def _json(self, payload: object, code: int = 200) -> None:
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/version":
                if secret and self.headers.get("Authorization") != f"Bearer {{secret}}":
                    self._json({{"message": "unauthorized"}}, 401)
                    return
                self._json({{"version": "v1.19.32", "meta": True}})
                return
            self._json({{}}, 404)

    ThreadingHTTPServer(("127.0.0.1", controller), Handler).serve_forever()


main()
'''


def _manager(tmp_path: Path, services: dict | None = None) -> ProxyCoreManager:
    holder = SimpleNamespace(services=dict(services or {}))
    holder.private_payload = lambda: {"services": dict(holder.services)}
    holder.patch_services = lambda values: setattr(holder, "services", {**holder.services, **values})
    runtime = SimpleNamespace(configuration=holder, repository=None, refresh_proxy=lambda: None)
    return ProxyCoreManager(runtime, SimpleNamespace(root_dir=tmp_path))


def _free_ports(count: int) -> list[int]:
    import socket

    ports: list[int] = []
    sockets = []
    for _ in range(count):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        sockets.append(probe)
        ports.append(probe.getsockname()[1])
    for probe in sockets:
        probe.close()
    return ports


def _install_stub(tmp_path: Path, manager: ProxyCoreManager) -> None:
    binary = manager._dir() / "mihomo"
    binary.write_text(STUB_CORE, encoding="utf-8")
    binary.chmod(0o700)


def test_start_requires_installed_binary(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.save_settings({"enabled": True, "port": _free_ports(1)[0], "controller_port": _free_ports(1)[0]})
    with pytest.raises(ProxyCoreError, match="未安装"):
        manager.start()


def test_start_stop_lifecycle_and_files(tmp_path: Path) -> None:
    mixed, controller = _free_ports(2)
    manager = _manager(tmp_path)
    _install_stub(tmp_path, manager)
    manager.save_settings({"enabled": True, "port": mixed, "controller_port": controller,
                           "subscription_url": "https://panel.example/sub"})
    result = manager.start()
    assert result["running"] is True
    status = manager.status()
    assert status["running"] is True
    assert status["core_version"] == "v1.19.32"
    assert status["subscription_configured"] is True
    config = manager._dir() / "config.yaml"
    assert config.exists()
    assert stat.S_IMODE(config.stat().st_mode) & 0o077 == 0
    assert (manager._dir() / "providers").is_dir()
    # 自动生成并持久化控制器密钥, 且不落明文进 pid 记录。
    services = manager.runtime.configuration.private_payload()["services"]
    assert services["proxy_core_controller_secret"]
    pid_record = manager._read_pid_record()
    assert pid_record and pid_record["pid"] and "secret" not in pid_record
    # 手动放置的二进制在首次启动时记录指纹与版本。
    assert services["proxy_core_binary_version"] == "v1.19.32"
    assert services["proxy_core_binary_sha256"]
    stopped = manager.stop()
    assert stopped["stopped"] is True
    assert manager.status()["running"] is False
    assert not manager._pid_path().exists()


def test_integrity_gate_rejects_modified_binary(tmp_path: Path) -> None:
    mixed, controller = _free_ports(2)
    manager = _manager(tmp_path)
    _install_stub(tmp_path, manager)
    manager.save_settings({"enabled": True, "port": mixed, "controller_port": controller})
    manager.start()
    manager.stop()
    binary = manager._dir() / "mihomo"
    binary.write_text(binary.read_text(encoding="utf-8") + "# tampered\n", encoding="utf-8")
    with pytest.raises(ProxyCoreError, match="校验值不一致"):
        manager.start()
    manager.start_if_enabled()


def test_adopted_child_stops_via_secret_ownership_proof(tmp_path: Path) -> None:
    """跨进程接管: pid 记录 + 控制器密钥即可安全停掉非本进程句柄的子进程。"""
    mixed, controller = _free_ports(2)
    manager = _manager(tmp_path)
    _install_stub(tmp_path, manager)
    manager.save_settings({"enabled": True, "port": mixed, "controller_port": controller})
    manager.start()
    pid = manager._read_pid_record()["pid"]
    assert ProxyCoreManager._pid_alive(int(pid))
    # 丢弃进程句柄, 模拟另一进程视角。
    manager.process = None
    stopped = manager.stop()
    assert stopped["stopped"] is True
    assert not ProxyCoreManager._pid_alive(int(pid))


def test_apply_enable_disable_roundtrip(tmp_path: Path) -> None:
    mixed, controller = _free_ports(2)
    manager = _manager(tmp_path)
    _install_stub(tmp_path, manager)
    result = manager.apply({"enabled": True, "port": mixed, "controller_port": controller,
                            "use_for_app": True, "subscription_url": "https://panel.example/sub"})
    assert result["runtime"]["running"] is True
    assert result["settings"]["use_for_app"] is True
    assert result["settings"]["subscription_url"] == ""
    assert result["settings"]["subscription_url_set"] is True
    assert result["settings"]["controller_secret_set"] is True
    assert result["settings"]["binary_version"] == "v1.19.32"
    disabled = manager.apply({"enabled": False})
    assert disabled["runtime"]["running"] is False
    assert disabled["settings"]["use_for_app"] is False
    assert manager.status()["enabled"] is False


def test_apply_without_binary_raises_but_keeps_settings(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    with pytest.raises(ProxyCoreError, match="未安装"):
        manager.apply({"enabled": True, "subscription_url": "https://panel.example/sub"})
    assert manager.settings()["enabled"] is True
    assert manager.settings()["subscription_url"] == "https://panel.example/sub"


def test_manual_stop_survives_health_checks_and_disables_takeover(tmp_path: Path) -> None:
    mixed, controller = _free_ports(2)
    manager = _manager(tmp_path)
    _install_stub(tmp_path, manager)
    manager.save_settings({"enabled": True, "port": mixed, "controller_port": controller,
                           "use_for_app": True, "subscription_url": "https://panel.example/sub"})
    assert manager.start()["running"] is True

    stopped = manager.stop()
    assert stopped["stopped"] is True
    assert stopped["manually_stopped"] is True
    assert manager.settings()["use_for_app"] is False
    manager.ensure_healthy()
    manager.start_if_enabled()
    assert manager.status()["running"] is False
    assert manager.status()["manually_stopped"] is True

    started = manager.start()
    assert started["running"] is True
    assert manager.status()["manually_stopped"] is False
    manager.stop()


def test_failed_start_disables_dead_takeover(tmp_path: Path) -> None:
    mixed, controller = _free_ports(2)
    manager = _manager(tmp_path)
    manager.save_settings({"enabled": True, "use_for_app": True,
                           "port": mixed, "controller_port": controller})
    result = manager.start_if_enabled()
    assert result["running"] is False
    assert manager.settings()["use_for_app"] is False


def test_install_bootstrap_uses_standalone_upstream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.outbound_proxy import CONFIG_KEY

    mixed, controller = _free_ports(2)
    manager = _manager(tmp_path, {
        CONFIG_KEY: {"enabled": True, "protocol": "http", "host": "upstream.example", "port": 8080},
        "proxy_core_enabled": True, "proxy_core_use_for_app": True,
        "proxy_core_port": mixed, "proxy_core_controller_port": controller,
    })
    captured: dict[str, object] = {}

    def fake_install(configuration: object, repository: object, *, target_dir: Path,
                     version: str, opener: object) -> dict[str, str]:
        captured["proxy"] = getattr(opener, "proxy", None)
        return {"version": version, "sha256": "a" * 64}

    monkeypatch.setattr("ab_monitor.proxy_core.manager.install_core", fake_install)
    assert manager.install()["ok"] is True
    assert str(captured["proxy"]) == "http://upstream.example:8080"



def test_ensure_healthy_respects_disable_and_budget(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.ensure_healthy()
    assert manager.status()["running"] is False
    manager.save_settings({"enabled": True, "port": _free_ports(1)[0], "controller_port": _free_ports(1)[0]})
    # 无二进制: start 触发的 ProxyCoreError 被抑制; 绕过冷却验证预算耗尽即停止。
    for _ in range(8):
        manager._last_auto_restart = 0.0
        manager.ensure_healthy()
    assert manager._auto_restarts == AUTO_RESTART_MAX


def test_subscription_info_without_subscription(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    assert manager.subscription_info() == {"configured": False}
    manager.save_settings({"subscription_url": "https://panel.example/sub"})
    info = manager.subscription_info()
    assert info["configured"] is True
    assert info["fetchable"] is False


def test_spawn_env_excludes_app_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """子进程环境只保留解释器所需变量, 不继承应用密钥与代理变量。"""
    captured: dict[str, str] = {}

    class FakePopen:
        pid = 424242

        def __init__(self, args: list[str], **kwargs: object) -> None:
            self.args = tuple(args)
            captured["args"] = args
            if "env" in kwargs:
                captured["env"] = kwargs["env"]

        def poll(self) -> int:
            return 1

        def wait(self, timeout: float | None = None) -> int:
            return 1

        def communicate(self, input: bytes | None = None, timeout: float | None = None) -> tuple[bytes, bytes]:
            return (b"", b"")

        @property
        def returncode(self) -> int:
            return 0

        def __enter__(self) -> object:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr("ab_monitor.proxy_core.manager.subprocess.Popen", FakePopen)
    monkeypatch.setenv("AB_MONITOR_PROXY", "http://127.0.0.1:7897")
    monkeypatch.setenv("ANIPLAYER_SECRET", "leak")
    manager = _manager(tmp_path)
    _install_stub(tmp_path, manager)
    manager.save_settings({"enabled": True, "port": _free_ports(1)[0], "controller_port": _free_ports(1)[0]})
    with pytest.raises(ProxyCoreError, match="启动失败"):
        manager.start()
    env = captured["env"]
    assert set(env) <= {"PATH", "LANG", "LC_ALL", "TZ"}
    assert "ANIPLAYER_SECRET" not in env
