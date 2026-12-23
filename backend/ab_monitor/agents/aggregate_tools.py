"""Aggregated read-only tools that replace several sequential model rounds.

``lookup_work`` merges Bangumi, Mikan and the local library in one call, and
``system_overview`` returns library/download/issue/job/service state in one
call.  Both are intentionally read-only: every mutation still goes through the
existing confirm-gated proposal and high-risk review paths.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from typing import Any

from ..jobs import JobActor
from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]
NormalizeText = Callable[[Any], str]

LOG = logging.getLogger("ab_monitor.agent_tools")


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_dict_list(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _positive_int(value: Any) -> int:
    try:
        result = int(str(value))
    except (TypeError, ValueError):
        return 0
    return result if result > 0 else 0


def _rating(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if 0 < result <= 10 else None


def _year(*values: Any) -> int | None:
    for value in values:
        try:
            result = int(str(value)[:4])
        except (TypeError, ValueError):
            continue
        if 1900 <= result <= 2200:
            return result
    return None


def _match_score(query_norm: str, *titles: Any) -> float:
    if not query_norm:
        return 0.0
    best = 0.0
    query_chars = set(query_norm)
    for raw in titles:
        title = str(raw or "").strip().lower()
        candidate = "".join(char for char in title if char.isalnum() or "\u3040" <= char <= "\u9fff")
        if not candidate:
            continue
        if candidate == query_norm:
            return 1.0
        if query_norm in candidate or candidate in query_norm:
            best = max(best, 0.9)
            continue
        if len(query_norm) >= 2 and len(candidate) >= 2:
            overlap = len(query_chars & set(candidate))
            best = max(best, min(0.65, overlap / max(len(query_chars), 1) * 0.7))
    return best


def _playable_episodes(item: Mapping[str, Any]) -> int:
    return sum(
        1
        for status in item.get("episode_statuses") or []
        if isinstance(status, dict) and (status.get("playable") or status.get("local_files"))
    )


def _title_key(title: str, normalized: NormalizeText) -> str:
    value = "".join(
        char
        for char in normalized(title)
        if char.isalnum() or "\u3040" <= char <= "\u9fff"
    )
    return f"title:{value}" if value else ""


def _matching_key(rows: dict[str, dict[str, Any]], fallback: str, subject_id: int) -> str:
    if subject_id:
        for key, row in rows.items():
            if row.get("bangumi_subject_id") == subject_id:
                return key
        if rows.get(fallback, {}).get("bangumi_subject_id"):
            return ""
    return fallback


@dataclass(slots=True)
class LookupWorkTool:
    clean_text: CleanText
    normalized: NormalizeText
    spec = AgentToolSpec(
        name="lookup_work",
        description=(
            "一次并行检索一部作品：Bangumi 条目（id/评分/年份/简介/封面）+ Mikan 字幕组条目（mikan id）+ "
            "本地片库命中（local_id/可播集数）。用户点名找番、确认是否有资源、判断本地是否可看时优先使用，"
            "通常可以替代连续的 search_bangumi + search_mikan + search_local_library。"
            "需要标签/别名/放送等更细资料时再调用 get_bangumi_subject 等专项工具。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "作品名（中文/日文/罗马音均可）"},
            },
            "required": ["query"],
        },
    )

    def _enrich_media_playability(
        self,
        context: AgentToolContext,
        rows: list[dict[str, Any]],
    ) -> None:
        """Use the shared media snapshot so the tool's playable count matches delivery."""

        snapshots = getattr(getattr(context, "service", None), "snapshots", None)
        if snapshots is None:
            return
        try:
            media_index = snapshots.media_items_by_subject()
        except Exception:
            return
        subject_ids = {
            _positive_int(row.get("bangumi_subject_id"))
            for row in rows
        } - {0}
        media_items = [
            item
            for subject_id in subject_ids
            for item in media_index.get(subject_id) or []
        ]
        if not media_items:
            return
        try:
            files_by_item = snapshots.files_for_media_items(media_items)
        except Exception:
            files_by_item = {}
        for row in rows:
            subject_id = _positive_int(row.get("bangumi_subject_id"))
            items = media_index.get(subject_id) or []
            if not items:
                continue
            try:
                count = snapshots.playable_episode_count(items, files_by_item=files_by_item)
            except Exception:
                continue
            row["playable_episodes"] = max(int(row.get("playable_episodes") or 0), count)

    def _local_rows(
        self,
        query_norm: str,
        context: AgentToolContext,
        rows: dict[str, dict[str, Any]],
        title_keys: dict[str, str],
    ) -> tuple[list[dict[str, Any]], bool]:
        allowed = (
            context.is_admin
            or context.permissions is None
            or "monitor.view" in context.permissions
        )
        if not allowed:
            return [], False
        try:
            snapshot = context.runtime.research.catalog.snapshot() or {}
        except Exception as exc:
            LOG.info("lookup_work local snapshot unavailable type=%s", type(exc).__name__)
            return [], True
        matches: list[tuple[float, dict[str, Any]]] = []
        for item in _as_dict_list(snapshot.get("items")):
            title = self.clean_text(item.get("title"), 160)
            subject = _as_dict(_as_dict(item.get("bangumi_tv")).get("subject"))
            score = _match_score(
                query_norm,
                title,
                subject.get("name"),
                subject.get("name_cn"),
                *(item.get("search_aliases") or []),
            )
            if score < 0.6:
                continue
            local_id = _positive_int(item.get("id"))
            if not local_id:
                continue
            subject_id = _positive_int(subject.get("id") or _as_dict(item.get("bangumi_tv")).get("subject_id"))
            key = _matching_key(rows, title_keys.get(_title_key(title, self.normalized), ""), subject_id)
            if key:
                row = rows[key]
            else:
                key = f"local:{local_id}"
                row = {
                    "title": title,
                    "name": "",
                    "name_cn": title,
                    "original_title": "",
                    "bangumi_subject_id": subject_id or None,
                    "mikan_id": None,
                    "local_id": None,
                    "year": None,
                    "rating": None,
                    "rating_total": None,
                    "summary": "",
                    "cover": "",
                    "playable_episodes": 0,
                    "sources": [],
                    "_evidence_sources": [],
                }
                rows[key] = row
                title_keys.setdefault(_title_key(title, self.normalized), key)
            row["bangumi_subject_id"] = row.get("bangumi_subject_id") or subject_id or None
            row["local_id"] = local_id
            row["playable_episodes"] = _playable_episodes(item)
            row["sources"] = list(dict.fromkeys([*(row.get("sources") or []), "local"]))
            row["_evidence_sources"] = list(
                dict.fromkeys([*(row.get("_evidence_sources") or []), "local"])
            )
            row["summary"] = row.get("summary") or self.clean_text(subject.get("summary"), 300)
            row["cover"] = row.get("cover") or str(item.get("cover") or "")
            row["year"] = row.get("year") or _year(subject.get("date"), item.get("premier_date"))
            row["rating"] = row.get("rating") or _rating(
                _as_dict(subject.get("rating")).get("score")
            )
            context.seen["local"].add(local_id)
            matches.append((score, row))
        matches.sort(key=lambda pair: pair[0], reverse=True)
        local_matches = [row for _score, row in matches[:6]]
        self._enrich_media_playability(context, local_matches)
        return local_matches, True

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        query = self.clean_text(arguments.get("query"), 200)
        if not query:
            return {"ok": False, "error": "缺少作品名"}
        query_norm = self.normalized(query)
        metadata = context.runtime.research.metadata
        errors: list[str] = []
        skipped: list[str] = []
        can_mikan = (
            context.is_admin
            or context.permissions is None
            or "mikan.browse" in context.permissions
        )

        def safe(label: str, call: Callable[[], Any]) -> dict[str, Any]:
            try:
                value = call()
            except InterruptedError:
                raise
            except Exception as exc:
                LOG.info("lookup_work %s unavailable type=%s", label, type(exc).__name__)
                errors.append(f"{label}_unavailable")
                return {}
            return _as_dict(value)

        bangumi_payload: dict[str, Any] = {}
        mikan_payload: dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=2 if can_mikan else 1) as pool:
            jobs = [("bangumi", pool.submit(copy_context().run, safe, "bangumi", lambda: metadata.search_subject(query)))]
            if can_mikan:
                jobs.append(("mikan", pool.submit(copy_context().run, safe, "mikan", lambda: metadata.search_mikan(query))))
            else:
                skipped.append("mikan_permission")
            values = {label: future.result() for label, future in jobs}
        bangumi_payload = values.get("bangumi", {})
        if not bangumi_payload.get("data"):
            from ..rules.movie_release import expand_shorthand

            expanded = expand_shorthand(query)
            if expanded != query:
                bangumi_payload = safe("bangumi", lambda: metadata.search_subject(expanded))
        mikan_payload = values.get("mikan", {})

        rows: dict[str, dict[str, Any]] = {}
        title_keys: dict[str, str] = {}
        for item in _as_dict_list(bangumi_payload.get("data"))[:8]:
            subject_id = _positive_int(item.get("id"))
            name = self.clean_text(item.get("name"), 160)
            name_cn = self.clean_text(item.get("name_cn"), 160)
            title = name_cn or name
            if not title:
                continue
            key = f"bangumi:{subject_id}" if subject_id else _title_key(title, self.normalized)
            if not key:
                continue
            row = {
                "title": title,
                "name": name,
                "name_cn": name_cn,
                "original_title": name,
                "bangumi_subject_id": subject_id or None,
                "mikan_id": None,
                "local_id": None,
                "year": _year(item.get("date")),
                "rating": _rating(_as_dict(item.get("rating")).get("score")),
                "rating_total": _as_dict(item.get("rating")).get("total"),
                "summary": self.clean_text(item.get("summary"), 300),
                "cover": str(_as_dict(item.get("images")).get("large") or ""),
                "playable_episodes": 0,
                "sources": ["bangumi"],
                "_evidence_sources": ["bangumi"],
            }
            rows[key] = row
            title_keys.setdefault(_title_key(title, self.normalized), key)
            if name:
                title_keys.setdefault(_title_key(name, self.normalized), key)
            if subject_id:
                context.seen["bangumi"].add(subject_id)

        for item in _as_dict_list(mikan_payload.get("items"))[:8]:
            mikan_id = _positive_int(item.get("id"))
            title = self.clean_text(item.get("title"), 160)
            if not mikan_id or not title:
                continue
            linked = _as_dict(item.get("bangumi"))
            subject_id = _positive_int(linked.get("id"))
            key = _matching_key(rows, title_keys.get(_title_key(title, self.normalized), ""), subject_id)
            if not key:
                key = f"mikan:{mikan_id}"
                rows[key] = {
                    "title": title,
                    "name": "",
                    "name_cn": "",
                    "original_title": "",
                    "bangumi_subject_id": subject_id or None,
                    "mikan_id": None,
                    "local_id": None,
                    "year": _year(linked.get("date")),
                    "rating": _rating(linked.get("score")),
                    "rating_total": linked.get("total"),
                    "summary": "",
                    "cover": str(item.get("cover") or item.get("image_local") or item.get("image") or ""),
                    "playable_episodes": 0,
                    "sources": [],
                    "_evidence_sources": [],
                }
                title_keys.setdefault(_title_key(title, self.normalized), key)
            row = rows[key]
            row["mikan_id"] = row.get("mikan_id") or mikan_id
            row["cover"] = row.get("cover") or str(
                item.get("cover") or item.get("image_local") or item.get("image") or ""
            )
            row["rating"] = row.get("rating") or _rating(linked.get("score"))
            row["rating_total"] = row.get("rating_total") or linked.get("total")
            row["sources"] = list(dict.fromkeys([*(row.get("sources") or []), "mikan"]))
            row["_evidence_sources"] = list(
                dict.fromkeys([*(row.get("_evidence_sources") or []), "mikan"])
            )
            context.seen["mikan"].add(mikan_id)
            if subject_id:
                context.seen["bangumi"].add(subject_id)

        local_rows, local_allowed = self._local_rows(query_norm, context, rows, title_keys)
        if not local_allowed:
            skipped.append("local_permission")

        ranked = sorted(
            rows.values(),
            key=lambda row: (
                _match_score(
                    query_norm,
                    row.get("title"),
                    row.get("name"),
                    row.get("name_cn"),
                    row.get("summary"),
                )
                + (0.1 if row.get("local_id") else 0.0)
                + (0.05 if row.get("mikan_id") else 0.0),
                float(row.get("rating") or 0),
            ),
            reverse=True,
        )
        from .movie_lookup import prioritize

        prioritize(context, query, ranked)
        results = ranked[:8]
        return {
            "ok": True,
            "query": query,
            "results": results,
            "counts": {
                "bangumi": sum(1 for row in results if row.get("bangumi_subject_id")),
                "mikan": sum(1 for row in results if row.get("mikan_id")),
                "local": len(local_rows),
            },
            "skipped": skipped,
            "errors": errors,
            "_result_budget": 14_000,
        }


@dataclass(slots=True)
class SystemOverviewTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="system_overview",
        description=(
            "一次返回系统总览：片库/订阅计数与可播集数、当前下载实况（qB + 后台任务）、下载坏集摘要、"
            "最近后台任务，以及 AI/qB/夸克/PikPak/媒体库/任务服务是否可用。"
            "用户问「现在什么情况/任务/下载/片库/哪个工具坏了」时优先使用，可替代多个连续查询。"
            "只读，不提交、不删除任何任务。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "每类最多返回条数（默认 8，最大 12）"},
            },
        },
        required_permission="monitor.view",
        risk="low",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        try:
            limit = max(1, min(int(arguments.get("limit") or 8), 12))
        except (TypeError, ValueError):
            limit = 8
        errors: list[str] = []
        try:
            snapshot = context.runtime.research.catalog.snapshot() or {}
        except Exception as exc:
            LOG.info("system_overview snapshot unavailable type=%s", type(exc).__name__)
            snapshot = {}
            errors.append("snapshot_unavailable")
        items = _as_dict_list(snapshot.get("items"))
        playable_titles = sum(1 for item in items if _playable_episodes(item) > 0)
        playable_episodes = sum(_playable_episodes(item) for item in items)
        finished = sum(1 for item in items if bool(item.get("finished")))
        library = {
            "subscriptions": len(items),
            "with_playable": playable_titles,
            "episodes": sum(len(item.get("episode_statuses") or []) for item in items),
            "playable_episodes": playable_episodes,
            "finished": finished,
            "ongoing": max(0, len(items) - finished),
        }

        try:
            from .builtin_tools import collect_download_issues

            issues = collect_download_issues(items)
        except Exception as exc:
            LOG.info("system_overview issues unavailable type=%s", type(exc).__name__)
            issues = []
            errors.append("issues_unavailable")

        owner_id = str(context.user_id or "")
        is_admin = bool(context.is_admin)
        download_view: dict[str, Any] = {}
        try:
            overview = getattr(service, "download_overview", None)
            if callable(overview):
                download_view = overview(owner_id=owner_id, is_admin=is_admin, limit=limit) or {}
            else:
                rows = service.active_download_rows(owner_id=owner_id, is_admin=is_admin)
                download_view = {
                    "qb_ok": None,
                    "items": [
                        {
                            "title": self.clean_text(row.get("title"), 120),
                            "source": self.clean_text(row.get("source"), 30),
                            "state": self.clean_text(row.get("state"), 40),
                            "progress": row.get("progress"),
                            "speed": self.clean_text(row.get("speed"), 30),
                        }
                        for row in rows[:limit]
                    ],
                    "tracked": len(rows),
                }
        except Exception as exc:
            LOG.info("system_overview downloads unavailable type=%s", type(exc).__name__)
            download_view = {"qb_ok": None, "items": [], "tracked": 0}
            errors.append("downloads_unavailable")

        recent_jobs: list[dict[str, Any]] = []
        jobs_ok: bool | None = None
        try:
            jobs = getattr(service, "jobs", None)
            payload = jobs.queries.list_for_user(JobActor(user_id=owner_id, is_admin=is_admin)) if jobs else {}
            recent_jobs = [
                {
                    "title": self.clean_text(job.get("title"), 100),
                    "type": self.clean_text(job.get("type"), 40),
                    "status": self.clean_text(job.get("status"), 30),
                    "percent": job.get("percent"),
                    "message": self.clean_text(job.get("message"), 160),
                }
                for job in _as_dict_list(_as_dict(payload).get("jobs"))[:limit]
            ]
            jobs_ok = jobs is not None
        except Exception as exc:
            LOG.info("system_overview jobs unavailable type=%s", type(exc).__name__)
            errors.append("jobs_unavailable")
            jobs_ok = False

        try:
            ai_ok: bool | None = bool(context.runtime.research.model().available())
        except Exception:
            ai_ok = None
        media_library = getattr(context.runtime, "media_library", None)
        media_ok = bool(getattr(media_library, "repository", None))
        quark_ok: bool | None = None
        pikpak_ok: bool | None = None
        try:
            quark_ok = bool(service.quark.settings().enabled)
        except Exception:
            quark_ok = None
        try:
            pikpak_ok = bool(service.pikpak.settings().enabled)
        except Exception:
            pikpak_ok = None
        capabilities = {
            "ai": ai_ok,
            "metadata": bool(getattr(context.runtime.research, "metadata", None)),
            "qb": download_view.get("qb_ok"),
            "quark": quark_ok,
            "pikpak": pikpak_ok,
            "media_library": media_ok,
            "jobs": jobs_ok,
        }
        degraded = [name for name, value in capabilities.items() if value is False]
        return {
            "ok": True,
            "library": library,
            "downloads": {
                "tracked": download_view.get("tracked", len(download_view.get("items") or [])),
                "qb_ok": download_view.get("qb_ok"),
                "items": _as_dict_list(download_view.get("items"))[:limit],
            },
            "issues": {"count": len(issues), "items": issues[:limit]},
            "jobs": recent_jobs,
            "capabilities": capabilities,
            "degraded": degraded,
            "errors": errors,
            "_result_budget": 16_000,
        }
