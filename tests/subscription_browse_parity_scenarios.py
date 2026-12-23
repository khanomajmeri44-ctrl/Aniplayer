"""Observe the unchanged browse owner with controlled boundary I/O."""

from __future__ import annotations

import copy
from types import SimpleNamespace


class Inputs:
    def __init__(self, case=None):
        self.case = case or {}
        self.trace = []
        self.rows = copy.deepcopy(self.case.get("cache", {}))
        self.callbacks = []
        self.selection = SimpleNamespace(
            default_rss_filters=lambda: ["RAW"],
            follow_requirements_default=lambda: "1080p 简体",
            existing_rss_by_url=lambda: copy.deepcopy(self.case.get("existing", {})),
            existing_mikan_subscriptions=lambda value: copy.deepcopy(self.case.get("subscriptions", [])),
        )

    def call(self, method, *args, **kwargs):
        self.trace.append([method, copy.deepcopy(args), copy.deepcopy(kwargs)])
        if self.case.get("fail") == method:
            raise OSError("controlled failure")
        if method == "detail":
            return copy.deepcopy(
                self.case.get(
                    "detail",
                    {
                        "id": args[0],
                        "cover_remote": "https://example.test/a.png",
                        "groups": [{"id": 2, "rss_url": "url"}],
                        "bangumi": {"id": 9},
                    },
                )
            )
        if method in {"calendar", "search"}:
            return copy.deepcopy(
                self.case.get(
                    "payload", {"items": [{"id": 7, "title": "Show"}], "generated_at": "stamp", "counts": {"all": 1}}
                )
            )
        if method == "hydrate_detail_bangumi_from_cache":
            return copy.deepcopy(self.case.get("hydrated", args[0]))
        if method == "feed_items":
            return [{"episode": i} for i in range(15)]
        return None

    def get_any(self, namespace, key):
        self.trace.append(["get", namespace, key])
        return copy.deepcopy(self.rows.get(namespace + "/" + key))

    def set(self, namespace, key, value):
        self.trace.append(["set", namespace, key, copy.deepcopy(value)])
        self.rows[namespace + "/" + key] = copy.deepcopy(value)

    def start(self, callback):
        self.trace.append(["thread", "daemon"])
        self.callbacks.append(callback)


def observations(make):
    result = {}

    def observe(name, case, method, *args, **kwargs):
        inputs = Inputs(case)
        owner = make(inputs)
        args = copy.deepcopy(args)
        try:
            value = getattr(owner, method)(*args, **kwargs)
            outcome = {"return": value}
        except Exception as exc:
            outcome = {"error": f"{type(exc).__name__}: {exc}"}
        outcome["keys_before_workers"] = sorted(owner.prefetching_keys)
        for callback in inputs.callbacks:
            try:
                callback()
            except Exception as exc:
                outcome["worker_error"] = f"{type(exc).__name__}: {exc}"
        outcome.update(
            trace=inputs.trace, cache=inputs.rows, args=args, keys_after_workers=sorted(owner.prefetching_keys)
        )
        result[name] = outcome

    observe("calendar-all", {}, "mikan_calendar_payload")
    observe("calendar-day", {}, "mikan_calendar_payload", day="mon")
    observe("calendar-forced", {}, "mikan_calendar_payload", day="fri", force_refresh=True)
    observe("calendar-failed", {"fail": "calendar"}, "mikan_calendar_payload")
    observe("search", {}, "mikan_search_payload", "Show", force_refresh=True)
    observe("search-empty", {"payload": {"items": []}}, "mikan_search_payload", "none")
    observe("search-failed", {"fail": "search"}, "mikan_search_payload", "Show")
    observe("detail", {}, "mikan_detail_payload", 7)
    observe("detail-group", {}, "mikan_detail_payload", 7, 2, True)
    observe("detail-rss-failed", {"fail": "feed_items"}, "mikan_detail_payload", 7, 2)
    observe("detail-failed", {"fail": "detail"}, "mikan_detail_payload", 7)
    observe("detail-invalid-group", {}, "mikan_detail_payload", 7, "bad")
    observe("detail-group-zero", {}, "mikan_detail_payload", 7, 0)
    observe("detail-group-large", {}, "mikan_detail_payload", 7, 1000000)
    observe("detail-missing-group", {}, "mikan_detail_payload", 7, 3)
    observe("detail-url-existing", {"existing": {"url": {"id": 81}}}, "mikan_detail_payload", 7)
    observe(
        "detail-subgroup-existing", {"subscriptions": [{"subgroup_id": 2, "rss_id": 82}]}, "mikan_detail_payload", 7
    )
    observe(
        "detail-url-wins",
        {"existing": {"url": {"id": 81}}, "subscriptions": [{"subgroup_id": 2, "rss_id": 82}]},
        "mikan_detail_payload",
        7,
    )
    observe("refresh", {}, "refresh_mikan_payload")
    observe("prefetch-convenience", {}, "start_mikan_prefetch")
    observe("prefetch-day-limit", {}, "start_mikan_asset_prefetch", "mon", False, 3)
    observe("prefetch-zero-limit", {}, "start_mikan_asset_prefetch", None, True, 0)
    observe("prefetch-empty", {}, "start_mikan_items_prefetch", [])
    observe("prefetch-no-ids", {}, "start_mikan_items_prefetch", [{"title": "x"}])
    observe(
        "prefetch-copy-limit",
        {},
        "start_mikan_items_prefetch",
        [{"id": i, "title": str(i)} for i in range(1, 43)],
        False,
    )
    observe("prefetch-failed", {"fail": "prefetch_cards"}, "start_mikan_items_prefetch", [{"id": 7}])
    cards = [{"id": 7}, {"id": 8}]
    observe("enrich-cold", {}, "enrich_mikan_cards", cards, network=False)
    observe("enrich-network-limit", {}, "enrich_mikan_cards", cards, limit=1)
    observe("enrich-network-error", {"fail": "detail"}, "enrich_mikan_cards", cards)
    observe("enrich-bad-id", {}, "enrich_mikan_cards", [{"id": "bad"}], network=False)
    for label, detail, extra in [
        ("ready", {"bangumi": {"id": 9, "rating_score": 8}, "groups": [{}, {}]}, {}),
        ("no-subject", {"bangumi": {}}, {}),
        ("pending", {"bangumi": {"id": 9}}, {}),
        ("subject-empty", {"bangumi": {"id": 9}}, {"subjects/9": {}}),
        ("bad-bangumi", {"bangumi": "bad"}, {}),
    ]:
        observe(
            "enrich-" + label,
            {"cache": {"mikan_detail/7": detail, **extra}},
            "enrich_mikan_cards",
            [{"id": 7}],
            network=False,
        )
    observe(
        "enrich-hydrates",
        {"cache": {"mikan_detail/7": {"bangumi": {"id": 9}}}, "hydrated": {"bangumi": {"id": 9, "rating_score": 7.2}}},
        "enrich_mikan_cards",
        [{"id": 7}],
        network=False,
    )
    observe(
        "enrich-hydrate-failed",
        {"cache": {"mikan_detail/7": {"id": 7}}, "fail": "hydrate_detail_bangumi_from_cache"},
        "enrich_mikan_cards",
        [{"id": 7}],
        network=False,
    )
    return result
