"""Exercise a real installation in a new, disposable Compose project. Linux/macOS."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener


def check(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def free_port() -> str:
    with socket.socket(socket.AF_INET) as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


def verify(root: Path, tmp: Path, offline: bool) -> None:
    project = "ani-smoke-" + secrets.token_hex(8)
    password = secrets.token_urlsafe(30) + "Aa1!"
    media = tmp / "media with spaces"
    media.mkdir()
    (media / "probe.txt").write_text("smoke")
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANIPLAYER_", "COMPOSE_"))}
    env.update(ANIPLAYER_PORT=port, ANIPLAYER_BIND="127.0.0.1", ANIPLAYER_MEDIA=str(media),
               ANIPLAYER_MEDIA_READ_ONLY="true", COMPOSE_PROJECT_NAME=project)
    if not offline:
        env["ANIPLAYER_IMAGE"] = f"aniplayer-selfhost:{project}"
    docker = root / "deploy/docker"
    check(not (docker / ".env").exists() and not (docker / "integrations.env").exists(),
          "Use an unconfigured working copy for the installation test")
    compose = ["docker", "compose", "-f", str(docker / "docker-compose.yml")]
    launcher = ["sh", str(root / "install.sh")]
    if offline:
        launcher.append("--offline")

    def call(args, capture=False):
        result = subprocess.run(args, cwd=tmp, env=env, check=True, stdout=subprocess.PIPE if capture else None)
        return result.stdout.decode().strip() if capture else ""

    def api(route, body=None):
        data = json.dumps(body).encode() if body else None
        request = Request(url + route, data, headers={"Content-Type": "application/json", "Origin": url})
        with build_opener(ProxyHandler({})).open(request, timeout=20) as response:
            return json.load(response)

    def containers():
        ids = call([*compose, "ps", "-q"], capture=True).split()
        check(len(ids) == 2, "Expected web and worker")
        return set(ids)

    user = {"username": "InstallTest", "password": password}
    for suffix in ("", "-restore"):
        env["COMPOSE_PROJECT_NAME"] = project + suffix
        check(not call([*compose, "ps", "-a", "-q"], capture=True), "Unexpected existing project")
    env["COMPOSE_PROJECT_NAME"] = project
    try:
        call([*launcher, "doctor"])
        call([*launcher, "install"])
        check(api("/api/v1/auth/state")["initialized"] is False, "Expected an empty server")
        check(api("/api/auth/setup", user)["authenticated"] is True, "First administrator failed")
        original = containers()
        call([*launcher, "install"])
        check(containers() == original, "Repeated install unexpectedly replaced containers")
        call([*launcher, "stop"])
        call([*launcher, "start"])
        call([*launcher, "status"])
        check(api("/api/auth/login", user)["authenticated"] is True, "Account lost on restart")
        call([*compose, "exec", "-T", "worker", "sh", "-ec",
              'test -d /sys/class/net/eth0 && test "$(cat /media/probe.txt)" = smoke && ! touch /media/write-test 2>/dev/null'])
        backups = tmp / "private backups"
        call([*launcher, "backup", "--backup-dir", str(backups)])
        [snapshot] = list(backups.glob("*.zip"))
        with zipfile.ZipFile(snapshot) as z:
            check(z.testzip() is None, "Bad backup")
            z.extract("state.db", tmp)
        with closing(sqlite3.connect((tmp / "state.db").as_uri() + "?mode=ro", uri=True)) as db:
            check(db.execute("SELECT count(*) FROM users").fetchone() == (1,), "Admin was not backed up")
            # Healthy processes alone cannot confirm that the worker can
            # publish a local-only catalog. Check the backed-up result.
            row = db.execute("SELECT value_json FROM status_snapshots ORDER BY id DESC LIMIT 1").fetchone()
            catalog = json.loads(row[0]) if row else {}
            check(catalog.get("ok") is True, "Local library refresh did not publish a snapshot")
            check(catalog.get("qb_health", {}).get("connection_status") == "disabled"
                  and "_qb_index_evidence" not in catalog, "Unexpected inventory for an unconfigured downloader")
        call([*launcher, "upgrade", "--backup-dir", str(backups)])
        check(len(list(backups.glob("*.zip"))) == 2, "Upgrade did not back up the configuration")
        check(containers().isdisjoint(original), "Upgrade must recreate both services")
        check(api("/api/auth/login", user)["authenticated"] is True, "Account lost on upgrade")
        call([*compose, "exec", "-T", "worker", "test", "-d", "/sys/class/net/eth0"])
        env["COMPOSE_PROJECT_NAME"] = project + "-restore"
        env["ANIPLAYER_PORT"] = free_port()
        url = f"http://127.0.0.1:{env['ANIPLAYER_PORT']}"
        call([*launcher, "install", "--restore-from", str(snapshot)])
        check(api("/api/auth/login", user)["authenticated"] is True, "Restored login failed")
        print("Verified fresh install, bootstrap, repeat, stop/start, upgrade, network, backup and recovery.")
    except Exception:
        subprocess.run([*compose, "logs", "--tail", "50"], cwd=tmp, env=env, check=False)
        raise
    finally:
        # Only generated project names and test volumes are ever removed.
        for suffix in ("-restore", ""):
            env["COMPOSE_PROJECT_NAME"] = project + suffix
            subprocess.run([*compose, "down", "-v"], cwd=tmp, env=env, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aniplayer-test-") as tmp:
        verify(args.root.resolve(), Path(tmp).resolve(), args.offline)
