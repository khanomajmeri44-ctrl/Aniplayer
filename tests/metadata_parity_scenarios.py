"""Shared scenario drivers for the Bangumi metadata parity suite.

同一组驱动分别跑在迁移前的旧 BangumiClient(桩在 HTTP opener 层)与迁移后的
新 MetadataService(桩在网络端口层), 产出可逐项比较的行为清单:
请求序列(方法/路径/请求体/请求头/超时), 返回值或错误, 缓存落盘值。
两侧的桩都收到 urllib Request 对象, 因此记录口径完全一致。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
from io import BytesIO
from typing import Any

RETRIES = 3
RETRY_DELAY_SECONDS = 0.05
CACHE_TTL_SECONDS = 21600
API_BASE = "https://api.bgm.tv"


class FakeResponse:
    def __init__(self, payload: bytes):
        self.payload = payload

    def read(self, size: int = -1) -> bytes:
        return self.payload

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _record_request(request: Any, timeout: float, calls: list[dict[str, Any]]) -> None:
    body = None
    if request.data is not None:
        body = json.loads(request.data.decode("utf-8"))
    calls.append(
        {
            "method": request.get_method(),
            "path": str(request.full_url).removeprefix(API_BASE),
            "body": body,
            "headers": dict(request.headers),
            "timeout": float(timeout),
        }
    )


class ScriptedOpener:
    """Old-side stub: replaces BangumiClient.opener.

    script 每项是 bytes(成功响应体)或 Exception(直接抛出)。带 gate 时,
    每次请求先等 gate 再消费脚本, 供 SWR 场景把后台刷新挡在途上。
    """

    def __init__(self, script: list[bytes | BaseException], calls: list[dict[str, Any]], gate: threading.Event | None = None):
        self.script = list(script)
        self.calls = calls
        self.gate = gate

    def open(self, request: Any, timeout: float = 0.0) -> FakeResponse:
        if self.gate is not None:
            self.gate.wait(5)
        _record_request(request, timeout, self.calls)
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        return FakeResponse(step)


def http_error(status: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://api.bgm.tv/test", status, "boom", {}, BytesIO(b"{}")
    )


def wait_until(predicate: Any, timeout_s: float = 5.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def cache_dump(cache: Any) -> list[list[Any]]:
    rows: list[list[Any]] = []
    data = getattr(cache, "data", None)
    if data is None:
        return rows
    for section in sorted(data):
        entries = data.get(section) or {}
        if not isinstance(entries, dict):
            continue
        for key in sorted(entries, key=str):
            entry = entries[key]
            if isinstance(entry, dict) and "value" in entry:
                rows.append([section, str(key), entry.get("value")])
    return rows


def backdate(cache: Any, section: str, key: str, age_seconds: float) -> None:
    cache.data[section][key]["ts"] = time.time() - age_seconds


def _outcome(call: Any) -> Any:
    try:
        value = call()
    except BaseException as exc:
        return {"__error__": type(exc).__name__, "code": getattr(exc, "code", None)}
    return value


def scenarios() -> list[tuple[str, Any]]:
    """(name, driver) 列表; driver(client, kit) -> dict 行为清单条目。"""

    def subject_fresh_cached_force(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([b'{"id": 19, "name": "first"}', b'{"id": 19, "name": "second"}'])
        first = client.subject(19)
        second = client.subject(19)
        third = client.subject(19, force_refresh=True)
        return {"result": [first, second, third], "cache": cache_dump(kit.cache)}

    def search_subject_flow(client: Any, kit: Any) -> dict[str, Any]:
        empty = client.search_subject("   ")
        kit.script([b'{"data": [{"id": 1}]}', b'{"data": [{"id": 2}]}'])
        first = client.search_subject("test")
        cached = client.search_subject("test")
        forced = client.search_subject("test", force_refresh=True)
        return {
            "result": {"empty": empty, "first": first, "cached": cached, "forced": forced},
            "cache": cache_dump(kit.cache),
        }

    def search_subject_retryable_exhausted_no_cache(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([urllib.error.URLError("down")] * RETRIES)
        return {"result": _outcome(lambda: client.search_subject("gone")), "cache": cache_dump(kit.cache)}

    def search_subject_error_serves_stale(client: Any, kit: Any) -> dict[str, Any]:
        kit.cache.set("search", "old", {"data": [{"id": 0, "stale": True}]})
        backdate(kit.cache, "search", "old", 10 * 24 * 3600)
        kit.script([http_error(500)] * RETRIES)
        value = client.search_subject("old")
        return {"result": value, "cache": cache_dump(kit.cache)}

    def search_subject_404_immediate(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([http_error(404)])
        return {"result": _outcome(lambda: client.search_subject("missing")), "cache": cache_dump(kit.cache)}

    def search_subject_429_retries(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([http_error(429)] * RETRIES)
        return {"result": _outcome(lambda: client.search_subject("limited")), "cache": cache_dump(kit.cache)}

    def retry_succeeds_third_attempt(client: Any, kit: Any) -> dict[str, Any]:
        kit.script(
            [
                urllib.error.URLError("down"),
                urllib.error.URLError("down"),
                b'{"data": [{"id": 7, "attempt": 3}]}',
            ]
        )
        value = client.search_subject("flaky")
        return {"result": value, "cache": cache_dump(kit.cache)}

    def parse_failure_is_not_retryable(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([b"not json at all", b'{"data": []}'])
        return {"result": _outcome(lambda: client.search_subject("broken")), "cache": cache_dump(kit.cache)}

    def tag_search_filters_year_window(client: Any, kit: Any) -> dict[str, Any]:
        payload = {
            "data": [
                {"id": 1, "date": "2021-04-01"},
                {"id": 2, "date": "2019-01-01"},
                {"id": 3, "date": "2023-12-31"},
                {"id": 4, "date": ""},
                {"id": 5},
                {"id": 6, "date": "2024-01-01"},
            ]
        }
        kit.script([json.dumps(payload).encode("utf-8"), b'{"data": []}'])
        first = client.search_subjects_by_tag("日常", ["日常", "搞笑", "治愈", "多余"], 2020, 2023)
        no_tags = client.search_subjects_by_tag("随便", [])
        return {"result": {"first": first, "no_tags": no_tags}, "cache": cache_dump(kit.cache)}

    def tag_search_without_keyword(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([b'{"data": [{"id": 9, "date": "2022-06-01"}]}'])
        value = client.search_subjects_by_tag("", ["科幻"], None, None)
        return {"result": value, "cache": cache_dump(kit.cache)}

    def search_persons_stale_fallback(client: Any, kit: Any) -> dict[str, Any]:
        kit.cache.set("person_search", "aya", {"data": [{"id": 5, "stale": True}]})
        backdate(kit.cache, "person_search", "aya", 30 * 24 * 3600)
        kit.script([urllib.error.URLError("down")] * RETRIES)
        value = client.search_persons("aya")
        return {"result": value, "cache": cache_dump(kit.cache)}

    def calendar_normalizes_non_list(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([b'{"unexpected": true}'])
        first = client.calendar()
        cached = client.calendar()
        return {"result": [first, cached], "cache": cache_dump(kit.cache)}

    def calendar_list_passthrough(client: Any, kit: Any) -> dict[str, Any]:
        kit.script(['[{"weekday": {"cn": "星期一"}}]'.encode()])
        value = client.calendar(force_refresh=False)
        return {"result": value, "cache": cache_dump(kit.cache)}

    def subject_swr_serves_stale_then_refreshes(client: Any, kit: Any) -> dict[str, Any]:
        kit.cache.set("subjects", "19", {"id": 19, "name": "old"})
        backdate(kit.cache, "subjects", "19", 10 * 24 * 3600)
        gate = threading.Event()
        kit.script([b'{"id": 19, "name": "new"}'], gate=gate)
        started = time.perf_counter()
        immediate = client.subject(19)
        elapsed = time.perf_counter() - started
        gate.set()
        wait_until(lambda: kit.cache.get("subjects", "19", 60) == {"id": 19, "name": "new"})
        return {
            "result": {"immediate": immediate, "elapsed_fast": elapsed < 0.5},
            "cache": cache_dump(kit.cache),
        }

    def subject_swr_failure_backoff(client: Any, kit: Any) -> dict[str, Any]:
        kit.cache.set("subjects", "21", {"id": 21, "name": "old"})
        backdate(kit.cache, "subjects", "21", 10 * 24 * 3600)
        kit.script([TimeoutError("slow")] * RETRIES)
        first = client.subject(21)
        wait_until(lambda: not kit.swr_inflight("subjects:21"))
        second = client.subject(21)
        return {"result": {"first": first, "second": second}, "cache": cache_dump(kit.cache)}

    def subject_no_cache_error_raises(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([http_error(503)] * RETRIES)
        return {"result": _outcome(lambda: client.subject(404)), "cache": cache_dump(kit.cache)}

    def episodes_pagination(client: Any, kit: Any) -> dict[str, Any]:
        page1 = {"data": [{"id": i} for i in range(3)], "total": 5}
        page2 = {"data": [{"id": i} for i in range(3, 5)], "total": 5}
        kit.script([json.dumps(page1).encode("utf-8"), json.dumps(page2).encode("utf-8")])
        value = client.episodes(19)
        cached = client.episodes(19)
        return {"result": {"first": value, "cached": cached}, "cache": cache_dump(kit.cache)}

    def episodes_list_response_without_total(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([b'[{"id": 1}, {"id": 2}]'])
        value = client.episodes(23)
        return {"result": value, "cache": cache_dump(kit.cache)}

    def episodes_fetch_disabled(client: Any, kit: Any) -> dict[str, Any]:
        empty = client.episodes(31)
        kit.cache.set("episodes", "31", [{"ep": 1, "stale": True}])
        backdate(kit.cache, "episodes", "31", 10 * 24 * 3600)
        stale = client.episodes(31)
        time.sleep(0.2)
        return {"result": {"empty": empty, "stale": stale}, "cache": cache_dump(kit.cache)}

    def episodes_swr_gated_by_flag(client: Any, kit: Any) -> dict[str, Any]:
        kit.cache.set("episodes", "19", [{"ep": 1}])
        backdate(kit.cache, "episodes", "19", 10 * 24 * 3600)
        gate = threading.Event()
        kit.script([b'[{"ep": 1}, {"ep": 2}]'], gate=gate)
        immediate = client.episodes(19)
        gate.set()
        wait_until(lambda: kit.cache.get("episodes", "19", 60) == [{"ep": 1}, {"ep": 2}])
        return {"result": immediate, "cache": cache_dump(kit.cache)}

    def characters_normalizes_non_list(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([b'{"unexpected": 1}'])
        first = client.characters(19)
        cached = client.characters(19)
        return {"result": [first, cached], "cache": cache_dump(kit.cache)}

    def subject_persons_flow(client: Any, kit: Any) -> dict[str, Any]:
        kit.script(['[{"id": 3, "name": "监督"}]'.encode()])
        value = client.subject_persons(19)
        cached = client.subject_persons(19)
        return {"result": [value, cached], "cache": cache_dump(kit.cache)}

    def related_subjects_stale_fallback(client: Any, kit: Any) -> dict[str, Any]:
        kit.cache.set("related_subjects", "19", [{"id": 1, "stale": True}])
        backdate(kit.cache, "related_subjects", "19", 10 * 24 * 3600)
        kit.script([http_error(500)] * RETRIES)
        value = client.related_subjects(19)
        return {"result": value, "cache": cache_dump(kit.cache)}

    def person_non_dict_returns_none_uncached(client: Any, kit: Any) -> dict[str, Any]:
        kit.script([b'[{"id": 8}]'])
        value = client.person(8)
        return {"result": value, "cache": cache_dump(kit.cache)}

    def person_flow(client: Any, kit: Any) -> dict[str, Any]:
        kit.script(['{"id": 8, "name": "人物"}'.encode()])
        value = client.person(8)
        cached = client.person(8)
        return {"result": [value, cached], "cache": cache_dump(kit.cache)}

    def person_subjects_and_characters(client: Any, kit: Any) -> dict[str, Any]:
        kit.script(
            [
                b'[{"id": 1, "subject": {"id": 10}}]',
                b'[{"id": 2, "characters": []}]',
            ]
        )
        works = client.person_subjects(8)
        roles = client.person_characters(8)
        cached_works = client.person_subjects(8)
        return {
            "result": {"works": works, "roles": roles, "cached_works": cached_works},
            "cache": cache_dump(kit.cache),
        }

    return [
        ("subject_fresh_cached_force", subject_fresh_cached_force),
        ("search_subject_flow", search_subject_flow),
        ("search_subject_retryable_exhausted_no_cache", search_subject_retryable_exhausted_no_cache),
        ("search_subject_error_serves_stale", search_subject_error_serves_stale),
        ("search_subject_404_immediate", search_subject_404_immediate),
        ("search_subject_429_retries", search_subject_429_retries),
        ("retry_succeeds_third_attempt", retry_succeeds_third_attempt),
        ("parse_failure_is_not_retryable", parse_failure_is_not_retryable),
        ("tag_search_filters_year_window", tag_search_filters_year_window),
        ("tag_search_without_keyword", tag_search_without_keyword),
        ("search_persons_stale_fallback", search_persons_stale_fallback),
        ("calendar_normalizes_non_list", calendar_normalizes_non_list),
        ("calendar_list_passthrough", calendar_list_passthrough),
        ("subject_swr_serves_stale_then_refreshes", subject_swr_serves_stale_then_refreshes),
        ("subject_swr_failure_backoff", subject_swr_failure_backoff),
        ("subject_no_cache_error_raises", subject_no_cache_error_raises),
        ("episodes_pagination", episodes_pagination),
        ("episodes_list_response_without_total", episodes_list_response_without_total),
        ("episodes_fetch_disabled", episodes_fetch_disabled),
        ("episodes_swr_gated_by_flag", episodes_swr_gated_by_flag),
        ("characters_normalizes_non_list", characters_normalizes_non_list),
        ("subject_persons_flow", subject_persons_flow),
        ("related_subjects_stale_fallback", related_subjects_stale_fallback),
        ("person_non_dict_returns_none_uncached", person_non_dict_returns_none_uncached),
        ("person_flow", person_flow),
        ("person_subjects_and_characters", person_subjects_and_characters),
    ]


FETCH_DISABLED_SCENARIOS = {"episodes_fetch_disabled"}


class ScenarioKit:
    """旧侧捕获用的 kit: JSON 文件缓存 + opener 桩。"""

    def __init__(self, cache: Any, opener_holder: Any) -> None:
        self.cache = cache
        self.opener_holder = opener_holder
        self.calls: list[dict[str, Any]] = []
        self._gate: threading.Event | None = None

    def script(self, steps: list[bytes | BaseException], gate: threading.Event | None = None) -> None:
        self._gate = gate
        self.opener_holder.opener = ScriptedOpener(steps, self.calls, gate)

    def swr_inflight(self, tag: str) -> bool:
        return tag in self.opener_holder._swr_inflight
