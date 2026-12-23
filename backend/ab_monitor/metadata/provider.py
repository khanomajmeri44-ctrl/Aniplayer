"""Bangumi provider adapter: request construction, pagination, response parsing.

Provider 只负责把领域操作翻译成 provider 请求(路径/负载/分页)并把响应解析
成规范形状; 缓存、重试、执行控制和 SWR 全部归服务层。User-Agent 必须与旧
核心的 USER_AGENT 逐字相同, 属于对外承诺的一部分。
"""
from __future__ import annotations

from typing import Any, Protocol

from .contracts import EPISODE_PAGE_SIZE, TAG_SEARCH_LIMIT

BANGUMI_USER_AGENT = "AniPlayer/0.1 (AutoBangumi status dashboard)"


class JsonTransport(Protocol):
    """带重试与执行控制的 JSON 传输, 由服务层提供。"""

    def __call__(self, method: str, path: str, body: Any | None = None) -> Any: ...


class BangumiProvider:
    def __init__(self, transport: JsonTransport) -> None:
        self._transport = transport

    def search_subject(self, query: str, types: list[int] | None = None) -> dict[str, Any]:
        payload = {"keyword": query, "sort": "match", "filter": {"type": types or [2]}}
        value: dict[str, Any] = self._transport("POST", "/v0/search/subjects", payload)
        return value

    def search_subjects_by_tag(
        self,
        keyword: str,
        tags: list[str],
    ) -> Any:
        search_filter: dict[str, Any] = {"type": [2], "tag": tags}
        payload: dict[str, Any] = {"filter": search_filter, "limit": TAG_SEARCH_LIMIT}
        if keyword:
            payload["keyword"] = keyword
        return self._transport("POST", "/v0/search/subjects", payload)

    @staticmethod
    def normalize_tag_search(value: Any, year_from: int | None, year_to: int | None) -> dict[str, Any]:
        # Keep response normalization outside the service's transport fallback:
        # malformed result data must not be reported as a successful stale hit.
        rows = [row for row in ((value.get("data") if isinstance(value, dict) else None) or []) if isinstance(row, dict)]
        if year_from or year_to:
            lower = int(year_from or 1900)
            upper = int(year_to or 2999)

            def _year(row: dict[str, Any]) -> int:
                try:
                    return int(str(row.get("date") or "")[:4])
                except ValueError:
                    return 0

            rows = [row for row in rows if lower <= _year(row) <= upper]
        return {"data": rows}

    def search_persons(self, query: str) -> dict[str, Any]:
        value: dict[str, Any] = self._transport("POST", "/v0/search/persons", {"keyword": query})
        return value

    def calendar(self) -> Any:
        return self._transport("GET", "/calendar")

    def subject(self, subject_id: int) -> dict[str, Any]:
        value: dict[str, Any] = self._transport("GET", f"/v0/subjects/{subject_id}")
        return value

    def episodes(self, subject_id: int) -> list[dict[str, Any]]:
        all_items: list[dict[str, Any]] = []
        offset = 0
        limit = EPISODE_PAGE_SIZE
        while True:
            value = self._transport(
                "GET",
                f"/v0/episodes?subject_id={subject_id}&type=0&limit={limit}&offset={offset}",
            )
            if isinstance(value, dict):
                items = value.get("data") or []
                total = int(value.get("total") or len(items))
            elif isinstance(value, list):
                items = value
                total = len(items)
            else:
                items = []
                total = 0
            all_items.extend(items)
            if len(all_items) >= total or not items:
                break
            offset += limit
        return all_items

    def characters(self, subject_id: int) -> Any:
        return self._transport("GET", f"/v0/subjects/{subject_id}/characters")

    def subject_persons(self, subject_id: int) -> Any:
        return self._transport("GET", f"/v0/subjects/{subject_id}/persons")

    def related_subjects(self, subject_id: int) -> Any:
        return self._transport("GET", f"/v0/subjects/{subject_id}/subjects")

    def person(self, person_id: int) -> Any:
        return self._transport("GET", f"/v0/persons/{person_id}")

    def person_subjects(self, person_id: int) -> Any:
        return self._transport("GET", f"/v0/persons/{person_id}/subjects")

    def person_characters(self, person_id: int) -> Any:
        return self._transport("GET", f"/v0/persons/{person_id}/characters")
