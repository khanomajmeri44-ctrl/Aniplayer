"""Admin-configurable service port (VULN-free feature; runtime rebind helper).

The web process binds its port at startup (uvicorn), so a port change always
requires a process restart. This module provides:

- persistence of the configured port in ``services.server_port``
  (app_settings), which overrides ``AB_MONITOR_PORT`` on the next start;
- a bindability pre-check so an admin cannot save a port that is already
  taken on this host (which would leave the service dead after restart);
- a detached root helper that applies the change: patch the systemd unit's
  ``--port``/``Environment=AB_MONITOR_PORT`` lines, daemon-reload, restart,
  poll health on the new port, and automatically roll back to the previous
  port when the service does not become healthy.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

from ..capabilities.configuration import ConfiguredRuntime

SERVICE_NAME = os.getenv("ANIPLAYER_SERVICE_NAME", "ab-bangumi-monitor.service")
UNIT_PATH = os.getenv("ANIPLAYER_UNIT_PATH", f"/etc/systemd/system/{SERVICE_NAME}")
HELPER_PATH = "/usr/local/lib/aniplayer/server-port-helper"
HEALTH_TIMEOUT_SECONDS = 25

HELPER_SCRIPT = """#!/usr/bin/env python3
'''AniPlayer server-port helper - narrow root surface for the port feature.

Usage: server-port-helper apply <service> <unit-path> <new-port> <prev-port>
                             [health-timeout]
Rolls back to prev-port automatically when the service does not become
healthy on the new port.
'''
import json
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def set_port_in_unit(unit_path, port):
    with open(unit_path, "r", encoding="utf-8") as handle:
        text = handle.read()
    text = re.sub(r"(--port\\s+)\\d+", lambda m: m.group(1) + str(port), text)
    text = re.sub(r"(AB_MONITOR_PORT=)\\d+", lambda m: m.group(1) + str(port), text)
    with open(unit_path, "w", encoding="utf-8") as handle:
        handle.write(text)


def persist_port(db_path, port):
    connection = sqlite3.connect(db_path, timeout=15)
    try:
        row = connection.execute(
            "select value_json from app_settings where id = 1").fetchone()
        value = json.loads(row[0]) if row else {}
        services = value.get("services") or {}
        services["server_port"] = int(port)
        value["services"] = services
        connection.execute(
            "insert into app_settings(id, value_json, updated_at) values(1, ?, ?) "
            "on conflict(id) do update set value_json = excluded.value_json, "
            "updated_at = excluded.updated_at",
            (json.dumps(value, ensure_ascii=False), time.time()),
        )
        connection.commit()
    finally:
        connection.close()


def healthy(port, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/health", timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.5)
    return False


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "check":
        print("ok")
        return 0
    if len(sys.argv) < 5:
        print("usage: apply <service> <unit> <new-port> <prev-port> [timeout]", file=sys.stderr)
        return 2
    service, unit = sys.argv[1], sys.argv[2]
    new_port, prev_port = int(sys.argv[3]), int(sys.argv[4])
    timeout = int(sys.argv[5]) if len(sys.argv) > 5 else 25
    db = "/opt/ab-bangumi-monitor/state.db"

    set_port_in_unit(unit, new_port)
    if run(["systemctl", "daemon-reload"]).returncode != 0:
        print("daemon-reload failed", file=sys.stderr)
        return 2
    run(["systemctl", "restart", service])
    if healthy(new_port, timeout):
        persist_port(db, new_port)
        print("ok")
        return 0

    print(f"service not healthy on {new_port}; rolling back to {prev_port}", file=sys.stderr)
    set_port_in_unit(unit, prev_port)
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "restart", service])
    if healthy(prev_port, timeout):
        persist_port(db, prev_port)
        print("rolled back")
        return 3
    print("rollback failed; manual recovery required", file=sys.stderr)
    return 4


if __name__ == "__main__":
    sys.exit(main())
"""


class ServerPortError(RuntimeError):
    pass


def configured_port(runtime: ConfiguredRuntime) -> int | None:
    """Port persisted by an admin (services.server_port), if any."""
    services = runtime.configuration.private_payload().get("services") or {}
    value = services.get("server_port")
    try:
        number = int(value) if value is not None else 0
    except (TypeError, ValueError):
        return None
    return number if 1 <= number <= 65535 else None


def read_persisted_port_from_db(db_path: Path | str) -> int | None:
    """Standalone read used by the ``python -m ab_monitor`` entry point."""
    try:
        connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return None
    try:
        row = connection.execute("select value_json from app_settings where id = 1").fetchone()
    except sqlite3.Error:
        return None
    finally:
        connection.close()
    if not row:
        return None
    try:
        services = json.loads(row[0]).get("services") or {}
        number = int(services.get("server_port") or 0)
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
    return number if 1 <= number <= 65535 else None


def port_bindable(port: int) -> tuple[bool, str]:
    """Can a fresh listener bind this port on all interfaces right now?"""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # 与 uvicorn 同款 SO_REUSEADDR: 刚换下来的端口处于 TIME_WAIT 时,
        # 无此选项会误报"已被占用", 而真实服务其实能正常绑定。
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("0.0.0.0", port))
        return True, ""
    except OSError as exc:
        return False, str(exc)
    finally:
        probe.close()


def save_port(runtime: ConfiguredRuntime, port: int) -> None:
    runtime.configuration.patch_services({"server_port": int(port)})


def helper_available() -> bool:
    if os.geteuid() == 0:
        return Path(HELPER_PATH).is_file() and os.access(HELPER_PATH, os.X_OK)
    try:
        probe = subprocess.run(
            ["sudo", "-n", HELPER_PATH, "check"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


def spawn_apply(prev_port: int, new_port: int, db_path: Path | str) -> bool:
    """Fire the detached restart helper; returns False when it is not installed.

    The helper survives this process (it is the process being restarted) and
    performs: unit patch -> restart -> health poll -> automatic rollback to
    prev_port. db_path is currently unused by the helper (it hardcodes the
    production state.db) but is kept for parity with future unit tests.
    """
    del db_path
    if not helper_available():
        return False
    command = [sys.executable, HELPER_PATH, "apply", SERVICE_NAME, UNIT_PATH,
               str(new_port), str(prev_port), str(HEALTH_TIMEOUT_SECONDS)]
    if os.geteuid() != 0:
        command = ["sudo", "-n", *command]
    try:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    return True
