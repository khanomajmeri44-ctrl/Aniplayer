"""Controlled cache/config/model ports for genuine old mapping observations."""

from __future__ import annotations

import copy
import hashlib
from typing import Any


class MappingCache:
    def __init__(self, rows: dict[str, Any], trace: list[Any]) -> None:
        self.rows = copy.deepcopy(rows)
        self.trace = trace

    def get(self, section: str, key: str, ttl: int) -> Any:
        self.trace.append(["get", section, key, ttl])
        return copy.deepcopy(self.rows.get(key))

    def set(self, section: str, key: str, value: Any) -> None:
        self.trace.append(["set", section, key, copy.deepcopy(value)])
        self.rows[key] = copy.deepcopy(value)


class MappingModel:
    def __init__(self, trace: list[Any], available: bool, response: Any) -> None:
        self.trace, self.enabled, self.response = trace, available, response

    def available(self) -> bool:
        self.trace.append(["available"])
        return self.enabled

    def chat_json(self, messages: list[dict[str, Any]], *, max_tokens: int) -> dict[str, Any]:
        self.trace.append(["chat_json", copy.deepcopy(messages), max_tokens])
        if isinstance(self.response, Exception):
            raise self.response
        return copy.deepcopy(self.response)


def key(name: str, subject_id: int = 9) -> str:
    return hashlib.sha256(f"{subject_id}:{name}".encode("utf-8", "ignore")).hexdigest()


def observations(make: Any) -> dict[str, Any]:
    cases: list[dict[str, Any]] = [
        {"name": "disabled", "settings": {"episode_mapping_enabled": False}},
        {"name": "no-files", "files": []},
        {"name": "known-episode", "files": [{"kind": "video", "name": "episode", "episode": 1}]},
        {"name": "non-video", "files": [{"kind": "audio", "name": "song"}]},
        {"name": "no-candidates", "main": [], "special": []},
        {"name": "model-unavailable", "available": False},
        {"name": "model-error", "response": OSError("controlled model failure")},
        {"name": "empty-response", "response": {}},
        {"name": "valid-tv", "mapped": {"kind": "tv", "episode": 2, "confidence": 0.72}},
        {"name": "valid-sp", "mapped": {"kind": "sp", "episode": 1, "confidence": 0.91}},
        {"name": "below-threshold", "mapped": {"kind": "tv", "episode": 2, "confidence": 0.719}},
        {"name": "outside-candidates", "mapped": {"kind": "tv", "episode": 99, "confidence": 0.99}},
        {"name": "wrong-kind", "mapped": {"kind": "ova", "episode": 1, "confidence": 0.99}},
        {"name": "invalid-confidence", "mapped": {"kind": "tv", "episode": 1, "confidence": "bad"}},
        {"name": "fractional-model-truncation", "mapped": {"kind": "tv", "episode": 2.5, "confidence": 0.9}},
        {"name": "cached-valid", "cached": {"kind": "tv", "episode": 2, "confidence": 0.5}},
        {"name": "cached-invalid", "cached": {"kind": "tv", "episode": 99, "confidence": 0.99}},
        {"name": "cached-malformed", "cached": {"kind": "sp", "episode": "bad", "confidence": 0.99}},
        {"name": "foreign-filename", "mapped": {"filename": "foreign", "kind": "tv", "episode": 1, "confidence": 0.99}},
        {
            "name": "last-duplicate-wins",
            "response": {
                "mappings": [
                    None,
                    {"filename": "unknown.mkv", "kind": "tv", "episode": 1, "confidence": 0.9},
                    {"filename": "unknown.mkv", "kind": "sp", "episode": 1, "confidence": 0.8},
                ]
            },
        },
        {
            "name": "twenty-file-limit",
            "files": [{"kind": "video", "name": f"unknown-{i}.mkv", "extension": "keep"} for i in range(23)],
        },
        {"name": "two-hundred-candidate-limit", "main": [{"sort": i, "name": f"E{i}"} for i in range(1, 205)]},
    ]
    result: dict[str, Any] = {}
    for case in cases:
        trace: list[Any] = []
        files = copy.deepcopy(
            case.get("files", [{"kind": "video", "name": "unknown.mkv", "extension": {"kept": True}}])
        )
        cached = {key("unknown.mkv"): case["cached"]} if "cached" in case else {}
        cache = MappingCache(cached, trace)
        mapped = {"filename": "unknown.mkv", **case.get("mapped", {})}
        response = case.get("response", {"mappings": [mapped]} if "mapped" in case else {})
        model = MappingModel(trace, case.get("available", True), response)

        def settings(trace=trace, case=case) -> dict[str, Any]:
            trace.append(["config"])
            return {"ai": case.get("settings", {})}

        def factory(trace=trace, model=model) -> MappingModel:
            trace.append(["model_factory"])
            return model

        callback = make(cache, settings, factory)
        local = {"files": files, "unknown_field": "retain"}
        try:
            callback(
                local,
                copy.deepcopy(case.get("main", [{"sort": 1, "name": "E1"}, {"sort": 2, "name_cn": "第二话"}])),
                copy.deepcopy(case.get("special", [{"sort": 1, "name": "SP"}])),
                {"id": 9, "name_cn": "观测动画"},
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        else:
            error = None
        result[case["name"]] = {"local": local, "cache": cache.rows, "trace": trace, "error": error}
    return result
