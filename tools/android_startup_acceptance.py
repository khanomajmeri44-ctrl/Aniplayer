#!/usr/bin/env python3
"""Collect real ADB markers, then reject incomplete cold-start evidence.

This gate never declares production acceptance. A cold manifest must be backed
by read-only server evidence reviewed by the operator. Synthetic test fixtures
only test this evaluator; they are not latency or production measurements.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

# Raw FFprobe handoff is process-local; SQLite misses alone cannot prove cold.
# Record its pre-click state from independent process/log evidence as well.
CACHE_KINDS = ("metadata", "playback_inspection", "subtitle_catalog", "subtitle_vtt", "danmaku_match", "danmaku_comments", "transcode")


def evaluate(events: list[dict], cold: dict, expected_resume: float, touch_delay_ms: float = 0) -> dict:
    failures: list[str] = []
    result = {"metrics_passed": False, "acceptance": "requires_production_evidence_review", "failures": failures}
    if not events or not isinstance(cold, dict) or not math.isfinite(expected_resume):
        failures.append("missing or malformed evidence")
        return result
    if not math.isfinite(touch_delay_ms) or touch_delay_ms < 0:
        failures.append("invalid real touch delay")
        return result
    clicks = [e for e in events if e.get("stage") == "click"]
    if len(clicks) != 1:
        failures.append("exactly one real click marker required")
        return result
    click = clicks[0]
    if type(click.get("session")) is not int or click["session"] <= 0:
        failures.append("missing or invalid session ID")
    if not isinstance(cold.get("derived_caches"), dict):
        failures.append("missing cache observations")
        return result
    identity = ("bangumi_id", "episode", "file")
    for key in identity:
        if key not in click or cold.get(key) != click[key]:
            failures.append(f"cold snapshot identity mismatch: {key}")
    for kind in CACHE_KINDS:
        state = cold.get("derived_caches", {}).get(kind)
        if state != "cold" and not (kind == "transcode" and state == "not_applicable"):
            failures.append(f"cache {kind} is {state!r}; all applicable derived caches must be cold")
    if any(e.get("session") != click.get("session") or any(e.get(k) != click.get(k) for k in identity) for e in events):
        failures.append("mixed session or episode markers")
    if any(
        not isinstance(e.get("elapsed_ms"), (int, float)) or not math.isfinite(e["elapsed_ms"]) or e["elapsed_ms"] < 0
        for e in events
    ):
        failures.append("invalid monotonic timestamps")
        return result
    if click["elapsed_ms"] != 0:
        failures.append("timer does not start at actual click")
    prepares = [e for e in events if e.get("stage") == "prepare"]
    if len(prepares) != 1:
        failures.append("missing source or a reprepare during observation")
        return result
    prepare = prepares[0]
    if type(prepare.get("prepare_id")) is not int or prepare["prepare_id"] <= 0:
        failures.append("missing or invalid source ID")
    if type(prepare.get("hls")) is not bool:
        failures.append("missing source mode")
    if any(e["elapsed_ms"] < prepare["elapsed_ms"] for e in events if e.get("stage") != "click"):
        failures.append("source event precedes preparation")
    if any(e.get("prepare_id") != prepare.get("prepare_id") for e in events if e.get("stage") != "click"):
        failures.append("stale source markers")
    origin = urlparse(str(prepare.get("origin", "")))
    if (
        origin.scheme not in ("http", "https")
        or not origin.hostname
        or origin.hostname in ("localhost", "127.0.0.1", "10.0.2.2")
        or prepare.get("origin") != cold.get("origin")
    ):
        failures.append("runtime source does not match production origin")
    if prepare.get("hls") and cold.get("derived_caches", {}).get("transcode") != "cold":
        failures.append("HLS output was not verified cold")
    if not prepare.get("subtitle_expected"):
        failures.append("no loaded soft subtitle source; burned subtitles require a separate verified burn probe")
    try:
        if not math.isfinite(float(prepare["resume_seconds"])) or float(prepare["resume_seconds"]) < 0:
            failures.append("invalid requested resume")
        if abs(float(prepare["resume_seconds"]) - expected_resume) > 0.5:
            failures.append("wrong requested resume/head")
        start = float(prepare["source_start"])
        if not math.isfinite(start) or start < 0:
            failures.append("invalid source start")
    except (KeyError, ValueError, TypeError):
        failures.append("missing resume/source coordinates")
        return result
    stages = {}
    required_stages = ("first_frame", "subtitle_loaded", "subtitle_cues", "danmaku_draw_ready", "danmaku_text_draw")
    for stage in required_stages:
        matches = [e for e in events if e.get("stage") == stage]
        if len(matches) != 1:
            failures.append(f"missing or duplicate {stage}")
        else:
            stages[stage] = matches[0]
            if matches[0]["elapsed_ms"] + touch_delay_ms > 3500:
                failures.append(f"{stage} exceeded 3500 ms")
    if len(stages) != len(required_stages):
        return result
    if stages["first_frame"]["elapsed_ms"] < prepare["elapsed_ms"]:
        failures.append("first frame precedes source preparation")
    if stages["danmaku_draw_ready"].get("comment_count", 0) <= 0:
        failures.append("no real danmaku data")
    positions = sorted(
        (e for e in events if e.get("stage") == "position" and e["elapsed_ms"] >= stages["first_frame"]["elapsed_ms"]),
        key=lambda e: e["elapsed_ms"],
    )
    try:
        for position in positions:
            if type(position.get("playing")) is not bool or type(position.get("buffering")) is not bool:
                failures.append("invalid playing/buffering flags")
                return result
            for field in ("local_seconds", "rate", "rendered_frames", "rendered_audio_buffers", "dropped_frames"):
                if not math.isfinite(float(position[field])) or float(position[field]) < 0:
                    failures.append(f"invalid playback sample: {field}")
                    return result
            if position["rate"] <= 0:
                failures.append("invalid playback rate")
                return result
        first = next((p for p in positions if p["playing"] and not p["buffering"]
                      and p["rendered_frames"] > 0 and p["rendered_audio_buffers"] > 0), None)
        if first is None or first["elapsed_ms"] + touch_delay_ms > 3500:
            failures.append("actual audio/video playback did not start within 3500 ms")
            return result
        complete_at = max(first["elapsed_ms"], *(e["elapsed_ms"] for e in stages.values()))
        result["complete_start_ms"] = complete_at + touch_delay_ms
        if abs(start + float(first["local_seconds"]) - expected_resume) > 1.0:
            failures.append("actual playback position does not match saved resume/head")
        positions = [p for p in positions if p["elapsed_ms"] >= complete_at]
        if (len(positions) < 2 or positions[0]["elapsed_ms"] - complete_at > 750
                or positions[-1]["elapsed_ms"] - positions[0]["elapsed_ms"] < 30000):
            failures.append("less than 30 seconds of continuous playback after complete readiness")
            return result
        for index, right in enumerate(positions[1:]):
            left = positions[index]
            ms = right["elapsed_ms"] - left["elapsed_ms"]
            if ms <= 0 or ms > 750:
                failures.append("missing playback samples")
                break
            if not right["playing"] or right["buffering"] or not left["playing"] or left["buffering"]:
                failures.append("playback stopped or buffered")
                break
            expected = ms / 1000 * float(left["rate"])
            advanced = float(right["local_seconds"]) - float(left["local_seconds"])
            if advanced < expected * 0.5 or abs(advanced - expected) > 0.5:
                failures.append("time did not advance smoothly")
                break
            if (
                right["rendered_frames"] <= left["rendered_frames"]
                or right["rendered_audio_buffers"] <= left["rendered_audio_buffers"]
            ):
                failures.append("video or audio rendering stopped")
                break
            if right["dropped_frames"] - left["dropped_frames"] > 2:
                failures.append("video dropped more than two frames in one sample")
                break
        expected_total = sum((right["elapsed_ms"] - positions[index]["elapsed_ms"]) / 1000
                             * float(positions[index]["rate"])
                             for index, right in enumerate(positions[1:]))
        if abs(positions[-1]["local_seconds"] - positions[0]["local_seconds"] - expected_total) > 1.0:
            failures.append("media clock diverged from actual observation time")
        if positions[-1]["dropped_frames"] - positions[0]["dropped_frames"] > 5:
            failures.append("excessive dropped frames during observation")
    except (KeyError, TypeError, ValueError):
        failures.append("missing real position, frame or audio counters")
    result["metrics_passed"] = not failures
    return result


def parse_markers(raw: str) -> list[dict]:
    events = []
    for line in raw.splitlines():
        try:
            event = json.loads(line[line.index("{") :])
        except (ValueError, json.JSONDecodeError):
            continue
        if "session" in event and "stage" in event:
            events.append(event)
    return events


def collect(args: argparse.Namespace) -> int:
    # No login/password automation and no cache deletion. Operator prepares the UI
    # and a fresh, independently verified cache snapshot for this exact episode.
    cold_bytes = args.cold.read_bytes()
    cold = json.loads(cold_bytes)
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    adb = [args.adb] + (["-s", args.serial] if args.serial else [])

    def command(*parts, timeout=10):
        return subprocess.run(adb + list(parts), check=True, capture_output=True, timeout=timeout)

    (out / "cold-before.json").write_bytes(cold_bytes)
    device = command("shell", "getprop", "ro.product.model").stdout.decode().strip()
    log = (out / "markers.log").open("wb")
    reader = subprocess.Popen(
        [*adb, "logcat", "-T", "1", "-v", "raw", "AniStartup:I", "*:S"], stdout=log, stderr=subprocess.STDOUT
    )
    capture = None
    try:
        # Screenshot confirms which real episode/target the operator is about to tap.
        (out / "before.png").write_bytes(command("exec-out", "screencap", "-p").stdout)
        tap_at = time.time()
        remote_video = f"/sdcard/aniplayer-startup-{int(tap_at)}.mp4"
        capture = subprocess.Popen(
            [*adb, "shell", "screenrecord", "--time-limit", "40", remote_video],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        touch_before = float(command("shell", "cat", "/proc/uptime").stdout.split()[0]) * 1000
        command("shell", "input", "tap", str(args.x), str(args.y))
        touch_after = float(command("shell", "cat", "/proc/uptime").stdout.split()[0]) * 1000
        started = time.monotonic()
        for checkpoint in (4, 10, 41):
            time.sleep(max(0, checkpoint - (time.monotonic() - started)))
            (out / f"at-{checkpoint}s.png").write_bytes(command("exec-out", "screencap", "-p").stdout)
        capture.wait(timeout=5)
        command("pull", remote_video, str(out / "playback.mp4"), timeout=20)
    finally:
        reader.terminate()
        reader.wait(timeout=5)
        log.close()
        if capture is not None and capture.poll() is None:
            capture.terminate()
    events = parse_markers((out / "markers.log").read_text(errors="replace"))
    (out / "events.json").write_text(json.dumps(events, indent=2))
    clicks = [e for e in events if e.get("stage") == "click"]
    anchor = clicks[0].get("click_at_ms") if len(clicks) == 1 else None
    bound = (isinstance(anchor, (int, float)) and math.isfinite(anchor)
             and touch_before <= anchor <= touch_after + 250)
    result = evaluate(events, cold, args.expected_resume, anchor - touch_before if bound else 0)
    if not bound:
        result["failures"].append("click marker does not match actual device touch interval")
    # The metrics evaluator cannot authenticate server/cache observations itself.
    # Collect additionally demands evidence paths and freshness; no auto acceptance.
    evidence = cold.get("server_evidence")
    if not isinstance(evidence, str) or not Path(evidence).is_file():
        result["failures"].append("missing raw read-only production cache evidence")
    if tap_at - args.cold.stat().st_mtime > 60 or args.cold.stat().st_mtime > tap_at:
        result["failures"].append("cold snapshot was not captured immediately before tap")
    result["metrics_passed"] = not result["failures"]
    result.update(
        device=device,
        cold_sha256=hashlib.sha256(cold_bytes).hexdigest(),
        capture_overhead="ADB screenrecord active during measurement",
        os_page_cache="unverified",
        touch_before_ms=touch_before,
        touch_after_ms=touch_after,
        click_at_ms=anchor,
    )
    (out / "result.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["metrics_passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("evaluate")
    check.add_argument("events", type=Path)
    check.add_argument("cold", type=Path)
    check.add_argument("--expected-resume", type=float, required=True)
    capture = commands.add_parser("collect")
    capture.add_argument("--adb", default="adb")
    capture.add_argument("--serial")
    capture.add_argument("--cold", type=Path, required=True)
    capture.add_argument("--output", type=Path, required=True)
    capture.add_argument("--expected-resume", type=float, required=True)
    capture.add_argument("--x", type=int, required=True)
    capture.add_argument("--y", type=int, required=True)
    args = parser.parse_args()
    if args.command == "collect":
        return collect(args)
    result = evaluate(json.loads(args.events.read_text()), json.loads(args.cold.read_text()), args.expected_resume)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["metrics_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
