"""Original queue results, submission calls and writes; internal lock reads excluded."""

from __future__ import annotations

import copy
from typing import Any


class QueueCache:
    def __init__(self, value: Any, trace: list[Any]):
        self.rows = {("smart_follow", "queue"): copy.deepcopy(value), ("unrelated", "queue"): {"keep": True}}
        self.trace = trace

    def get_any(self, namespace, key):
        return copy.deepcopy(self.rows.get((namespace, key)))

    def set(self, namespace, key, value):
        self.trace.append(["write", namespace, key, copy.deepcopy(value)])
        self.rows[(namespace, key)] = copy.deepcopy(value)

    def update(self, namespace, key, mutate):
        value = mutate(self.get_any(namespace, key))
        self.set(namespace, key, value)
        return copy.deepcopy(value)


class QueueClock:
    def __init__(self):
        self.index = 0

    def iso(self):
        self.index += 1
        return f"2026-10-06T00:00:{self.index:02d}+00:00"

    def epoch(self):
        return 1000000.0


def cases():
    entry = {
        "mikan_bangumi_id": 7,
        "title": "番剧",
        "created_at": "old",
        "requirements": "1080p",
        "filters": ["720"],
        "last_checked_at": "yesterday",
        "last_message": "等待",
        "attempts": 2,
        "extension": {"keep": True},
    }
    queues = {
        "empty": None,
        "list": [],
        "scalar": "invalid",
        "existing": {"7": entry},
        "mixed": {"7": entry, "8": {**entry, "mikan_bangumi_id": 8, "created_at": "new"}, "bad": None},
        "partial": {"7": {"title": "partial"}, "8": {"created_at": "", "requirements": None}},
        "future": {"7": {**entry, "next_check_ts": 1000001}},
    }
    rows = [
        {"name": f"{op}-{name}", "operation": op, "queue": value}
        for op in ["read", "public"]
        for name, value in queues.items()
    ]
    rows += [
        {
            "name": "save-explicit-replacement",
            "operation": "save",
            "queue": queues["existing"],
            "new": {"9": {"title": "replacement"}},
        },
        {"name": "add-new", "operation": "add"},
        {"name": "add-preserves-creation-not-old-extension", "operation": "add", "queue": queues["existing"]},
        {"name": "add-repairs-malformed", "operation": "add", "queue": {"7": None, "8": entry}},
        {"name": "add-missing-id-zero", "operation": "add", "detail": {"title": "no id"}},
        {"name": "add-invalid-id", "operation": "add", "detail": {"id": "bad"}},
        {"name": "add-invalid-attempts", "operation": "add", "queue": {"7": {**entry, "attempts": "bad"}}},
        {"name": "add-filters-retained", "operation": "add", "filters": ["720", "RAW"]},
    ]
    rows += [
        {"name": "process-empty", "operation": "process"},
        {"name": "process-submit", "operation": "process", "queue": queues["existing"]},
        {
            "name": "process-waiting",
            "operation": "process",
            "queue": queues["existing"],
            "responses": {"7": {"waiting": True, "message": "仍在等待"}},
        },
        {
            "name": "process-default-requirements-filters",
            "operation": "process",
            "queue": {"7": {"mikan_bangumi_id": 7}},
        },
        {"name": "process-future-skip", "operation": "process", "queue": queues["future"]},
        {"name": "process-invalid-entry-cleanup", "operation": "process", "queue": {"bad": None, "7": entry}},
        {
            "name": "process-zero-limit-no-cleanup",
            "operation": "process",
            "queue": {"bad": None, "7": entry},
            "limit": 0,
        },
        {"name": "process-one-limit", "operation": "process", "queue": queues["mixed"], "limit": 1},
        {
            "name": "process-bad-next-check-aborts",
            "operation": "process",
            "queue": {"7": {**entry, "next_check_ts": "bad"}},
        },
        {"name": "process-bad-attempts-aborts", "operation": "process", "queue": {"7": {**entry, "attempts": "bad"}}},
        {
            "name": "process-failure-retry",
            "operation": "process",
            "queue": queues["existing"],
            "errors": {"7": "failure"},
        },
        {
            "name": "process-retry-cap",
            "operation": "process",
            "queue": {"7": {**entry, "attempts": 30}},
            "errors": {"7": "failure"},
        },
        {
            "name": "process-errors-first-five",
            "operation": "process",
            "queue": {str(n): {**entry, "mikan_bangumi_id": n} for n in range(1, 8)},
            "limit": 9,
            "errors": {str(n): f"fail-{n}" for n in range(1, 8)},
        },
    ]
    rows += [
        {
            "name": f"process-duplicate-{n}",
            "operation": "process",
            "queue": queues["existing"],
            "errors": {"7": message},
        }
        for n, message in enumerate(["已经全部订阅", "已阻止重复添加", "已经存在订阅"])
    ]
    rows += [
        {"name": "waiting-queue", "operation": "waiting"},
        {"name": "waiting-dry-run", "operation": "waiting", "dry_run": True},
        {"name": "waiting-no-queue", "operation": "waiting", "queue_if_waiting": False},
        {
            "name": "waiting-candidates-limit-eight",
            "operation": "waiting",
            "candidates": [
                {"group_id": n, "group_name": str(n), "score": n, "private": "not public"} for n in range(10)
            ],
        },
        {"name": "waiting-parse-errors", "operation": "waiting", "parse_errors": ["parser failure"]},
        {"name": "waiting-preserves-entry-creation", "operation": "waiting", "queue": queues["existing"]},
    ]
    return rows


def observations(factory):
    result = {}
    for case in cases():
        trace = []
        cache = QueueCache(case.get("queue"), trace)
        clock = QueueClock()

        def subscribe(payload, case=case, trace=trace):
            trace.append(["subscribe", copy.deepcopy(payload)])
            key = str(payload.get("mikan_bangumi_id"))
            if key in case.get("errors", {}):
                raise RuntimeError(case["errors"][key])
            return copy.deepcopy(case.get("responses", {}).get(key, {"waiting": False, "ok": True}))

        def requirements(trace=trace):
            trace.append(["default-requirements"])
            return "1080p 中文"

        def filters(trace=trace):
            trace.append(["default-filters"])
            return ["720", "RAW"]

        def begin(trace=trace):
            trace.append(["begin-commit"])

        owner = factory(cache, clock, subscribe, requirements, filters, begin)
        detail = copy.deepcopy(case.get("detail", {"id": 7, "title": "番剧", "bangumi": {"id": 101}}))
        filter_values = copy.deepcopy(case.get("filters", ["720"]))
        candidates = copy.deepcopy(case.get("candidates", []))
        before = copy.deepcopy([detail, filter_values, candidates])
        op = case["operation"]
        error = None
        try:
            if op == "read":
                value = owner.smart_follow_queue()
            elif op == "public":
                value = owner.public_smart_follow_queue()
            elif op == "save":
                value = owner.save_smart_follow_queue(copy.deepcopy(case["new"]))
            elif op == "add":
                value = owner.add_smart_follow_wait(detail, "1080p 中文", filter_values, "等待资源")
            elif op == "process":
                value = owner.process_smart_follow_queue(case.get("limit", 2))
            else:
                value = owner.waiting_follow_response(
                    detail,
                    "1080p 中文",
                    filter_values,
                    candidates,
                    case.get("dry_run", False),
                    "原因",
                    case.get("parse_errors"),
                    case.get("queue_if_waiting", True),
                )
        except Exception as exc:
            value, error = None, f"{type(exc).__name__}: {exc}"
        assert [detail, filter_values, candidates] == before
        assert cache.rows[("unrelated", "queue")] == {"keep": True}
        result[case["name"]] = {
            "result": copy.deepcopy(value),
            "error": error,
            "effects": trace,
            "stored": cache.rows[("smart_follow", "queue")],
            "clock_calls": clock.index,
        }
    return result
