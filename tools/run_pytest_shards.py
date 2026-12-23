"""Run backend pytest modules in isolated, low-output subprocesses.

The Codex desktop terminal has proven unstable when the whole suite is kept in
one long-running pytest process. This runner keeps each module isolated and
writes full output to ignored log files while printing only a compact summary.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / ".codex-test-results"
# A failing run can also have a "passed" count and a [100%] line. The
# terminal report is only one half of the result. A clean exit is required.
REPORT_PATTERN = re.compile(
    r"(?P<counts>\d+ [a-z]+(?:, \d+ [a-z]+)*) in \d+(?:\.\d+)?s(?: \([0-9:]+\))?"
)
OUTCOMES = ("passed", "skipped", "xfailed", "xpassed")
REPORT_FIELDS = frozenset((*OUTCOMES, "deselected", "warning", "warnings"))


def test_modules(pattern: str) -> list[Path]:
    return sorted(path for path in (ROOT / "tests").glob(pattern) if path.is_file())


def _terminal_counts(log_path: Path) -> Counter[str]:
    try:
        with log_path.open("rb") as log:
            offset = max(0, log.seek(0, os.SEEK_END) - 8192)
            log.seek(offset)
            tail = log.read().decode("utf-8", errors="replace").rstrip()
    except OSError:
        return Counter()
    if offset and "\n" not in tail:
        return Counter()  # the only line in the tail may be truncated
    report = REPORT_PATTERN.fullmatch(tail.rpartition("\n")[2].strip())
    counts: Counter[str] = Counter()
    if report:
        for entry in report["counts"].split(", "):
            count, name = entry.split()
            if name not in REPORT_FIELDS or name in counts:
                return Counter()
            try:
                counts[name] = int(count)
            except ValueError:
                return Counter()
    if not any(counts[name] for name in OUTCOMES):
        return Counter()
    return counts


def _log_completed_successfully(log_path: Path) -> bool:
    return bool(_terminal_counts(log_path))


def run_module(
    path: Path,
    timeout: int,
    completion_grace: int,
    *,
    totals: Counter[str] | None = None,
) -> bool:
    RESULTS.mkdir(exist_ok=True)
    log_path = RESULTS / f"{path.stem}.log"
    env = os.environ.copy()
    backend = str(ROOT / "backend")
    env["PYTHONPATH"] = backend + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    command = [
        sys.executable,
        "-m",
        "pytest",
        str(path),
        "-q",
        "--disable-warnings",
        "--color=no",
        "--maxfail=1",
    ]
    started = time.monotonic()
    completion_seen_at: float | None = None
    with log_path.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        status = "FAIL"
        while True:
            returncode = process.poll()
            if returncode is not None:
                counts = _terminal_counts(log_path)
                if returncode:
                    output.write(f"\nPytest exited with status {returncode}.\n")
                elif not counts:
                    output.write("\nPytest exited without a complete, clean report.\n")
                else:
                    if totals is not None:
                        totals.update(counts)
                    status = "PASS" if counts["passed"] else "SKIP"
                    if not counts["passed"] and (counts["xfailed"] or counts["xpassed"]):
                        status = "XPASS" if counts["xpassed"] else "XFAIL"
                break
            elapsed = time.monotonic() - started
            if not _log_completed_successfully(log_path):
                completion_seen_at = None
            elif completion_seen_at is None:
                completion_seen_at = time.monotonic()
            stalled = completion_seen_at is not None and time.monotonic() - completion_seen_at >= completion_grace
            if stalled or elapsed >= timeout:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                if stalled:
                    output.write(f"\nPytest did not exit within {completion_grace}s of its report. Process stopped.\n")
                else:
                    output.write(f"\nTimed out after {timeout} seconds.\n")
                break
            time.sleep(0.25)
    print(f"[{status}] {path.name} ({time.monotonic() - started:.1f}s) -> {log_path}", flush=True)
    return status != "FAIL"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pattern", default="test_*.py")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--completion-grace", type=int, default=5)
    args = parser.parse_args()
    modules = test_modules(args.pattern)
    if not modules:
        print(f"No tests matched {args.pattern!r}.", file=sys.stderr)
        return 2
    totals: Counter[str] = Counter()
    failed = [
        path
        for path in modules
        if not run_module(path, args.timeout, max(1, args.completion_grace), totals=totals)
    ]
    print(f"Completed {len(modules)} module(s); {len(failed)} failed.")
    counts = ", ".join(f"{totals[key]} {key}" for key in OUTCOMES)
    print(f"Verified results from clean exits: {counts}.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
