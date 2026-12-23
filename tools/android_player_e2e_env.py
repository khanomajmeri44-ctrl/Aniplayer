#!/usr/bin/env python3
# ruff: noqa: RUF002, RUF003
"""安卓播放器端到端隔离环境 - 真实媒体素材（Re:Zero S4 E83/E84）+ 真实弹幕缓存。

所有状态写入 .weaknet/rezero-e2e/，不触碰生产。媒体与弹幕缓存行复制自生产服务器
（弹幕 match 行按本机新路径重算 fingerprint 后落库，评论行按 dandanplay 剧集 id 直存）。
模拟器经 10.0.2.2 回环访问本环境（network_security_config 已豁免该域明文）。

前置：
  - .weaknet/rezero-e2e/media/Re：从零开始的异世界生活 夺还篇/Season 4/*.mkv（真实文件）
  - .weaknet/rezero-e2e/danmaku_seed.json（生产导出：match_rows + comments）

用法：
  .venv/bin/python tools/android_player_e2e_env.py setup
  .venv/bin/python tools/android_player_e2e_env.py status
  .venv/bin/python tools/android_player_e2e_env.py stop
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WORK = REPO / ".weaknet" / "rezero-e2e"
OWNER = WORK / "owner.json"
ROOT = WORK / "root"
MEDIA = WORK / "media"
SEED = WORK / "danmaku_seed.json"
STATE_DB = ROOT / "state.db"
PID_FILE = WORK / "server.pid"
LOG_FILE = WORK / "server.log"
CRED_FILE = WORK / "credentials.json"
PORT = int(os.getenv("REZERO_PORT", "17984"))
BASE = f"http://127.0.0.1:{PORT}"
ACCOUNT = "rezero-e2e"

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
    "AB_MONITOR_FFMPEG": str(REPO / ".local-artifacts/ffmpeg/bin/ffmpeg"),
    # 注意：.local-artifacts/ffmpeg/bin/ffprobe 当前是 ffmpeg 9.0 的误拷贝（不识别
    # -show_entries）；真实可用的探测二进制是 ffprobe.6.0.bak（4.4-tessus）。
    "AB_MONITOR_FFPROBE": str(REPO / ".local-artifacts/ffmpeg/bin/ffprobe.6.0.bak"),
    "AB_MONITOR_AUTH": str(ROOT / "auth.json"),
    "AB_MONITOR_APP_SETTINGS": str(ROOT / "app-settings.json"),
    "AB_MONITOR_STATIC": str(REPO / "static"),
    "AB_MONITOR_CACHE": str(ROOT / "cache.json"),
    "AB_MONITOR_STATUS_CACHE": str(ROOT / "status-cache.json"),
    "AB_MONITOR_OVERRIDES": str(ROOT / "overrides.json"),
    "AB_MONITOR_TRANSCODE_MULTI_VARIANT": os.getenv("REZERO_MULTI_VARIANT", "0"),
    "AB_MONITOR_TRANSCODE_MAX_ACTIVE": os.getenv("REZERO_MAX_ACTIVE", "2"),
    "AB_MONITOR_TRANSCODE_SEGMENT_SECONDS": "2",
    "AB_MONITOR_TRANSCODE_READRATE": os.getenv("REZERO_READRATE", "0"),
    "AB_MONITOR_QB_URL": "http://127.0.0.1:1",
    "AB_MONITOR_AB_URL": "http://127.0.0.1:1",
    "AB_MONITOR_AB_DB": str(ROOT / "nope.db"),
    "AB_MONITOR_AB_CONFIG": str(ROOT / "nope-config.json"),
    "AB_MONITOR_DOWNLOADS_HOST": str(MEDIA),
    "AB_MONITOR_PROXY": "",
    "PYTHONPATH": str(REPO / "backend"),
}


def http(method: str, path: str, body: dict | None = None, cookie: str | None = None, timeout: int = 30) -> tuple[int, dict | str]:
    request = urllib.request.Request(f"{BASE}{path}", method=method)
    request.add_header("Content-Type", "application/json")
    if cookie:
        request.add_header("Cookie", f"ab_monitor_session={cookie}")
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(request, data=data, timeout=timeout) as response:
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


def wait_health(deadline_s: float = 90) -> bool:
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        try:
            status, _ = http("GET", "/health/ready", timeout=5)
            if status == 200:
                return True
        except Exception:
            pass
        time.sleep(1)
    return False


def identity(pid: int) -> str:
    result = subprocess.run(["ps", "-p", str(pid), "-o", "lstart=", "-o", "command="], capture_output=True, text=True, check=False)
    return result.stdout.strip()


def video_fingerprint(path: Path) -> str:
    # 与 backend/ab_monitor/services/danmaku.py::video_fingerprint 相同的键源；
    # 此处内联以免环境脚本依赖 backend import。
    stat = path.stat()
    raw = f"{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8", "surrogateescape")
    return hashlib.sha256(raw).hexdigest()


def ensure_media() -> list[Path]:
    season = MEDIA / "Re：从零开始的异世界生活 夺还篇" / "Season 4"
    files = sorted(season.glob("*.mkv"))
    if not files:
        raise RuntimeError(f"real media missing under {season}; copy E83/E84 first")
    return files


def seed_danmaku(files: list[Path]) -> None:
    if not SEED.is_file():
        raise RuntimeError(f"danmaku seed missing: {SEED}")
    data = json.loads(SEED.read_text())
    match_rows = data.get("match_rows") or []
    comments = data.get("comments") or {}
    if not match_rows or not comments:
        raise RuntimeError("danmaku seed incomplete (need match_rows + comments)")
    now = time.time()
    far = now + 30 * 24 * 60 * 60
    db = sqlite3.connect(STATE_DB)
    try:
        seeded_matches = 0
        for row in match_rows:
            episode_id = str((row["value_json"].get("selected") or {}).get("episode_id") or "")
            # match 行的 value_json 直接是内层 value（state/selected/candidates）。
            inner = row["value_json"]
            for path in files:
                target_id = comments.get(episode_id) and path.name.endswith(f"S04E{84 if episode_id == '192420018' else 83}.mkv")
                if not target_id:
                    continue
                fingerprint = video_fingerprint(path)
                db.execute(
                    "insert or replace into cache_entries(namespace, cache_key, value_json, created_at, updated_at, expires_at)"
                    " values(?,?,?,?,?,?)",
                    ("dandan_match", fingerprint, json.dumps(inner, ensure_ascii=False), now, now, far),
                )
                seeded_matches += 1
        for episode_id, value in comments.items():
            db.execute(
                "insert or replace into cache_entries(namespace, cache_key, value_json, created_at, updated_at, expires_at)"
                " values(?,?,?,?,?,?)",
                ("dandan_comments", str(episode_id), json.dumps(value, ensure_ascii=False), now, now, far),
            )
        db.commit()
        print(f"danmaku seed: {seeded_matches} match rows + {len(comments)} comment rows")
    finally:
        db.close()


def wait_for_scan(cookie: str, job_id: str, timeout_s: float = 180) -> None:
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
                raise RuntimeError(f"media scan {job_id} {job['status']}")
        time.sleep(2)
    raise RuntimeError(f"media scan {job_id} did not succeed within {timeout_s}s")


def boot() -> list[subprocess.Popen]:
    ensure_media()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", PORT))
    for directory in (ROOT, ROOT / "uploads", ROOT / "transcode-cache"):
        directory.mkdir(parents=True, exist_ok=True)
    log = LOG_FILE.open("ab")
    processes: list[subprocess.Popen] = []
    processes.append(subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "ab_monitor.main:app", "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=REPO, env=ENV, stdout=log, stderr=subprocess.STDOUT,
    ))
    processes.append(subprocess.Popen([sys.executable, "-m", "ab_monitor.worker"], cwd=REPO, env=ENV, stdout=log, stderr=subprocess.STDOUT))
    PID_FILE.write_text(json.dumps([{"pid": p.pid, "identity": identity(p.pid)} for p in processes]))
    print(f"server pid={processes[0].pid} worker pid={processes[1].pid} log={LOG_FILE}")
    if not wait_health():
        print("health check failed; tail of log:")
        print("\n".join(LOG_FILE.read_text(errors="replace").splitlines()[-30:]))
        stop()
        raise RuntimeError("health gate failed")
    return processes


def start() -> int:
    """Reuse an already-bootstrapped runtime (setup ran before)."""
    if PID_FILE.exists():
        raise RuntimeError("owned process file exists; environment already running")
    if not STATE_DB.is_file():
        raise RuntimeError("runtime has no state; run setup first")
    boot()
    cred = json.loads(CRED_FILE.read_text()) if CRED_FILE.is_file() else {}
    print(f"OK base={BASE} account={cred.get('username')} credentials={CRED_FILE}")
    return 0


def setup() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    if PID_FILE.exists():
        raise RuntimeError("owned process file exists; stop this environment before setup")
    if any(ROOT.glob("*")):
        raise RuntimeError("runtime already contains state; archive this owned runtime first")
    files = ensure_media()
    owner = {"repo": str(REPO), "root": str(WORK), "port": PORT, "createdAt": time.time(), "realMedia": True}
    with OWNER.open("x") as handle:
        json.dump(owner, handle)
    ROOT.mkdir(exist_ok=True)
    # 弹幕 gating：占位凭据即可让 config.configured 为真（种子缓存命中不打真 API）。
    (ROOT / "app-settings.json").write_text(json.dumps({
        "danmaku": {"app_id": "e2e-placeholder", "app_secret_1": "e2e-placeholder"},
    }, ensure_ascii=False))
    password = os.getenv("ANIPLAYER_REZERO_PASSWORD") or ("rz-" + secrets.token_urlsafe(12))
    boot()
    status, payload = http("POST", "/api/auth/setup", {"username": ACCOUNT, "password": password})
    if status != 200:
        status, payload = http("POST", "/api/auth/login", {"username": ACCOUNT, "password": password})
    if status != 200:
        print(f"bootstrap account failed: {status} {payload}")
        stop()
        return 1
    cookie_pair = (payload.get("set_cookie") or "").split(";")[0]
    cookie = cookie_pair.split("=", 1)[1] if "=" in cookie_pair else ""
    if not cookie:
        raise RuntimeError("test authentication did not return a session")
    CRED_FILE.write_text(json.dumps({"base": BASE, "username": ACCOUNT, "password": password, "cookie": cookie}, ensure_ascii=False))
    CRED_FILE.chmod(0o600)
    status, payload = http("GET", "/api/v1/media-roots", None, cookie)
    existing = [row for row in (payload.get("items") or []) if str(row.get("host_path") or "") == str(MEDIA)]
    if existing:
        root_id = existing[0].get("id")
    else:
        status, payload = http("POST", "/api/v1/media-roots", {"name": "rezero-e2e", "host_path": str(MEDIA), "downloader_path": str(MEDIA), "is_primary": True}, cookie)
        if status != 200:
            print(f"media-root failed: {status} {json.dumps(payload, ensure_ascii=False)[:200]}")
            stop()
            return 1
        root_id = payload.get("item", {}).get("id")
    status, payload = http("POST", f"/api/v1/media-roots/{root_id}/scan?full=true", {}, cookie, timeout=120)
    if status != 200 or not isinstance(payload, dict) or not payload.get("job", {}).get("id"):
        print(f"scan queue failed: {status} {json.dumps(payload, ensure_ascii=False)[:200]}")
        stop()
        return 1
    wait_for_scan(cookie, str(payload["job"]["id"]))
    status, reviews = http("GET", "/api/v1/scrape/reviews", None, cookie)
    for review in (reviews.get("items") or []) if isinstance(reviews, dict) else []:
        item_id = review.get("item_id") or review.get("id")
        if item_id:
            http("POST", f"/api/v1/scrape/reviews/{item_id}/resolve", {"action": "ignore"}, cookie)
    status, payload = http("GET", "/api/v1/catalog", None, cookie)
    items = payload.get("items") or []
    if not items:
        print("catalog empty after scan")
        stop()
        return 1
    for item in items[:5]:
        print(f"  id={item.get('id')} title={item.get('title')!r}")
    seed_danmaku(files)
    # 打一遍弹幕接口验证种子命中（state 必须 ready 且 count>0）。
    bangumi_id = int(items[0]["id"])
    for episode in (83, 84):
        status, payload = http("GET", f"/api/v1/danmaku?bangumi_id={bangumi_id}&episode={episode}&file=0", None, cookie, timeout=30)
        state = payload.get("state") if isinstance(payload, dict) else "?"
        count = payload.get("count") if isinstance(payload, dict) else "?"
        print(f"danmaku E{episode}: state={state} count={count}")
        if state != "ready" or not count:
            print("danmaku seed verification FAILED")
            stop()
            return 1
    print(f"OK base={BASE} account={ACCOUNT} credentials={CRED_FILE}")
    return 0


def status() -> int:
    if not PID_FILE.exists():
        print("not running")
        return 1
    ok = wait_health(3)
    print("health:", "ok" if ok else "fail")
    if ok and CRED_FILE.is_file():
        cred = json.loads(CRED_FILE.read_text())
        status, payload = http("GET", "/api/v1/catalog", None, cred["cookie"])
        if status != 200 or not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            print(f"catalog unavailable (HTTP {status})")
            return 1
        items = payload["items"]
        print(f"base={BASE} account={ACCOUNT} catalog={len(items)}")
    return 0 if ok else 1


def stop() -> int:
    if not PID_FILE.exists():
        print("no pid file")
        return 0
    owner = json.loads(OWNER.read_text())
    if owner.get("repo") != str(REPO) or owner.get("root") != str(WORK):
        raise RuntimeError("runtime ownership mismatch")
    for entry in json.loads(PID_FILE.read_text()):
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
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action not in {"setup", "start", "status", "stop"}:
        raise SystemExit("expected setup|start|status|stop")
    try:
        handler = {"setup": setup, "start": start, "status": status, "stop": stop}[action]
        sys.exit(handler())
    except Exception:
        if action in {"setup", "start"} and PID_FILE.exists():
            stop()
        raise
