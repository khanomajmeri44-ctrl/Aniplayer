"""Controlled downloader and real temporary media observations for old finalization."""

from __future__ import annotations

import copy
from collections import Counter
from pathlib import Path

HASH = "a" * 40
OTHER = "b" * 40


class Clock:
    def __init__(self):
        self.value = 0.0
        self.waits = []

    def monotonic(self):
        return self.value

    def wait(self, seconds):
        self.waits.append(seconds)
        self.value += seconds


class Qb:
    def __init__(self, name, trace):
        self.name, self.trace = name, trace
        self.reads = 0

    def torrents(self):
        self.trace.append(["torrents"])
        self.reads += 1
        if self.name in {"pause-missing", "finish-missing", "finalize-missing"}:
            return [None, {"hash": OTHER}]
        if self.name == "pause-timeout":
            return [{"hash": HASH, "state": "downloading", "dlspeed": 1}]
        if self.name == "pause-wait" and self.reads == 1:
            return [{"hash": HASH, "state": "stoppedDL", "dlspeed": 1}]
        if self.name == "pause-empty-state":
            return [{"hash": HASH, "upspeed": 9}]
        if self.name == "finish-timeout" or (self.name == "finish-checking" and self.reads <= 2):
            return [{"hash": HASH, "state": "checkingDL", "progress": 0.5}]
        if self.name == "finish-no-progress":
            return [{"hash": HASH, "state": "stoppedUP"}]
        if self.name == "finish-mismatch":
            return [{"hash": HASH, "state": "stoppedDL", "progress": 0.5}]
        if self.name == "finish-invalid-progress":
            return [{"hash": HASH, "state": "stoppedDL", "progress": "bad"}]
        if self.name == "finalize-delayed" and self.reads <= 2:
            return []
        save_path = "/downloads/Other" if self.name == "finalize-foreign-path" else "/downloads/Show"
        return [{"hash": HASH, "state": "stoppedUP", "progress": 1, "upspeed": 0, "dlspeed": 0,
                 "name": "Show", "added_on": 101, "save_path": save_path, "content_path": save_path + "/01.mkv"}]

    def _change(self, method, *args):
        self.trace.append([method, *args])
        if self.name in {method + "-error", "pause-partial-error" if args[0] == OTHER else ""}:
            raise OSError("controlled " + method + " failure")

    def pause(self, torrent_hash):
        self._change("pause", torrent_hash)

    def resume(self, torrent_hash):
        self._change("resume", torrent_hash)

    def force_start(self, torrent_hash, enabled=True):
        self._change("force_start", torrent_hash, enabled)

    def recheck(self, torrent_hash):
        self._change("recheck", torrent_hash)

    def set_location(self, torrent_hash, save_path):
        self._change("set_location", torrent_hash, save_path)

    def reannounce(self, torrent_hash):
        self._change("reannounce", torrent_hash)


def compressed(trace):
    result = []
    for event in trace:
        if result and result[-1]["event"] == event:
            result[-1]["count"] += 1
        else:
            result.append({"event": event, "count": 1})
    return result


def observations(factory, root: Path):
    cases = [
        "pause-empty",
        "pause-ready",
        "pause-wait",
        "pause-empty-state",
        "pause-missing",
        "pause-timeout",
        "pause-error",
        "pause-partial-error",
        "finish-empty",
        "finish-ready",
        "finish-checking",
        "finish-no-progress",
        "finish-mismatch",
        "finish-missing",
        "finish-timeout",
        "finish-invalid-progress",
        "recheck-error",
        "resume-error",
        "force_start-error",
        "finalize-empty",
        "finalize-ready",
        "finalize-delayed",
        "finalize-missing",
        "finalize-foreign-path",
        "reannounce-error",
        "unchanged-original",
        "unchanged-absent",
        "changed-media",
        "changed-absent",
        "unchanged-resume-error",
    ]
    result = {}
    for name in cases:
        trace = []
        clock = Clock()
        qb = Qb("resume-error" if name == "unchanged-resume-error" else name, trace)
        owner = factory(qb, clock)
        target = root / (name + ".mkv")
        try:
            if name.startswith("pause"):
                values = (
                    []
                    if name == "pause-empty"
                    else [" invalid ", HASH.upper(), " " + HASH + " ", OTHER]
                    if name == "pause-partial-error"
                    else [" invalid ", HASH.upper(), " " + HASH + " "]
                )
                value = owner.pause_qb_tasks_for_media_replace(values)
            elif name.startswith("finish") or name in {"recheck-error", "resume-error", "force_start-error"}:
                value = owner.finish_qb_media_replace([] if name == "finish-empty" else [HASH, HASH])
            elif name.startswith("finalize") or name in {"reannounce-error"}:
                value = owner.finalize_uploaded_qb_media(
                    [] if name == "finalize-empty" else [HASH.upper(), HASH, "bad"],
                    save_path="/downloads/Show",
                    reannounce=True,
                )
            else:
                existed = name not in {"unchanged-absent", "changed-absent"}
                if existed:
                    target.write_bytes(b"original")
                identity = owner.media_file_identity(target) if existed else None
                if name in {"changed-media", "changed-absent"}:
                    target.write_bytes(b"changed")
                value = owner.resume_qb_if_media_unchanged([HASH], target, existed, identity)
            error = None
        except Exception as exc:
            value = None
            error = type(exc).__name__ + ": " + str(exc)
        result[name] = {
            "result": copy.deepcopy(value),
            "error": error,
            "trace": compressed(trace),
            "waits": {str(k): v for k, v in sorted(Counter(clock.waits).items())},
            "elapsed": clock.value,
            "file": target.read_bytes().hex() if target.exists() else None,
        }
    return result
