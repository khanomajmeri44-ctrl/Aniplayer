"""Managed HTTP loopback proxy and optional authenticated TLS LAN listener.

Default off. LAN never uses plaintext or a wildcard bind. Operational audit
records contain no destinations or credentials; child output is discarded.
"""
from __future__ import annotations

import contextlib
import importlib.util
import ipaddress
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Protocol

from ..capabilities.proxy import BuiltinProxyRuntime
from ..proxy_contract import CREDFILE_ENV, FILTERED_HOSTS_ENV

BUILTIN_ENABLED_KEY = "builtin_proxy_enabled"
DEFAULT_PORT = 7898
DEFAULT_LAN_PORT = 7899


class BuiltinProxyError(RuntimeError):
    pass


class ProxyFiles(Protocol):
    @property
    def root_dir(self) -> Path: ...


class BuiltinProxyManager:
    AUTO_RESTART_COOLDOWN = 60.0
    AUTO_RESTART_MAX = 5

    def __init__(self, runtime: BuiltinProxyRuntime, config: ProxyFiles):
        self.runtime = runtime
        self.config = config
        self.process: subprocess.Popen[bytes] | None = None
        self.lan_process: subprocess.Popen[bytes] | None = None
        self._auto_restarts = 0
        self._last_auto_restart = 0.0
        self._stable_since = 0.0
        self._owned_pids: set[int] = set()
        self._lock = threading.RLock()

    def _audit(self, action: str, details: dict[str, Any]) -> None:
        repository = self.runtime.repository
        if repository is not None:
            with contextlib.suppress(Exception):
                repository.record_audit(f"builtin-proxy:{time.time_ns()}:{action}", None, f"proxy.builtin.{action}", "builtin-proxy", details)

    def settings(self) -> dict[str, Any]:
        services = self.runtime.configuration.private_payload().get("services") or {}
        user = str(services.get("builtin_proxy_auth_user") or "").strip()
        return {
            "enabled": bool(services.get("builtin_proxy_enabled", False)),
            "port": self._int(services.get("builtin_proxy_port"), DEFAULT_PORT),
            "hostname": "127.0.0.1",
            "allow_lan": bool(services.get("builtin_proxy_allow_lan", False)),
            "lan_host": str(services.get("builtin_proxy_lan_host") or ""),
            "lan_port": self._int(services.get("builtin_proxy_lan_port"), DEFAULT_LAN_PORT),
            "tls_certfile": str(services.get("builtin_proxy_tls_certfile") or ""),
            "tls_keyfile": str(services.get("builtin_proxy_tls_keyfile") or ""),
            "auth_user": user,
            "auth_ok": bool(user and str(services.get("builtin_proxy_auth_password") or "").strip()),
            "filtered_upstream_hosts": list(services.get("builtin_proxy_filtered_upstream_hosts") or []),
            "use_for_app": bool(services.get("builtin_proxy_use_for_app", False)),
        }

    @staticmethod
    def _int(value: Any, default: int) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return default
        return number if 1024 <= number <= 65535 else default

    @staticmethod
    def _validate_credentials(user: str, password: str) -> None:
        if len(user) > 128 or ":" in user or any(ord(ch) < 32 or ord(ch) == 127 for ch in user):
            raise ValueError("代理账号包含不支持的字符或过长")
        if password and (not password.strip() or len(password) > 4096 or any(ord(ch) < 32 or ord(ch) == 127 for ch in password)):
            raise ValueError("代理密码不能为空白、包含控制字符或超过 4096 字符")
        if password and password != password.strip():
            raise ValueError("代理密码首尾不能包含空白")

    @staticmethod
    def _normalize_hosts(value: Any) -> list[str]:
        if not isinstance(value, list) or len(value) > 256:
            raise ValueError("域名过滤必须为最多 256 项的列表")
        result = []
        for host in value:
            if not isinstance(host, str):
                raise ValueError("域名过滤项必须为字符串")
            text = host.strip().rstrip(".").lower()
            if not text or any(ch in text for ch in "/:@[]\\\r\n\t "):
                raise ValueError("域名过滤只接受完整域名，不接受 URL 或通配符")
            try:
                text = text.encode("idna").decode("ascii")
            except UnicodeError as exc:
                raise ValueError("域名过滤项无效") from exc
            if len(text) > 253 or any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-") or not all(ch.isalnum() or ch == "-" for ch in label) for label in text.split(".")):
                raise ValueError("域名过滤项无效")
            if text not in result:
                result.append(text)
        return result

    @staticmethod
    def _validate_lan(cfg: dict[str, Any]) -> None:
        if not cfg["allow_lan"]:
            return
        if not cfg["auth_ok"]:
            raise ValueError("开放局域网访问时必须设置账号与密码")
        try:
            address = ipaddress.ip_address(cfg["lan_host"])
        except ValueError as exc:
            raise ValueError("TLS 局域网监听地址必须为本机明确的内网 IP") from exc
        networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "fc00::/7", "::1/128")
        if not any(address in ipaddress.ip_network(network) for network in networks):
            raise ValueError("TLS 局域网监听只允许明确的内网 IP，不能使用公网或通配地址")
        if int(cfg["lan_port"]) == int(cfg["port"]):
            raise ValueError("TLS 局域网端口必须与本机代理端口不同")
        certfile, keyfile = str(cfg["tls_certfile"]), str(cfg["tls_keyfile"])
        if not certfile or not keyfile or not Path(certfile).is_absolute() or not Path(keyfile).is_absolute():
            raise ValueError("TLS 局域网接入必须配置证书与私钥的绝对路径")
        try:
            if Path(keyfile).stat().st_mode & 0o077:
                raise ValueError("TLS 私钥权限必须限制为仅服务账号可读（0600）")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(certfile, keyfile)
        except (OSError, ssl.SSLError) as exc:
            raise ValueError("TLS 证书或私钥不可读取、无效或不匹配") from exc

    def save_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self.settings()
            allowed = {"enabled", "port", "allow_lan", "lan_host", "lan_port", "tls_certfile", "tls_keyfile", "auth_user", "auth_password", "filtered_upstream_hosts", "use_for_app"}
            if set(patch) - allowed:
                raise ValueError("代理配置包含未知字段")
            for name in ("enabled", "allow_lan", "use_for_app"):
                if name in patch and not isinstance(patch[name], bool):
                    raise ValueError("代理开关必须为布尔值")
            for name in ("auth_user", "auth_password", "lan_host", "tls_certfile", "tls_keyfile"):
                if name in patch and not isinstance(patch[name], str):
                    raise ValueError("代理文本配置必须为字符串")
            merged = {**current, **patch}
            for name in ("port", "lan_port"):
                port = merged[name]
                if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
                    raise ValueError("端口范围 1024-65535")
            user = str(merged.get("auth_user") or "").strip() or self._stored_user()
            password = patch.get("auth_password") or self._stored_password()
            self._validate_credentials(user, password)
            merged.update(auth_user=user, auth_ok=bool(user and password))
            merged["filtered_upstream_hosts"] = self._normalize_hosts(merged["filtered_upstream_hosts"])
            if merged["enabled"]:
                self._validate_lan(merged)
            elif merged["allow_lan"] and not merged["auth_ok"]:
                raise ValueError("开放局域网访问时必须设置账号与密码")
            fields = ("enabled", "port", "allow_lan", "lan_host", "lan_port", "tls_certfile", "tls_keyfile", "auth_user", "filtered_upstream_hosts", "use_for_app")
            values = {f"builtin_proxy_{key}": merged[key] for key in fields}
            if patch.get("auth_password"):
                values["builtin_proxy_auth_password"] = password
            self.runtime.configuration.patch_services(values)
            self._audit("config_change", {"enabled": merged["enabled"], "port": merged["port"]})
            return self.settings()

    def apply(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.save_settings(patch)
            self.runtime.refresh_clients()
            self._auto_restarts = 0
            return self.restart()

    def _stored_password(self) -> str:
        return str((self.runtime.configuration.private_payload().get("services") or {}).get("builtin_proxy_auth_password") or "")

    def _stored_user(self) -> str:
        return str((self.runtime.configuration.private_payload().get("services") or {}).get("builtin_proxy_auth_user") or "").strip()

    def _runtime_dir(self) -> Path:
        runtime_dir = Path(self.config.root_dir) / "runtime"
        runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        return runtime_dir

    def _pid_file(self, lan: bool = False) -> Path:
        return self._runtime_dir() / ("builtin-proxy-lan.pid" if lan else "builtin-proxy.pid")

    def _child_args(self, cfg: dict[str, Any]) -> list[str]:
        args = [sys.executable, "-m", "proxy", "--hostname", str(cfg["hostname"]), "--port", str(cfg["port"]), "--log-level", "error", "--pid-file", str(self._pid_file(bool(cfg.get("is_lan")))), "--plugins", "ab_monitor.proxy_guard.ProxyGuardPlugin", "--num-workers", "1", "--num-acceptors", "1"]
        # Service accounts may have no login home. Keep proxy.py scratch
        # files with this instance, isolated from the optional LAN listener.
        data_dir = self._runtime_dir() / ("proxy-lan" if cfg.get("is_lan") else "proxy-local")
        args.extend(("--data-dir", str(data_dir)))
        if cfg.get("is_lan"):
            args += ["--cert-file", cfg["tls_certfile"], "--key-file", cfg["tls_keyfile"]]
        return args

    def _child_env(self, cfg: dict[str, Any]) -> dict[str, str]:
        # Explicitly allow only interpreter/locale settings. Never copy app/API/SSH
        # secrets or inherited proxy/guard overrides into the parser process.
        env = {key: value for key, value in os.environ.items() if key in {"PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "VIRTUAL_ENV"}}
        paths = [str(Path(__file__).resolve().parents[2])]
        dependency = importlib.util.find_spec("proxy")
        if dependency is not None and dependency.origin:
            paths.append(str(Path(dependency.origin).resolve().parents[1]))
        env["PYTHONPATH"] = os.pathsep.join(paths)
        env["HOME"] = str(self._runtime_dir())
        env["ANIPLAYER_PROXYGUARD_BLOCK_PRIVATE"] = "1"
        env[FILTERED_HOSTS_ENV] = json.dumps(cfg["filtered_upstream_hosts"])
        if cfg["auth_user"] and self._stored_password():
            env[CREDFILE_ENV] = self._write_cred_file(cfg)
        return env

    def _write_cred_file(self, cfg: dict[str, Any]) -> str:
        password = self._stored_password()
        self._validate_credentials(str(cfg["auth_user"]), password)
        cred_path = self._runtime_dir() / "builtin-proxy.cred"
        fd, temporary = tempfile.mkstemp(prefix=".proxy-cred-", dir=self._runtime_dir())
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(f"username = {cfg['auth_user']}\npassword = {password}\n".encode())
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, cred_path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
        return str(cred_path)

    def _spawn(self, cfg: dict[str, Any]) -> None:
        process = subprocess.Popen(self._child_args(cfg), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, cwd=str(self.config.root_dir), env=self._child_env(cfg))
        if cfg.get("is_lan"):
            self.lan_process = process
        else:
            self.process = process
        self._owned_pids.add(process.pid)

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    @staticmethod
    def _alive(process: subprocess.Popen[bytes] | None) -> bool:
        return process is not None and process.poll() is None

    @staticmethod
    def _lan_config(cfg: dict[str, Any]) -> dict[str, Any]:
        return {**cfg, "hostname": cfg["lan_host"], "port": cfg["lan_port"], "is_lan": True}

    def start(self) -> dict[str, Any]:
        with self._lock:
            cfg = self.settings()
            if not cfg["enabled"]:
                return {"running": False, "enabled": False, "reason": "disabled"}
            try:
                self._validate_lan(cfg)
                self._validate_credentials(cfg["auth_user"], self._stored_password())
            except ValueError as exc:
                raise BuiltinProxyError(str(exc)) from exc
            if self.is_running():
                return {**self._status_snapshot(), "already": True}
            try:
                import proxy  # noqa: F401
            except ImportError as exc:
                raise BuiltinProxyError("proxy.py 未安装，请由管理员安装项目 proxy 依赖") from exc
            self.stop()
            try:
                self._spawn(cfg)
                if cfg["allow_lan"]:
                    self._spawn(self._lan_config(cfg))
                deadline = time.monotonic() + 8
                ready = False
                while time.monotonic() < deadline:
                    if not self.is_running():
                        break
                    ready = self._listener_ready(cfg) and (not cfg["allow_lan"] or self._listener_ready(self._lan_config(cfg)))
                    if ready:
                        break
                    time.sleep(0.1)
                if not ready:
                    self.stop()
            except Exception:
                self.stop()
                raise BuiltinProxyError("代理启动失败，请检查监听地址、端口及 TLS 配置") from None
            self._stable_since = time.monotonic() if ready else 0.0
            self._audit("start" if ready else "start_failed", {"port": cfg["port"], "tls_lan": cfg["allow_lan"]})
            return {**self._status_snapshot(), "started": ready, "listener_ready": ready}

    def _listener_ready(self, cfg: dict[str, Any]) -> bool:
        try:
            with socket.create_connection((cfg["hostname"], cfg["port"]), timeout=0.4) as raw:
                connection: socket.socket
                if cfg.get("is_lan"):
                    context = ssl.create_default_context(cafile=cfg["tls_certfile"])
                    # Health probes authenticate the locally configured cert chain;
                    # end-user clients must still verify hostname/SAN normally.
                    context.check_hostname = False
                    connection = context.wrap_socket(raw, server_hostname=cfg["hostname"])
                else:
                    connection = raw
                with connection:
                    connection.sendall(b"GET http://127.0.0.1/ HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
                    return connection.recv(32).startswith((b"HTTP/1.1 403", b"HTTP/1.1 407"))
        except (OSError, ValueError):
            return False

    def stop(self) -> dict[str, Any]:
        with self._lock:
            stopped = False
            for process in (self.lan_process, self.process):
                if process is None:
                    continue
                # Every child starts a dedicated session. Kill the owned group,
                # including acceptors that survive an already-dead group leader.
                if hasattr(os, "killpg"):
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                        stopped = True
                    except ProcessLookupError:
                        pass
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        process.wait(timeout=3)
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=3)
                elif self._alive(process):
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
                    stopped = True
                self._owned_pids.discard(process.pid)
            self.process = self.lan_process = None
            self._pid_file().unlink(missing_ok=True)
            self._pid_file(True).unlink(missing_ok=True)
            if stopped:
                self._audit("stop", {})
            return {"stopped": stopped}

    def restart(self) -> dict[str, Any]:
        with self._lock:
            self.stop()
            return self.start()

    def is_running(self) -> bool:
        # Never treat arbitrary/reused PID-file contents as proof of ownership.
        cfg = self.settings()
        return self._alive(self.process) and (not cfg["allow_lan"] or self._alive(self.lan_process))

    def ensure_healthy(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self.is_running():
                if self._stable_since and now - self._stable_since >= 600:
                    self._auto_restarts = 0
                return
            if not self.settings()["enabled"] or self._auto_restarts >= self.AUTO_RESTART_MAX or now - self._last_auto_restart < self.AUTO_RESTART_COOLDOWN:
                return
            self._last_auto_restart = now
            self._auto_restarts += 1
            self.start()

    def status(self) -> dict[str, Any]:
        # A read-only GET must not create a listener or retry invalid config.
        return self._status_snapshot()

    def _status_snapshot(self) -> dict[str, Any]:
        cfg = self.settings()
        keys = ("enabled", "port", "hostname", "allow_lan", "auth_ok", "use_for_app", "filtered_upstream_hosts", "lan_host", "lan_port", "tls_certfile", "tls_keyfile")
        running = self.is_running() and self._listener_ready(cfg) and (not cfg["allow_lan"] or self._listener_ready(self._lan_config(cfg)))
        host = cfg["lan_host"]
        authority = f"[{host}]" if ":" in host else host
        return {**{key: cfg[key] for key in keys}, "running": running, "listener": f"http://127.0.0.1:{cfg['port']}" if cfg["enabled"] else None, "lan_listener": f"https://{authority}:{cfg['lan_port']}" if cfg["enabled"] and cfg["allow_lan"] else None}
