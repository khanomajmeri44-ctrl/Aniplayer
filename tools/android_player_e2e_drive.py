#!/usr/bin/env python3
# ruff: noqa: RUF002, RUF003
"""安卓播放器 e2e 驱动 - adb 自动化登录/导航/计时采集（配合 android_player_e2e_env.py）。

用法（本机执行）:
  python3 tools/android_player_e2e_drive.py login
  python3 tools/android_player_e2e_drive.py open 84          # 详情页点第84集进播放器
  python3 tools/android_player_e2e_drive.py markers --since <epoch-ms>
  python3 tools/android_player_e2e_drive.py stress --cycles 10
依赖: adb(uiautomator dump)、隔离环境已在运行。仅与模拟器交互，不触碰生产。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ADB = str(Path.home() / "Library/Android/Sdk/platform-tools/adb")
SERIAL = "emulator-5554"
PACKAGE = "app.aniplayer.debug"
ACTIVITY = "app.aniplayer.MainActivity"
CRED_FILE = REPO / ".weaknet" / "rezero-e2e" / "credentials.json"


def adb(*args: str, timeout: float = 30) -> str:
    result = subprocess.run([ADB, "-s", SERIAL, *args], capture_output=True, text=True, timeout=timeout)
    return (result.stdout or "") + (result.stderr or "")


def shell(command: str, timeout: float = 30) -> str:
    return adb("shell", command, timeout=timeout)


def dump_nodes() -> list[dict]:
    # 播放器（视频解码+弹幕）在跑时 uiautomator dump 会显著变慢：留足超时并重试。
    for attempt in range(3):
        try:
            adb("shell", "uiautomator dump /sdcard/window_dump.xml", timeout=60)
            break
        except subprocess.TimeoutExpired:
            if attempt == 2:
                raise
            time.sleep(2)
    xml = shell("cat /sdcard/window_dump.xml", timeout=30)
    nodes = []
    for match in re.finditer(r"<node[^>]*>", xml):
        tag = match.group(0)

        def attr(name: str, tag: str = tag) -> str:
            found = re.search(rf'{name}="([^"]*)"', tag)
            return found.group(1) if found else ""

        nodes.append({
            "text": attr("text"), "desc": attr("content-desc"), "cls": attr("class"),
            "bounds": attr("bounds"), "clickable": attr("clickable") == "true",
        })
    return nodes


def parse_bounds(value: str) -> tuple[int, int, int, int] | None:
    m = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", value or "")
    if not m:
        return None
    x1, y1, x2, y2 = map(int, m.groups())
    return x1, y1, x2, y2


def find_node(predicate, nodes: list[dict] | None = None) -> dict | None:
    for node in nodes if nodes is not None else dump_nodes():
        if predicate(node):
            return node
    return None


def tap_text(text: str, contains: bool = False) -> bool:
    node = find_node(lambda n: (text in (n["text"] + " " + n["desc"])) if contains else (n["text"] == text or n["desc"] == text))
    if not node:
        return False
    bounds = parse_bounds(node["bounds"])
    if not bounds:
        return False
    x1, y1, x2, y2 = bounds
    shell(f"input tap {(x1 + x2) // 2} {(y1 + y2) // 2}")
    return True


def tap_node(node: dict) -> bool:
    bounds = parse_bounds(node.get("bounds") or "")
    if not bounds:
        return False
    x1, y1, x2, y2 = bounds
    shell(f"input tap {(x1 + x2) // 2} {(y1 + y2) // 2}")
    return True


def field_texts() -> list[str]:
    return [n["text"] for n in dump_nodes() if "EditText" in n["cls"]]


def field_by_label(label: str) -> dict | None:
    """按占位标签（服务器地址/用户名/密码）定位输入框。

    Compose 语义树里 EditText 的顺序不稳定（实测换过序），但占位标签的
    bounds 恒在对应输入框内部：取包含标签中心的 EditText。
    """
    nodes = dump_nodes()
    labels = [n for n in nodes if n["text"].strip() == label]
    edits = [n for n in nodes if "EditText" in n["cls"]]
    for lab in labels:
        b = parse_bounds(lab["bounds"])
        if not b:
            continue
        cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
        for edit in edits:
            eb = parse_bounds(edit["bounds"])
            if eb and eb[0] <= cx <= eb[2] and eb[1] <= cy <= eb[3]:
                return edit
    return None


def type_field(label: str, value: str, index: int = 0) -> bool:
    """按标签定位输入框，清空并输入 value。

    清空+输入必须在同一条 adb shell 里完成：分成多次 exec 时，按键到达
    顺序在系统繁忙时不保证（实测出现过末字符被迟到的 DEL 吞掉/文本追加）。
    label 为“服务器地址”/“用户名”/“密码”。
    """
    target = field_by_label(label)
    if target is None:
        return False
    # 软键盘开着时会盖住密码框（tap 落键位上，输入进了仍聚焦的上一框）：
    # 仅在 IME 可见时用 BACK 收起（BACK 在无键盘时会退栈，不能盲发）。
    shown = "mInputShown=true" in shell("dumpsys input_method | grep -m1 mInputShown")
    if shown:
        shell("input keyevent KEYCODE_BACK")
        time.sleep(0.6)
        target = field_by_label(label) or target
    tap_node(target)
    time.sleep(0.8)
    clear_and_type = (
        "input keyevent KEYCODE_MOVE_END; sleep 0.15; "
        "for i in $(seq 1 80); do input keyevent KEYCODE_DEL; done; sleep 0.15; "
        f"input text '{value}'"
    )
    shell(clear_and_type, timeout=90)
    time.sleep(0.4)
    # 密码框回显掩码：只校验非空；其余校验精确值。
    texts = [n["text"] for n in dump_nodes() if "EditText" in n["cls"]]
    if label == "密码":
        return any(t for t in texts)
    return value in texts


def app_alive() -> bool:
    return PACKAGE in shell(f"pidof {PACKAGE}")


def ensure_app() -> None:
    if not app_alive():
        shell(f"am start -n {PACKAGE}/{ACTIVITY}")
        time.sleep(5)


def logged_in() -> bool:
    # 底部导航的“片库”页签才是真正的已登录标志（登录页文案含“继续观看”会误判）。
    return find_node(lambda n: n["text"].strip() == "片库") is not None


def do_login() -> int:
    cred = json.loads(CRED_FILE.read_text())
    port = cred["base"].rsplit(":", 1)[-1].strip("/")
    base = f"http://10.0.2.2:{port}"
    adb("logcat", "-c")
    shell(f"am force-stop {PACKAGE}")
    shell(f"am start -n {PACKAGE}/{ACTIVITY}")
    time.sleep(6)
    if not find_node(lambda n: "服务器地址" in (n["text"] + " " + n["desc"]) or "EditText" in n["cls"]):
        print("no login form; already inside?")
        return 1
    # 三个输入框按标签定位（每步校验结果，失败重试）。
    fields = [("服务器地址", base), ("用户名", cred["username"]), ("密码", cred["password"])]
    for label, value in fields:
        ok = False
        for _ in range(3):
            if type_field(label, value):
                ok = True
                break
            time.sleep(1.0)
        if not ok:
            # 字段校验可能在页面已切换时误判失败：仍尝试提交一次再定论。
            tap_text("登录")
            time.sleep(2)
            if logged_in():
                print("login OK (late verify)")
                return 0
            print(f"field {label} typing failed; texts={[n['text'] for n in dump_nodes() if 'EditText' in n['cls']]}")
            return 1
    if not tap_text("登录"):
        print("login button not found")
        return 1
    for _ in range(20):
        time.sleep(1)
        if logged_in():
            print("login OK")
            return 0
    print("login did not reach library")
    return 1


def open_episode(episode: str) -> int:
    ensure_app()
    # 进详情页：优先“继续观看/卡片”，否则点番剧卡片。
    card = find_node(lambda n: "继续观看" in (n["text"] + " " + n["desc"]) or "Re：从零" in (n["text"] + " " + n["desc"]))
    if card is not None:
        tap_node(card)
        time.sleep(2.5)
    # 详情页滚动找目标集（83/84 在 Bangumi 官方集列表下方）。
    target = f"第 {episode} 集"
    for _ in range(10):
        if tap_text(target, contains=True):
            return 0
        shell("input swipe 540 1800 540 700 300")
        time.sleep(0.8)
    # 兜底：开始播放按钮（落盘最新集）。
    if tap_text("开始播放"):
        return 0
    print("episode node not found")
    return 1


def read_markers(since_ms: int | None = None) -> list[dict]:
    raw = adb("logcat", "-v", "epoch", "-d", "-s", "System.err:I", "System.out:I", timeout=20)
    markers = []
    for line in raw.splitlines():
        if "[Perf]" not in line and "[ANIP]" not in line:
            continue
        ts = None
        ts_match = re.match(r"^\s*([0-9.]{10,15})", line)
        if ts_match:
            ts = int(float(ts_match.group(1)) * 1000)
        if since_ms is not None and ts is not None and ts < since_ms:
            continue
        markers.append({"ts": ts, "raw": line.strip()})
    return markers


def summarize(markers: list[dict]) -> dict:
    events: dict[str, int] = {}
    for marker in markers:
        raw = marker["raw"]
        ts = marker["ts"]
        if ts is None:
            continue
        if "page: PLAYER OPEN" in raw:
            events.setdefault("page_open", ts)
        elif "open: meta done" in raw:
            events.setdefault("meta", ts)
        elif "open: prepare start" in raw:
            events.setdefault("prepare", ts)
            if "prepare2" not in events:
                events["prepare2"] = ts if "prepare" in events and events["prepare"] != ts else events.get("prepare2", ts)
        elif "FIRST FRAME" in raw:
            events.setdefault("first_frame", ts)
        elif "subtitle: FIRST CUES" in raw:
            events.setdefault("subtitle_cues", ts)
        elif "danmaku: READY" in raw:
            events.setdefault("danmaku_ready", ts)
    ordered: dict[str, int] = {}
    for key in ("page_open", "meta", "prepare", "first_frame", "subtitle_cues", "danmaku_ready"):
        if key in events:
            ordered[key] = events[key]
    return ordered


def measure(cycles: int, episode: str) -> int:
    print(f"baseline measure: {cycles} cycles on E{episode}")
    for i in range(cycles):
        adb("logcat", "-c")
        tap_ms = int(time.time() * 1000)
        code = open_episode(episode)
        if code != 0:
            print(f"cycle {i}: navigation failed")
            continue
        deadline = time.time() + 30
        markers: list[dict] = []
        while time.time() < deadline:
            time.sleep(1)
            markers = read_markers(since_ms=tap_ms - 2000)
            joined = " ".join(m["raw"] for m in markers)
            if "FIRST FRAME" in joined and ("danmaku: READY" in joined or time.time() > deadline - 20):
                time.sleep(2)
                markers = read_markers(since_ms=tap_ms - 2000)
                break
        summary = summarize(markers)
        base = summary.get("page_open")
        print(f"cycle {i}: " + json.dumps(
            {k: (v - base if base and v else None) for k, v in summary.items()}, ensure_ascii=False))
        # 退出播放器回详情
        shell("input keyevent KEYCODE_BACK")
        time.sleep(1.5)
        shell("input keyevent KEYCODE_BACK")
        time.sleep(1.5)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["login", "open", "markers", "measure", "back"])
    parser.add_argument("episode", nargs="?", default="84")
    parser.add_argument("--cycles", type=int, default=3)
    args = parser.parse_args()
    if args.action == "login":
        return do_login()
    if args.action == "open":
        return open_episode(args.episode)
    if args.action == "back":
        shell("input keyevent KEYCODE_BACK")
        return 0
    if args.action == "markers":
        since = int(time.time() * 1000) - 120_000
        for marker in read_markers(since_ms=since):
            print(marker["raw"])
        return 0
    if args.action == "measure":
        return measure(args.cycles, args.episode)
    return 1


if __name__ == "__main__":
    sys.exit(main())
