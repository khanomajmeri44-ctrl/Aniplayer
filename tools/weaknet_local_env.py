#!/usr/bin/env python3
# ruff: noqa: RUF002, RUF003
"""弱网测试隔离环境 - 本地启动完整 FastAPI 服务 + 媒体库扫描 + 测试账号。

不触碰生产：所有状态写入 .weaknet/，媒体来自 .weaknet/recovery/media（合成测试片段）。
用法：
  python3 tools/weaknet_local_env.py setup   # 启动服务、建号、扫库，输出访问信息
  python3 tools/weaknet_local_env.py stop    # 停止服务
"""
from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WORK = REPO / ".weaknet" / "recovery"
OWNER = WORK / "owner.json"
ROOT = WORK / "root"
MEDIA = WORK / "media"
STATE_DB = ROOT / "state.db"
PID_FILE = WORK / "server.pid"
LOG_FILE = WORK / "server.log"
PORT = int(os.getenv("WEAKNET_PORT", "17910"))
BASE = f"http://127.0.0.1:{PORT}"

ENV = {
    **os.environ,
    "AB_MONITOR_ROOT": str(ROOT),
    "AB_MONITOR_LEGACY_MODULE": str(REPO / "ab_bangumi_monitor.py"),
    "AB_MONITOR_STATE_DB": str(STATE_DB),
    "AB_MONITOR_FRONTEND": str(REPO / "frontend-dist"),
    "AB_MONITOR_UPLOAD_DIR": str(ROOT / "uploads"),
    "AB_MONITOR_HOST": "127.0.0.1",
    "AB_MONITOR_PORT": str(PORT),
    "AB_MONITOR_REQUIRE_WORKER": "0",
    "AB_MONITOR_TRANSCODE_DIR": str(ROOT / "transcode-cache"),
    "AB_MONITOR_FFMPEG": os.getenv("WEAKNET_FFMPEG") or shutil.which("ffmpeg") or str(REPO / ".local-artifacts/ffmpeg/bin/ffmpeg"),
    "AB_MONITOR_FFPROBE": os.getenv("WEAKNET_FFPROBE") or shutil.which("ffprobe") or str(REPO / ".local-artifacts/ffmpeg/bin/ffprobe"),
    "AB_MONITOR_AUTH": str(ROOT / "auth.json"),
    "AB_MONITOR_APP_SETTINGS": str(ROOT / "app-settings.json"),
    "AB_MONITOR_STATIC": str(REPO / "static"),
    "AB_MONITOR_CACHE": str(ROOT / "cache.json"),
    "AB_MONITOR_STATUS_CACHE": str(ROOT / "status-cache.json"),
    "AB_MONITOR_OVERRIDES": str(ROOT / "overrides.json"),
    "AB_MONITOR_TRANSCODE_MULTI_VARIANT": os.getenv("WEAKNET_MULTI_VARIANT", "1"),
    "AB_MONITOR_TRANSCODE_MAX_ACTIVE": os.getenv("WEAKNET_MAX_ACTIVE", "2"),
    "AB_MONITOR_TRANSCODE_SEGMENT_SECONDS": "2",
    "AB_MONITOR_TRANSCODE_READRATE": os.getenv("WEAKNET_READRATE", "0"),
    # A nonempty endpoint opts the library into qB inventory verification.
    # Synthetic fixtures have no download task or qB inventory.
    "AB_MONITOR_QB_URL": "",
    "AB_MONITOR_QB_USERNAME": "",
    "AB_MONITOR_QB_PASSWORD": "",
    "AB_MONITOR_AB_URL": "http://127.0.0.1:1",
    "AB_MONITOR_AB_DB": str(ROOT / "nope.db"),
    "AB_MONITOR_AB_CONFIG": str(ROOT / "nope-config.json"),
    "AB_MONITOR_DOWNLOADS_HOST": str(MEDIA),
    "AB_MONITOR_PROXY": "",
    "PYTHONPATH": str(REPO / "backend"),
}


def http(method: str, path: str, body: dict | None = None, cookie: str | None = None) -> tuple[int, dict | str]:
    request = urllib.request.Request(f"{BASE}{path}", method=method)
    request.add_header("Content-Type", "application/json")
    request.add_header("Origin", BASE)
    if cookie:
        # cookie 参数是裸值；这里补上名称。
        request.add_header("Cookie", f"ab_monitor_session={cookie}")
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(request, data=data, timeout=20) as response:
            payload = response.read().decode()
            set_cookie = response.headers.get("Set-Cookie", "")
            try:
                parsed = json.loads(payload) if payload else {}
            except json.JSONDecodeError:
                parsed = {"raw": payload}
            if isinstance(parsed, dict):
                parsed = {**parsed, "set_cookie": set_cookie}
            return response.status, parsed
    except urllib.error.HTTPError as exc:
        return exc.code, {"raw": exc.read().decode()[:400]}


def wait_health(deadline_s: float = 60) -> bool:
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        try:
            status, _ = http("GET", "/health/ready")
            if status == 200:
                return True
        except Exception:
            pass
        time.sleep(1)
    return False


def identity(pid: int) -> str:
    result = subprocess.run(["ps", "-p", str(pid), "-o", "lstart=", "-o", "command="], capture_output=True, text=True, check=False)
    return result.stdout.strip()


def wait_for_scan(cookie: str, job_id: str, timeout_s: float = 90) -> None:
    """An absent or failed scan is not a completed scan."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        status, payload = http("GET", "/api/v1/jobs", None, cookie)
        if status != 200 or not isinstance(payload, dict):
            raise RuntimeError(f"scan status HTTP {status}")
        job = next((row for row in payload.get("jobs", []) if row.get("id") == job_id), None)
        if job is not None:
            if job.get("status") == "succeeded":
                return
            if job.get("status") in {"failed", "canceled", "cancelled"}:
                raise RuntimeError(f"synthetic media scan {job_id} {job['status']}")
        time.sleep(1)
    raise RuntimeError(f"synthetic media scan {job_id} did not succeed within {timeout_s}s")


def _session_cookie(status: int, payload: dict | str) -> str:
    from http.cookies import SimpleCookie

    if status != 200 or not isinstance(payload, dict) or payload.get("ok") is False:
        return ""
    cookies: SimpleCookie = SimpleCookie()
    cookies.load(payload.get("set_cookie") or "")
    session = cookies.get("ab_monitor_session")
    return session.value if session else ""


def bootstrap_accounts() -> tuple[str, str]:
    admin_password = os.getenv("ANIPLAYER_WEAKNET_ADMIN_PASSWORD") or ("wn-" + secrets.token_urlsafe(12))
    guest_password = os.getenv("ANIPLAYER_WEAKNET_GUEST_PASSWORD") or ("wn-" + secrets.token_urlsafe(12))
    owner = {"username": "weaknet", "password": admin_password}
    status, payload = http("POST", "/api/auth/setup", owner)
    cookie = _session_cookie(status, payload)
    if not cookie:
        status, payload = http("POST", "/api/auth/login", owner)
        cookie = _session_cookie(status, payload)
    if not cookie:
        raise RuntimeError(f"test owner login failed (HTTP {status})")
    guest = {"username": "weaknet2", "password": guest_password}
    status, created = http("POST", "/api/users", {
        **guest, "permissions": ["monitor.view"], "daily_traffic_limit_gb": 0,
    }, cookie)
    if status != 200 or not isinstance(created, dict) or not created.get("ok"):
        raise RuntimeError(f"test guest creation failed (HTTP {status})")
    status, payload = http("POST", "/api/auth/login", guest)
    guest_cookie = _session_cookie(status, payload)
    if not guest_cookie or guest_cookie == cookie:
        raise RuntimeError(f"test guest login did not return a separate session (HTTP {status})")
    return cookie, guest_cookie


def _write_session(payload: dict) -> None:
    path = WORK / "session.json"
    # Exclusive creation protects both pre-existing sessions and symlinks.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)


def verify_playable_catalog(items: list[dict], cookie: str) -> None:
    for item in items:
        status, catalog = http("GET", f"/api/v1/library/{int(item['id'])}/episodes", None, cookie)
        if status != 200 or not isinstance(catalog, dict) or not any(
            ep.get("playable") for ep in catalog.get("items", []) if isinstance(ep, dict)
        ):
            raise RuntimeError("test media scan returned no playable episode; session was not written")


def setup() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    if WORK.resolve() != WORK or ROOT.is_symlink() or MEDIA.resolve() != MEDIA:
        raise RuntimeError("test runtime must stay in this checkout")
    if PID_FILE.exists() or PID_FILE.is_symlink():
        raise RuntimeError("owned process file exists; stop this environment before setup")
    if any(path.exists() or path.is_symlink() for path in (OWNER, WORK / "session.json", LOG_FILE)):
        raise RuntimeError("existing recovery setup artifacts must be preserved")
    if any(ROOT.glob("*")):
        raise RuntimeError("runtime already contains state; use its saved session or archive this owned runtime before creating a fresh environment")
    if not any(MEDIA.rglob("*.mp4")):
        raise RuntimeError("generate synthetic fixtures first: tools/weaknet_generate_media.py")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", PORT))
    owner = {"repo": str(REPO), "root": str(WORK), "port": PORT, "createdAt": time.time(), "syntheticOnly": True, "transcodeReadrate": ENV["AB_MONITOR_TRANSCODE_READRATE"]}
    with OWNER.open("x") as handle:
        json.dump(owner, handle)
    for directory in (ROOT, ROOT / "uploads", ROOT / "transcode-cache"):
        directory.mkdir(parents=True, exist_ok=True)
    # Only this invocation owns the newly created runtime. A rejected duplicate
    # setup must never stop the process recorded by a different invocation.
    try:
        return _start_runtime()
    except BaseException:
        if PID_FILE.exists():
            stop()
        raise


def _start_runtime() -> int:
    log = LOG_FILE.open("xb")
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "ab_monitor.main:app", "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=REPO,
        env=ENV,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    PID_FILE.write_text(json.dumps([{ "pid": process.pid, "identity": identity(process.pid) }]))
    print(f"server pid={process.pid} log={LOG_FILE}")
    worker_process = subprocess.Popen(
        [sys.executable, "-m", "ab_monitor.worker"],
        cwd=REPO,
        env=ENV,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    PID_FILE.write_text(json.dumps([{ "pid": process.pid, "identity": identity(process.pid) }, { "pid": worker_process.pid, "identity": identity(worker_process.pid) }]))
    print(f"worker pid={worker_process.pid}")
    if not wait_health():
        raise RuntimeError("health check failed; inspect the local server log")
    print("health ready")
    cookie, guest_cookie = bootstrap_accounts()
    # 注册媒体根并扫描（downloads_host 迁移可能已建同路径根，先查再建）。
    status, payload = http("GET", "/api/v1/media-roots", None, cookie)
    existing = [
        row for row in (payload.get("items") or [])
        if str(row.get("host_path") or "") == str(MEDIA)
    ]
    if existing:
        root_id = existing[0].get("id")
        print(f"media-root exists: id={root_id}")
    else:
        status, payload = http("POST", "/api/v1/media-roots", {"name": "weaknet", "host_path": str(MEDIA), "downloader_path": str(MEDIA), "is_primary": True}, cookie)
        if status != 200 or not isinstance(payload, dict):
            raise RuntimeError(f"test media root creation failed (HTTP {status})")
        root_id = payload.get("item", {}).get("id")
    status, payload = http("POST", f"/api/v1/media-roots/{root_id}/scan?full=true", {}, cookie)
    print(f"synthetic scan HTTP {status}")
    if status != 200 or not isinstance(payload, dict) or not payload.get("job", {}).get("id"):
        raise RuntimeError("synthetic media scan was not queued")
    wait_for_scan(cookie, str(payload["job"]["id"]))
    # 隔离环境没有外部刮削匹配：低置信度待确认项直接以目录名入库。
    status, reviews = http("GET", "/api/v1/scrape/reviews", None, cookie)
    for review in (reviews.get("items") or []) if isinstance(reviews, dict) else []:
        item_id = review.get("item_id") or review.get("id")
        if item_id:
            http("POST", f"/api/v1/scrape/reviews/{item_id}/resolve", {"action": "ignore"}, cookie)
            print(f"ignored scrape review item={item_id}")
    status, payload = http("GET", "/api/v1/catalog", None, cookie)
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"synthetic catalog HTTP {status}")
    items = payload.get("items") or []
    if not items or any(not item.get("id") for item in items):
        raise RuntimeError("synthetic catalog has no usable media; session was not written")
    verify_playable_catalog(items, cookie)
    print(f"catalog items: {len(items)}")
    for item in items[:5]:
        print(f"  id={item.get('id')} title={item.get('title')!r}")
    _write_session({
        "cookie": cookie, "guestCookie": guest_cookie, "base": BASE,
        "items": [{"id": item.get("id"), "title": item.get("title")} for item in items[:5]],
    })
    print(f"wrote {WORK/'session.json'} (credentials omitted)")
    return 0


def stop() -> int:
    if not PID_FILE.exists():
        print("no pid file")
        return 0
    owner = json.loads(OWNER.read_text())
    if owner.get("repo") != str(REPO) or owner.get("root") != str(WORK):
        raise RuntimeError("runtime ownership mismatch")
    entries = json.loads(PID_FILE.read_text())
    for entry in entries:
        pid = int(entry["pid"])
        if not entry.get("identity") or identity(pid) != entry["identity"]:
            continue
        os.kill(pid, signal.SIGTERM)
        for _ in range(20):
            if identity(pid) != entry["identity"]:
                break
            time.sleep(0.5)
        if identity(pid) == entry["identity"]:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
    PID_FILE.unlink(missing_ok=True)
    print("stopped")
    return 0


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "setup"
    if action not in {"setup", "stop"}:
        raise SystemExit("expected setup or stop")
    sys.exit(setup() if action == "setup" else stop())
