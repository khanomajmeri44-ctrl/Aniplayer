"""Logical storage and result observations for the original history rules."""

from __future__ import annotations

import copy
from typing import Any


class HistoryCache:
    def __init__(self, value: Any, trace: list[Any]) -> None:
        self.rows = {("replacement_history", "7"): copy.deepcopy(value), ("unrelated", "7"): {"keep": True}}
        self.trace = trace

    def get_any(self, namespace: str, key: str) -> Any:
        self.trace.append(["read", namespace, key])
        return copy.deepcopy(self.rows.get((namespace, key)))

    def set(self, namespace: str, key: str, value: Any) -> None:
        self.trace.append(["write", namespace, key, copy.deepcopy(value)])
        self.rows[(namespace, key)] = copy.deepcopy(value)

    def update(self, namespace: str, key: str, mutation: Any) -> Any:
        # Observe logical read/write effects; operation is atomic in actual stores.
        value = mutation(self.get_any(namespace, key))
        self.set(namespace, key, value)
        return copy.deepcopy(value)


class HistoryClock:
    def __init__(self) -> None:
        self.index = 0

    def iso(self) -> str:
        self.index += 1
        return f"2026-10-06T00:00:{self.index:02d}+00:00"


def cases() -> list[dict[str, Any]]:
    row = {
        "episode": 2,
        "group_id": 3,
        "group_name": "替换组",
        "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=77&subgroupid=3",
        "hash": "A" * 40,
        "title": "[替换组] 动画 E02",
        "submitted_at": "2026-01-01",
    }
    values = {
        "empty": None,
        "list": [],
        "scalar": "invalid",
        "missing-episodes": {"extension": {"keep": True}},
        "bad-episodes": {"episodes": ["invalid"], "extension": 42},
        "complete-history": {"episodes": {"2": row}, "updated_at": "yesterday", "extension": 42},
        "mixed-entries": {
            "episodes": {
                "10": {**row, "episode": 10},
                "3": {**row, "episode": None},
                "x": {**row, "episode": "bad"},
                "2": None,
                "4": {**row, "episode": "4.5"},
            },
            "updated_at": "old",
        },
    }
    result = [
        {"name": f"{op}-{name}", "operation": op, "history": value}
        for op in ["read", "labels", "sources"]
        for name, value in values.items()
    ]
    result += [
        {
            "name": "no-rss-labels",
            "operation": "labels",
            "ab": {"id": 7, "group_name": "当前组", "rss_link": "https://other.example/feed"},
            "history": values["complete-history"],
        },
        {
            "name": "fallback-key-zero-episode",
            "operation": "sources",
            "history": {"episodes": {"5": {**row, "episode": 0}}},
        },
        {
            "name": "explicit-magnet",
            "operation": "sources",
            "history": {"episodes": {"2": {**row, "hash": "", "url": "", "magnet": "magnet:?xt=urn:btih:custom"}}},
        },
        {
            "name": "url-only-source",
            "operation": "sources",
            "history": {"episodes": {"2": {**row, "hash": "", "url": "https://example/torrent"}}},
        },
        {
            "name": "no-usable-source",
            "operation": "sources",
            "history": {"episodes": {"2": {**row, "hash": "", "title": "", "url": ""}}},
        },
        {"name": "malformed-hash-error", "operation": "sources", "history": {"episodes": {"2": {**row, "hash": 3}}}},
        {"name": "invalid-ab-id", "operation": "read", "ab": {"id": "bad"}},
        {"name": "new-record", "operation": "record", "submitted": [{"episode": 1, "hash": "a" * 40, "title": "E01"}]},
        {
            "name": "preserve-history-extension",
            "operation": "record",
            "history": values["complete-history"],
            "submitted": [{"episode": 1, "hash": "b" * 40, "title": "E01"}],
        },
        {
            "name": "overwrite-same-episode",
            "operation": "record",
            "history": values["complete-history"],
            "submitted": [{"episode": 2, "hash": "b" * 40, "title": "new"}],
        },
        {
            "name": "duplicate-last-wins",
            "operation": "record",
            "submitted": [{"episode": 2, "title": "first"}, {"episode": 2, "title": "last"}],
        },
        {
            "name": "fractional-legacy-truncation",
            "operation": "record",
            "submitted": [{"episode": 2.5, "title": "decimal"}, {"episode": "3.9", "title": "string"}],
        },
        {
            "name": "invalid-episode-skipped",
            "operation": "record",
            "submitted": [{"episode": None}, {"episode": "bad"}, {"episode": ""}],
        },
        {"name": "zero-and-negative-retained", "operation": "record", "submitted": [{"episode": 0}, {"episode": -1}]},
        {"name": "empty-submit-still-timestamps", "operation": "record", "submitted": []},
        {
            "name": "malformed-history-replaced",
            "operation": "record",
            "history": values["bad-episodes"],
            "submitted": [{"episode": 1}],
        },
        {
            "name": "invalid-group-refuses-write",
            "operation": "record",
            "group": {"id": "bad"},
            "submitted": [{"episode": 1}],
        },
        {"name": "invalid-group-empty-submit", "operation": "record", "group": {"id": "bad"}, "submitted": []},
        {"name": "invalid-ab-refuses-write", "operation": "record", "ab": {"id": "bad"}, "submitted": [{"episode": 1}]},
    ]
    return result


def observations(make: Any) -> dict[str, Any]:
    results = {}
    for case in cases():
        trace: list[Any] = []
        cache, clock = HistoryCache(case.get("history"), trace), HistoryClock()
        owner = make(cache, clock)
        ab = copy.deepcopy(
            case.get(
                "ab",
                {
                    "id": 7,
                    "group_name": "当前组",
                    "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=77&subgroupid=2",
                },
            )
        )
        group = copy.deepcopy(case.get("group", {"id": 3, "name": "替换组", "rss_url": "https://feeds.example/group"}))
        submitted = copy.deepcopy(case.get("submitted", []))
        before = copy.deepcopy([ab, group, submitted])
        try:
            op = case["operation"]
            if op == "read":
                value = owner.replacement_history(ab["id"])
            elif op == "record":
                value = owner.record_replacement_history(ab, group, submitted)
            elif op == "labels":
                value = owner.subtitle_info_for(ab)
            else:
                value = owner.replacement_history_sources(ab)
        except Exception as exc:
            value, error = None, f"{type(exc).__name__}: {exc}"
        else:
            error = None
        assert before == [ab, group, submitted]
        assert cache.rows[("unrelated", "7")] == {"keep": True}
        results[case["name"]] = {
            "result": value,
            "error": error,
            "trace": trace,
            "stored": cache.rows.get(("replacement_history", "7")),
            "input_unchanged": True,
            "other_namespace_unchanged": True,
        }
    return results
