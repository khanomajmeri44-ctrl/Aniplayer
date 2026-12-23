"""Supervision and operation of the managed mihomo proxy core.

Lifecycle mutations are serialized across the web and worker processes with
an exclusive file lock; a recorded child is only signalled after proving
ownership through the per-installation controller secret, so a colliding
PID can never be killed by mistake. Binary integrity (sha256 recorded at
install time) is verified before every start.
"""
from __future__ import annotations

import contextlib
import json
import os
import secrets as secrets_module
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

from ..capabilities.proxy import ProxyCoreRuntime
from ..outbound_proxy import TransportOpener
from .config_builder import GROUP_NAME, build_config
from .controller import CoreController, CoreControllerError
from .installer import (
    DEFAULT_CORE_VERSION,
    ProxyCoreInstallError,
    binary_path,
    install_core,
    record_manual_binary,
    verify_binary,
)
from .network import effective_egress_endpoint
from .settings import (
    CONTROLLER_SECRET_KEY,
    MODES,
    USE_FOR_APP_KEY,
    public_view,
    read_settings,
    services_values,
    validate_patch,
)

AUTO_RESTART_COOLDOWN = 60.0
AUTO_RESTART_MAX = 5
STABLE_RESET_SECONDS = 600.0
STARTUP_TIMEOUT_SECONDS = 12.0
LOCK_TIMEOUT_SECONDS = 30.0
EGRESS_TEST_TARGET = "https://api.bgm.tv/"
SUBSCRIPTION_USER_AGENT = "clash-verge/v2.0.0"


class ProxyCoreError(RuntimeError):
    """Operational conflict: binary missing, port taken, core not running."""


class ProxyFiles(Protocol):
    @property
    def root_dir(self) -> Path: ...


def _flock(module_store: dict[str, Any]) -> Any:
    if "module" not in module_store:
        module: Any
        try:
            import fcntl as module
        except ImportError:
            module = None
        module_store["module"] = module
    return module_store["module"]


_FLOCK: dict[str, Any] = {}


class ProxyCoreManager:
    def __init__(self, runtime: ProxyCoreRuntime, config: ProxyFiles) -> None:
        self.runtime = runtime
        self.config = config
        self.process: subprocess.Popen[bytes] | None = None
        self._lock = threading.RLock()
        self._auto_restarts = 0
        self._last_auto_restart = 0.0
        self._stable_since = 0.0

    # ---- audit -------------------------------------------------------
    def _audit(self, action: str, details: dict[str, Any]) -> None:
        repository = getattr(self.runtime, "repository", None)
        if repository is not None:
            with contextlib.suppress(Exception):
                repository.record_audit(
                    f"proxy-core:{time.time_ns()}:{action}", None, f"proxy.core.{action}",
                    "proxy-core", details,
                )

    # ---- filesystem --------------------------------------------------
    def _dir(self) -> Path:
        directory = Path(self.config.root_dir) / "runtime" / "proxy-core"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory

    def _config_path(self) -> Path:
        return self._dir() / "config.yaml"

    def _pid_path(self) -> Path:
        return self._dir() / "core.pid"

    def _manual_stop_path(self) -> Path:
        return self._dir() / "manual-stop"

    def _manual_stop_pending(self) -> bool:
        return self._manual_stop_path().exists()

    def _set_manual_stop(self, enabled: bool) -> None:
        path = self._manual_stop_path()
        if not enabled:
            path.unlink(missing_ok=True)
            return
        fd, temporary = tempfile.mkstemp(prefix=".manual-stop-", dir=self._dir())
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(str(int(time.time())))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                Path(temporary).unlink()

    def _read_pid_record(self) -> dict[str, Any] | None:
        try:
            raw = json.loads(self._pid_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return raw if isinstance(raw, dict) else None

    def _write_pid_record(self, record: dict[str, Any]) -> None:
        fd, temporary = tempfile.mkstemp(prefix=".pid-", dir=self._dir())
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(json.dumps(record))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._pid_path())
        finally:
            with contextlib.suppress(FileNotFoundError):
                Path(temporary).unlink()

    @contextlib.contextmanager
    def _lifecycle_lock(self) -> Iterator[None]:
        path = self._dir() / "core.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl = _flock(_FLOCK)
        acquired = False
        try:
            if fcntl is None:
                acquired = True
            else:
                deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        acquired = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise ProxyCoreError("另一个进程正在操作代理核心, 请稍后重试") from None
                        time.sleep(0.2)
            yield
        finally:
            if acquired and fcntl is not None:
                with contextlib.suppress(Exception):
                    fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    # ---- settings ----------------------------------------------------
    def settings(self) -> dict[str, Any]:
        return read_settings(self.runtime.configuration)

    def save_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = validate_patch(patch, self.settings())
            self.runtime.configuration.patch_services(services_values(cfg))
            try:
                self._write_manual_provider(str(cfg.get("manual_config") or ""))
            except OSError as exc:
                raise ProxyCoreError("手动节点配置写入失败, 设置未生效") from exc
            self._audit("config_change", {"enabled": cfg["enabled"], "port": cfg["port"], "mode": cfg["mode"]})
            return cfg

    def _ensure_secret(self, cfg: dict[str, Any]) -> dict[str, Any]:
        if cfg.get("controller_secret"):
            return cfg
        secret = secrets_module.token_urlsafe(32)
        self.runtime.configuration.patch_services({CONTROLLER_SECRET_KEY: secret})
        return {**cfg, "controller_secret": secret}

    def _write_config(self, cfg: dict[str, Any]) -> None:
        directory = self._dir()
        (directory / "providers").mkdir(parents=True, exist_ok=True, mode=0o700)
        self._write_manual_provider(str(cfg.get("manual_config") or ""))
        fd, temporary = tempfile.mkstemp(prefix=".config-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(build_config(cfg))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._config_path())
        finally:
            with contextlib.suppress(FileNotFoundError):
                Path(temporary).unlink()

    def _write_manual_provider(self, payload: str) -> None:
        """Mirror the pasted node payload into the core's providers directory.

        Manual mode normally inlines the nodes into the generated main config
        (config_builder: mihomo ignores dialer-proxy on provider-loaded
        proxies), so this mirror is a debugging artifact there. It remains
        the live node source for the legacy provider layout used when the
        payload cannot be inlined. The file lives on the shared runtime
        volume so the Web and Worker cores see the same nodes. An empty
        payload removes the file, switching the generated config back to
        subscription/direct.
        """
        directory = self._dir() / "providers"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = directory / "manual.yaml"
        if not payload.strip():
            with contextlib.suppress(FileNotFoundError):
                target.unlink()
            return
        fd, temporary = tempfile.mkstemp(prefix=".manual-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            with contextlib.suppress(FileNotFoundError):
                Path(temporary).unlink()

    # ---- process lifecycle -------------------------------------------
    @staticmethod
    def _pid_alive(pid: int) -> bool:
        def probe() -> bool:
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False

        if not probe():
            return False
        # 僵尸子进程对 kill(0) 仍然成功; 本进程能收割则收割后复查,
        # 跨进程接管(非本进程子进程)时无法收割, 保持 kill(0) 结论。
        with contextlib.suppress(OSError):
            reaped, _ = os.waitpid(pid, os.WNOHANG)
            if reaped == pid:
                return not probe()
        return True

    def _listener_ready(self, cfg: dict[str, Any]) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", int(cfg["port"])), timeout=0.4):
                return True
        except OSError:
            return False

    def _controller_ready(self, cfg: dict[str, Any]) -> bool:
        try:
            return bool(self._controller(cfg).version())
        except CoreControllerError:
            return False

    def _controller(self, cfg: dict[str, Any]) -> CoreController:
        return CoreController(int(cfg["controller_port"]), str(cfg.get("controller_secret") or ""))

    def controller(self) -> CoreController:
        return self._controller(self.settings())

    def is_running(self) -> bool:
        cfg = self.settings()
        if not cfg["enabled"]:
            return False
        return self._listener_ready(cfg) and self._controller_ready(cfg)

    def _stop_child(self) -> bool:
        stopped = False
        process = self.process
        if process is not None:
            if hasattr(os, "killpg"):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=3)
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=3)
            elif process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
            stopped = True
            self.process = None
        record = self._read_pid_record()
        pid = int(record.get("pid") or 0) if record else 0
        if pid and pid != os.getpid() and self._pid_alive(pid) and record is not None:
            # Ownership proof: that child's controller (on its recorded port)
            # must accept the per-installation secret of this install.
            controller_port = int(record.get("controller_port") or 0)
            proof = False
            if controller_port:
                probe = CoreController(controller_port, str(self.settings().get("controller_secret") or ""))
                try:
                    proof = bool(probe.version())
                except CoreControllerError:
                    proof = False
            if proof:
                if hasattr(os, "killpg"):
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(pid, signal.SIGTERM)
                else:
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.kill(pid, signal.SIGTERM)
                stopped = True
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and self._pid_alive(pid):
                    time.sleep(0.1)
                if self._pid_alive(pid):
                    if hasattr(os, "killpg"):
                        with contextlib.suppress(ProcessLookupError, PermissionError):
                            os.killpg(pid, signal.SIGKILL)
                    else:
                        with contextlib.suppress(ProcessLookupError, PermissionError):
                            os.kill(pid, signal.SIGKILL)
        return stopped

    def _disable_takeover(self, reason: str) -> bool:
        """Fall back to the standalone upstream when the core cannot carry traffic."""
        try:
            if not self.settings().get("use_for_app") or self.is_running():
                return False
            self.runtime.configuration.patch_services({USE_FOR_APP_KEY: False})
            refresh = getattr(self.runtime, "refresh_proxy", None)
            if callable(refresh):
                refresh()
            self._audit("takeover_disabled", {"reason": reason})
            return True
        except Exception:
            self._audit("takeover_disable_failed", {"reason": reason})
            return False

    def start(self) -> dict[str, Any]:
        try:
            return self._start()
        except ProxyCoreError as exc:
            if self._disable_takeover("start_failed"):
                raise ProxyCoreError(f"{exc}；已自动关闭应用接管，恢复原出口") from None
            raise
        except Exception:
            disabled = self._disable_takeover("start_failed")
            suffix = "；已自动关闭应用接管，恢复原出口" if disabled else ""
            raise ProxyCoreError(f"代理核心启动失败{suffix}") from None

    def _start(self) -> dict[str, Any]:
        with self._lock, self._lifecycle_lock():
            self._set_manual_stop(False)
            cfg = self.settings()
            if not cfg["enabled"]:
                return {"running": False, "enabled": False, "reason": "disabled"}
            binary = binary_path(self._dir())
            if not binary.exists():
                raise ProxyCoreError("代理核心未安装, 请先在网页端安装核心")
            expected = str(cfg.get("binary_sha256") or "")
            matches, actual = verify_binary(binary, expected)
            if not matches:
                self._audit("integrity_failed", {"sha256": actual})
                raise ProxyCoreError("核心二进制与安装时记录的校验值不一致, 已拒绝启动")
            if not expected:
                with contextlib.suppress(ProxyCoreInstallError):
                    record_manual_binary(self.runtime.configuration, self.runtime.repository, self._dir())
                    cfg = self.settings()
            if self.is_running():
                self._stable_since = time.monotonic()
                return {**self.status(), "already": True}
            cfg = self._ensure_secret(cfg)
            self._write_config(cfg)
            self._stop_child()
            env = {key: value for key, value in os.environ.items() if key in {"PATH", "LANG", "LC_ALL", "TZ"}}
            process = subprocess.Popen(
                [str(binary), "-d", str(self._dir()), "-f", str(self._config_path())],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, cwd=str(self._dir()), env=env,
            )
            self.process = process
            try:
                self._write_pid_record({
                    "pid": process.pid,
                    "mixed_port": int(cfg["port"]),
                    "controller_port": int(cfg["controller_port"]),
                    "started_at": time.time(),
                })
            except Exception:
                self._stop_child()
                self._pid_path().unlink(missing_ok=True)
                raise
            deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
            ready = False
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                if self._listener_ready(cfg) and self._controller_ready(cfg):
                    ready = True
                    break
                time.sleep(0.15)
            if not ready:
                self._stop_child()
                self._pid_path().unlink(missing_ok=True)
                self._audit("start_failed", {"port": cfg["port"], "controller_port": cfg["controller_port"]})
                raise ProxyCoreError("代理核心启动失败, 请检查端口占用与订阅配置")
            self._stable_since = time.monotonic()
            self._audit("start", {"port": cfg["port"], "controller_port": cfg["controller_port"]})
            return {**self.status(), "started": True}

    def stop(self, *, manual: bool = True) -> dict[str, Any]:
        with self._lock, self._lifecycle_lock():
            stopped = self._stop_child()
            self._pid_path().unlink(missing_ok=True)
            if manual:
                self._set_manual_stop(True)
                self._disable_takeover("manual_stop")
            if stopped:
                self._audit("stop", {})
            return {"stopped": stopped, **self.status()}

    def restart(self) -> dict[str, Any]:
        with self._lock:
            self.stop(manual=False)
            return self.start()

    def start_if_enabled(self) -> dict[str, Any]:
        if self._manual_stop_pending():
            self._disable_takeover("manually_stopped")
            return {"running": False, "enabled": bool(self.settings()["enabled"]),
                    "reason": "manually_stopped"}
        if not self.settings()["enabled"]:
            return {"running": False, "enabled": False}
        self._auto_restarts = 0
        try:
            return self.start()
        except ProxyCoreError:
            self._audit("boot_failed", {})
            return {"running": self.is_running(), "enabled": True, "error": "代理核心开机启动失败"}

    def ensure_healthy(self) -> None:
        with self._lock:
            if self._manual_stop_pending():
                self._disable_takeover("manually_stopped")
                return
            now = time.monotonic()
            if self.is_running():
                if not self._stable_since:
                    self._stable_since = now
                if now - self._stable_since >= STABLE_RESET_SECONDS:
                    self._auto_restarts = 0
                return
            if (
                not self.settings()["enabled"]
                or self._auto_restarts >= AUTO_RESTART_MAX
                or now - self._last_auto_restart < AUTO_RESTART_COOLDOWN
            ):
                return
            self._last_auto_restart = now
            self._auto_restarts += 1
        with contextlib.suppress(ProxyCoreError):
            self.start()

    # ---- status ------------------------------------------------------
    def status(self) -> dict[str, Any]:
        cfg = self.settings()
        running = False
        core_version = ""
        if cfg["enabled"] and self._listener_ready(cfg):
            try:
                version = self._controller(cfg).version()
            except CoreControllerError:
                version = {}
            if version:
                running = True
                core_version = str(version.get("version") or "")
        return {
            "enabled": cfg["enabled"],
            "running": running,
            "listener": f"http://127.0.0.1:{cfg['port']}" if cfg["enabled"] else None,
            "mode": cfg["mode"] if cfg["subscription_url"] else "direct",
            "use_for_app": cfg["use_for_app"],
            "subscription_configured": bool(cfg["subscription_url"]),
            "binary_installed": binary_path(self._dir()).exists(),
            "binary_version": cfg["binary_version"],
            "core_version": core_version,
            "manually_stopped": self._manual_stop_pending(),
        }

    def public_state(self) -> dict[str, Any]:
        return {"ok": True, "settings": public_view(self.settings()), "runtime": self.status()}

    # ---- settings operations -----------------------------------------
    def apply(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = self.save_settings(patch)
            self._auto_restarts = 0
            status = self.restart() if cfg["enabled"] else self.stop()
            # Publish the route only after the core is ready (or takeover was
            # auto-disabled); requests must not point at a not-yet-ready loopback.
            refresh = getattr(self.runtime, "refresh_proxy", None)
            if callable(refresh):
                refresh()
            return {"ok": True, "settings": public_view(self.settings()), "runtime": status}

    def set_mode(self, mode: str) -> dict[str, Any]:
        if mode not in MODES:
            raise ValueError("代理模式只支持 rule/global/direct")
        cfg = self.save_settings({"mode": mode})
        if self.is_running() and cfg["subscription_url"]:
            try:
                self.controller().set_mode(mode)
            except CoreControllerError as exc:
                raise ProxyCoreError(str(exc)) from None
        return {"ok": True, **public_view(self.settings())}

    # ---- install -----------------------------------------------------
    def install(self, version: str | None = None) -> dict[str, Any]:
        with self._lock:
            target_version = str(version or DEFAULT_CORE_VERSION)
            # Bootstrap must not ride a core that is not running yet; use the
            # standalone upstream until the managed core can carry traffic.
            endpoint = effective_egress_endpoint(
                self.runtime.configuration, "agent_web", "https://github.com/",
                use_core=self.is_running() and self.settings()["use_for_app"],
            )
            result = install_core(
                self.runtime.configuration, self.runtime.repository,
                target_dir=self._dir(), version=target_version, opener=TransportOpener(endpoint),
            )
            self._auto_restarts = 0
            if self.settings()["enabled"] and not self._manual_stop_pending():
                with contextlib.suppress(ProxyCoreError):
                    self.restart()
            refresh = getattr(self.runtime, "refresh_proxy", None)
            if callable(refresh):
                refresh()
            return {"ok": True, "binary": result}

    # ---- controller operations ---------------------------------------
    def _require_running(self) -> CoreController:
        if not self.is_running():
            raise ProxyCoreError("代理核心未运行")
        return self.controller()

    def nodes(self) -> dict[str, Any]:
        try:
            view = self._require_running().nodes_view()
        except CoreControllerError as exc:
            raise ProxyCoreError(str(exc)) from None
        return {"ok": True, **view}

    def select_node(self, name: Any) -> dict[str, Any]:
        if not isinstance(name, str) or not name.strip() or len(name) > 256:
            raise ValueError("节点名称无效")
        try:
            self._require_running().select(name.strip())
        except CoreControllerError as exc:
            raise ProxyCoreError(str(exc)) from None
        self._audit("select", {})
        return {"ok": True, "selected": name.strip()}

    def delay_test(self, name: Any = None) -> dict[str, Any]:
        try:
            controller = self._require_running()
            if isinstance(name, str) and name.strip():
                result: dict[str, Any] = {"node": name.strip(), **controller.delay(name.strip())}
            else:
                result = {"node": None, "delays": controller.group_delay(GROUP_NAME)}
        except CoreControllerError as exc:
            raise ProxyCoreError(str(exc)) from None
        return {"ok": True, **result}

    def refresh_subscription(self) -> dict[str, Any]:
        cfg = self.settings()
        if str(cfg.get("manual_config") or "").strip():
            # 手动模式的节点文件由应用直接维护: 重新保存配置即完成更新,
            # 没有远端订阅可刷新, 诚实返回而不是报错。
            return {"ok": True, "provider_updated": False, "manual": True,
                    "message": "当前使用手动粘贴的节点配置, 重新保存配置即可更新, 无需刷新订阅"}
        if not cfg["subscription_url"]:
            raise ValueError("尚未配置订阅链接")
        # 订阅 URL 是管理员可配置的出站点, 抓取由 mihomo 进程执行(不受
        # Python 门禁约束): 刷新前先确认解析结果全公网, 未通过则取消本次
        # 刷新(安全审查 2026-11-05 P2)。mihomo 自身的周期抓取仍是已知
        # 边界, 由 config_builder 的私网 DIRECT 与本门共同收敛。
        from ..agents.network import pinned_public_target

        try:
            pinned_public_target(str(cfg["subscription_url"]))
        except ValueError as exc:
            raise ProxyCoreError(f"订阅地址未通过公网校验，已取消刷新（{exc}）") from None
        try:
            self._require_running().update_provider()
        except CoreControllerError as exc:
            raise ProxyCoreError(str(exc)) from None
        return {"ok": True, "provider_updated": True, "subscription": self.subscription_info()}

    def subscription_info(self) -> dict[str, Any]:
        cfg = self.settings()
        url = str(cfg.get("subscription_url") or "")
        if not url:
            return {"configured": False}
        endpoint = effective_egress_endpoint(
            self.runtime.configuration, "agent_web", url,
            use_core=self.is_running() and self.settings()["use_for_app"],
        )
        request = urllib.request.Request(url, headers={"User-Agent": SUBSCRIPTION_USER_AGENT})
        header = ""
        try:
            # 抓取前逐跳公网校验(安全审查 2026-11-05 P2): 直连分支把校验
            # 同轮解析的 IP 钉进连接; 经代理时 CONNECT 保持域名(钉扎会击穿
            # 域名分流), 只取校验性。
            from ..agents.network import pinned_public_target

            if endpoint:
                pinned_public_target(url)
                opener = TransportOpener(endpoint, follow_redirects=False)
            else:
                pinned_ip, real_host = pinned_public_target(url)
                opener = TransportOpener(None, follow_redirects=False, pinned_ip=pinned_ip, real_host=real_host)
            with opener.open(request, timeout=15) as response:
                header = response.headers.get("subscription-userinfo") or ""
        except urllib.error.HTTPError as exc:
            exc.close()
            return {"configured": True, "fetchable": False, "reason": "订阅面板返回错误"}
        except (urllib.error.URLError, OSError, ValueError):
            return {"configured": True, "fetchable": False, "reason": "订阅面板暂时无法访问"}
        info: dict[str, Any] = {"configured": True, "fetchable": True}
        parts: dict[str, int] = {}
        for item in header.split(";"):
            key, sep, value = item.partition("=")
            if not sep:
                continue
            try:
                parts[key.strip().lower()] = int(value.strip())
            except ValueError:
                continue
        for key in ("upload", "download", "total", "expire"):
            if key in parts:
                info[key] = parts[key]
        return info

    def test_egress(self) -> dict[str, Any]:
        cfg = self.settings()
        if not cfg["enabled"]:
            raise ValueError("请先启用代理核心")
        if not self.is_running():
            raise ValueError("请先启动代理核心")
        started = time.monotonic()
        result: dict[str, Any] = {"target": "bangumi", "tested_at": time.time()}
        try:
            with TransportOpener(f"http://127.0.0.1:{int(cfg['port'])}").open(
                urllib.request.Request(EGRESS_TEST_TARGET), timeout=10,
            ) as response:
                response.read(1024)
            result.update(success=True, message="代理核心连接及目标请求成功")
        except urllib.error.HTTPError as exc:
            exc.close()
            result.update(success=False, message=f"HTTP {exc.code}")
        except (urllib.error.URLError, OSError, ValueError):
            result.update(success=False, message="代理核心连接失败或超时")
        result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        return {"ok": True, "result": result}
