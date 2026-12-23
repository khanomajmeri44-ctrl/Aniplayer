"""Controlled observations of the actual historical selection owner."""

from __future__ import annotations

import copy
import tempfile
from pathlib import Path


def resource(ep, variant="CHS", **extra):
    return {
        "episode": ep,
        "name": f"[Test][Show][{ep}][1080p][{variant}]",
        "url": f"https://example.test/{ep}-{variant}",
        "pubdate": "Tue, 06 Oct 2026 00:00:00 GMT",
        **extra,
    }


def cases():
    group = {"id": 1, "name": "ANI", "rss_url": "https://example.test/1"}
    sample = [resource(1), resource(2), resource(3)]
    candidate = {"group_id": 1, "group_name": "ANI", "group": group, "score": 10, "items": sample, "acceptable": True}
    rows = []
    for value in [None, "", "custom \n1080p", "  中文  ", 123, {"bad": True}]:
        rows.append({"op": "requirements", "private": {"follow": {"requirements_default": value}}})
    rows += [{"op": "requirements", "private": p} for p in [{}, {"follow": []}, {"follow": "bad"}]]
    for value in [
        None,
        {},
        {"rss_parser": {"filter": ["720", "", "RAW", 7, None]}},
        {"rss_parser": {"filter": []}},
        {"rss_parser": {"filter": "bad"}},
        {"rss_parser": "bad"},
    ]:
        rows.append({"op": "filters", "config": value})
    rows += [{"op": "filters", "config_text": "bad JSON"}, {"op": "filters", "missing": True}]
    for req in ["", "1080p 中文", "allow traditional", "仅简体 繁体", "avoid batch", "higher 以上"]:
        rows.append({"op": "derive_filters", "args": [req, ["繁体", "CHT", "720"]]})
    for sources in [
        [],
        sample,
        [resource(2), resource(4)],
        [resource(1, "CHT"), resource(1), resource(2)],
        [resource(1), resource(2, episode_kind="sp", name="Show SP02 1080p CHS")],
        [resource(1, url=None), resource("1.5"), resource(0)],
        [resource(1, magnet="magnet:test", url=None), resource(2, "RAW")],
    ]:
        rows.append({"op": "initial", "args": [sources, "1080p 中文", [], 3]})
    rows += [{"op": "initial", "args": [sample, "", [], n]} for n in [0, -1, 1, "bad"]]
    for items in [
        sample,
        [resource(1), resource(1, "CHT"), resource(1, "CHI")],
        [resource(1), resource(1, "CHT"), resource(2, name="Show SP02")],
        [resource(1, "CHT"), resource(1, "CHI")],
        [],
    ]:
        rows.append({"op": "variant_filters", "args": [items, items[:1]]})
    for sources in [
        sample,
        [],
        [resource(1, "RAW")],
        [resource(1), resource(4)],
        [resource(1), resource(2, name="Show SP02 1080p CHS")],
        [resource("bad")],
    ]:
        rows.append({"op": "score", "args": [group, sources, "1080p 中文", [], None, None]})
    rows += [
        {"op": "score", "args": [group, sample, "", [], 2, "RSS failure"]},
        {"op": "score", "args": [{"id": "bad"}, sample, "", [], None, None]},
    ]
    for feeds in [
        {"https://example.test/1": sample},
        {"https://example.test/1": []},
        {"https://example.test/1": "error"},
    ]:
        rows.append({"op": "candidates", "args": [{"title": "Show"}, [group], "1080p 中文", []], "feeds": feeds})
    rows += [
        {"op": "group_sources", "args": [group, "1080p 中文", [], False], "feeds": {"https://example.test/1": v}}
        for v in [sample, [*sample, resource(2, name="Show SP02 1080p CHS")], "error"]
    ]
    fallback = {
        "group_id": 2,
        "group": {"id": 2, "name": "Backup", "rss_url": "https://example.test/2"},
        "score": 5,
        "items": [resource(2), resource(3), resource(2, name="Show SP02 1080p CHS")],
    }
    for candidates in [
        [],
        [candidate],
        [{**candidate, "items": [resource(1), resource(3)]}, fallback],
        [{**candidate, "items": [resource(1, "CHT")]}, fallback],
        [{**candidate, "items": [resource(0), resource("bad")]}],
    ]:
        rows.append(
            {"op": "across", "args": [candidates, "1080p 中文", []], "kwargs": {"preferred_group_id": 1, "limit": 3}}
        )
    rss = [
        {"id": 1, "url": "https://mikanani.me/RSS/Bangumi?bangumiId=7&subgroupid=1", "name": "Group"},
        {"id": 1, "url": "https://mikanani.me/RSS/Bangumi?bangumiId=7&subgroupid=1"},
        {"id": 2, "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=7", "deleted": True},
        {"id": 3, "url": "https://mikanani.me/RSS/Bangumi?bangumiId=8"},
        {},
    ]
    for op in ["existing", "urls"]:
        rows.append(
            {
                "op": op,
                "rss": rss,
                "bangumi": [{"id": 9, "rss_link": rss[0]["url"], "official_title": "Show"}],
                "args": [7] if op == "existing" else [],
            }
        )
        rows.append({"op": op, "rss": [], "args": [7] if op == "existing" else []})
    rows.append({"op": "existing", "rss": rss, "args": ["bad"]})
    for response in [
        {"best_group_id": 1, "confidence": 0.7, "reason": " 好 ", "risk_flags": ["x"]},
        {"best_group_id": 0},
        {"best_group_id": 9},
        {"best_group_id": 1, "confidence": 0.2},
        {"best_group_id": 1, "confidence": "bad"},
        {"best_group_id": 1, "risk_flags": "bad", "reason": "x" * 510},
    ]:
        rows.append({"op": "ai", "args": [{"title": "Show"}, [candidate], "1080p 中文"], "model_response": response})
    rows += [
        {"op": "ai", "args": [{}, [candidate], ""], "available": False},
        {"op": "ai", "args": [{}, [], ""]},
        {"op": "ai", "args": [{}, [candidate], ""], "model_error": True},
        {"op": "ai", "args": [{}, [candidate], ""], "private": {"ai": {"follow_group_prompt": " custom "}}},
    ]
    for n, row in enumerate(rows):
        row["name"] = f"{row['op']}-{n}"
    return rows


class Inputs:
    def __init__(self, case, root):
        self.case = case
        self.trace = []
        self.path = root / "config.json"
        if not case.get("missing"):
            import json

            self.path.write_text(case.get("config_text", json.dumps(case.get("config", {}))))

    def private(self):
        self.trace.append(["settings"])
        return copy.deepcopy(self.case.get("private", {}))

    def rss(self):
        self.trace.append(["rss_rows"])
        return copy.deepcopy(self.case.get("rss", []))

    def bangumi(self):
        self.trace.append(["bangumi_rows"])
        return copy.deepcopy(self.case.get("bangumi", []))

    def feed(self, url, *, force_refresh=False, purpose="mikan"):
        self.trace.append(["feed", url, force_refresh, purpose])
        value = self.case.get("feeds", {}).get(url, [])
        if value == "error":
            raise OSError("controlled RSS error")
        return copy.deepcopy(value)

    def available(self):
        self.trace.append(["available"])
        return self.case.get("available", True)

    def chat_json(self, messages, *, max_tokens):
        self.trace.append(["model", copy.deepcopy(messages), max_tokens])
        if self.case.get("model_error"):
            raise OSError("controlled model error")
        return copy.deepcopy(self.case.get("model_response", {"best_group_id": 1}))

    def epoch(self):
        return 1791244800.0


def observations(factory):
    result = []
    names = {
        "requirements": "follow_requirements_default",
        "filters": "default_rss_filters",
        "score": "score_group_items",
        "candidates": "group_quality_candidates",
        "ai": "ai_choose_follow_group",
        "group_sources": "initial_sources_for_group",
        "across": "initial_sources_across_candidates",
        "existing": "existing_mikan_subscriptions",
        "urls": "existing_rss_by_url",
    }
    pure = {
        "derive_filters": "filters_from_requirements",
        "initial": "initial_episode_sources",
        "variant_filters": "auto_variant_filters_for_selected_sources",
    }
    for case in cases():
        with tempfile.TemporaryDirectory() as directory:
            inputs = Inputs(case, Path(directory))
            owner, functions = factory(inputs)
            try:
                method = (
                    getattr(functions, pure[case["op"]]) if case["op"] in pure else getattr(owner, names[case["op"]])
                )
                value = method(*copy.deepcopy(case.get("args", [])), **copy.deepcopy(case.get("kwargs", {})))
                outcome = {"value": value}
            except Exception as exc:
                outcome = {"error": type(exc).__name__, "message": str(exc)}
            result.append({"name": case["name"], "outcome": outcome, "trace": inputs.trace})
    return result
