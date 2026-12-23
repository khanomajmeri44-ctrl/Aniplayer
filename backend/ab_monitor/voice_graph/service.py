"""声优关系图构建服务。

把片库角色缓存(`bangumi_characters`, credits 域维护、worker 慢速预热)
投影为「声优共演图」: 节点=声优, 边=同作品内两两共演。全程只读本地
缓存, 不发起任何外部请求; 结果整体缓存, 过期纯本地重算。
"""
from __future__ import annotations

import time
from collections import defaultdict
from itertools import combinations
from typing import Any, cast

from ..persistence.clock import now_iso
from .contracts import (
    DEFAULT_NODE_LIMIT,
    MAIN_ROLE_RELATIONS,
    MAX_EDGE_SUBJECT_REFS,
    MAX_EDGES,
    MAX_NODE_LIMIT,
    MIN_READY_SUBJECTS,
    NAMESPACE_SNAPSHOT,
    NODE_TOP_WORKS,
    SNAPSHOT_KEY,
    SNAPSHOT_TTL_SECONDS,
    VoiceGraphEdge,
    VoiceGraphNode,
    VoiceGraphRuntime,
    VoiceGraphSnapshot,
    VoiceGraphSubject,
)


def _integer(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _text(value: Any, limit: int = 240) -> str:
    return str(value or "").strip()[:limit]


def _image(value: Any) -> str:
    images = value if isinstance(value, dict) else {}
    return str(
        images.get("large")
        or images.get("common")
        or images.get("medium")
        or images.get("small")
        or images.get("grid")
        or ""
    )


def _infobox_text(profile: dict[str, Any], key: str) -> str:
    for row in profile.get("infobox") or []:
        if not isinstance(row, dict) or _text(row.get("key"), 80) != key:
            continue
        value = row.get("value")
        if isinstance(value, str):
            return _text(value)
        if isinstance(value, dict):
            return _text(value.get("v") or value.get("value"))
        if isinstance(value, list):
            for item in value:
                text = _text(item.get("v") or item.get("value")) if isinstance(item, dict) else _text(item)
                if text:
                    return text
    return ""


def _clamp_limit(limit: int) -> int:
    if limit <= 0:
        return DEFAULT_NODE_LIMIT
    return min(max(limit, 1), MAX_NODE_LIMIT)


class VoiceGraphService:
    def __init__(self, runtime: VoiceGraphRuntime):
        self.runtime = runtime

    # ------------------------------------------------------------------ api

    def build(self, *, limit: int = 0) -> dict[str, Any]:
        """返回关系图载荷。limit<=0 用默认上限; 快照按满额缓存, 小 limit 只是投影。"""
        capped = _clamp_limit(limit)
        snapshot, cache_hit, age_seconds = self._load_snapshot()
        if snapshot is None:
            snapshot = self._compute_snapshot()
            self._store_snapshot(snapshot)
        return self._project(snapshot, capped, cache_hit=cache_hit, age_seconds=age_seconds)

    # ------------------------------------------------------------- snapshot

    def _load_snapshot(self) -> tuple[VoiceGraphSnapshot | None, bool, int]:
        entry = self.runtime.repository.get_cache_entry(NAMESPACE_SNAPSHOT, SNAPSHOT_KEY)
        if not isinstance(entry, dict):
            return None, False, 0
        value = entry.get("value")
        if not isinstance(value, dict) or not isinstance(value.get("nodes"), list):
            return None, False, 0
        expires_at = float(entry.get("expires_at") or 0)
        now = time.time()
        if expires_at and expires_at <= now:
            return None, False, 0
        age = max(0, int(now - float(entry.get("ts") or now)))
        # 形状已在上方最小校验(nodes 为列表); 缓存 JSON 视为可信形状投影。
        return cast(VoiceGraphSnapshot, value), True, age

    def _store_snapshot(self, snapshot: VoiceGraphSnapshot) -> None:
        self.runtime.repository.set_cache(
            NAMESPACE_SNAPSHOT,
            SNAPSHOT_KEY,
            snapshot,
            expires_at=time.time() + SNAPSHOT_TTL_SECONDS,
        )

    # -------------------------------------------------------------- compute

    def _catalog_subjects(self) -> dict[int, dict[str, Any]]:
        payload, _generated_at = self.runtime.repository.load_status()
        subjects: dict[int, dict[str, Any]] = {}
        for item in (payload or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            subject = ((item.get("bangumi_tv") or {}).get("subject") or {})
            subject_id = _integer(subject.get("id"))
            if subject_id:
                subjects[subject_id] = item
        return subjects

    def _avatar_url(self, remote: str) -> str:
        if not remote:
            return ""
        local = self.runtime.images.cached_cover_url(remote, fetch_missing=False)
        if local and local.startswith(("/static/", "/api/v1/")):
            return str(local)
        # cached_cover_url 对未落盘的可信域名会原样透传远端地址; 图床直连
        # 不可靠, 这里投影为认证代理路由(与 images 域 bgm_proxied_url 同义)。
        return str(self.runtime.images.bgm_proxied_url(remote) or "")

    def _subject_title(self, item: dict[str, Any]) -> str:
        subject = ((item.get("bangumi_tv") or {}).get("subject") or {})
        return _text(subject.get("name_cn") or subject.get("name") or item.get("title"))

    def _compute_snapshot(self) -> VoiceGraphSnapshot:
        subjects = self._catalog_subjects()
        # sid -> 出演声优列表(保持角色行序, 稳定输出)
        subject_cast: dict[int, list[int]] = {}
        # pid -> 声优聚合信息
        works_by_person: dict[int, set[int]] = defaultdict(set)
        lead_by_person: dict[int, int] = defaultdict(int)
        actor_rows: dict[int, dict[str, Any]] = {}
        covered_subjects: list[int] = []

        for subject_id in subjects:
            entry = self.runtime.repository.get_cache_entry("bangumi_characters", str(subject_id))
            rows = entry.get("value") if isinstance(entry, dict) else None
            if not isinstance(rows, list):
                continue
            covered_subjects.append(subject_id)
            pids: list[int] = []
            for character in rows:
                if not isinstance(character, dict):
                    continue
                relation = _text(character.get("relation"), 60)
                for actor in character.get("actors") or []:
                    if not isinstance(actor, dict):
                        continue
                    person_id = _integer(actor.get("id"))
                    if not person_id:
                        continue
                    row = actor_rows.setdefault(
                        person_id,
                        {
                            "name": _text(actor.get("name_cn") or actor.get("name")),
                            "name_original": _text(actor.get("name")),
                            "images": actor.get("images"),
                        },
                    )
                    if relation in MAIN_ROLE_RELATIONS:
                        lead_by_person[person_id] += 1
                    if person_id not in pids:
                        pids.append(person_id)
                    works_by_person[person_id].add(subject_id)
            subject_cast[subject_id] = pids

        # 中文名优先级与 credits.cast 一致: 档案缓存 > 角色行自带中文名 > 原名。
        profiles = self.runtime.repository.cache_entries(
            "bangumi_person",
            [str(person_id) for person_id in actor_rows],
        )
        nodes: list[VoiceGraphNode] = []
        for person_id, row in actor_rows.items():
            profile = profiles.get(str(person_id))
            profile_value = profile.get("value") if isinstance(profile, dict) else None
            profile_dict = profile_value if isinstance(profile_value, dict) else {}
            name_cn = (
                _text(profile_dict.get("name_cn"))
                or _infobox_text(profile_dict, "简体中文名")
                or row["name"]
            )
            avatar_remote = _image(profile_dict.get("images")) or _image(row.get("images"))
            node: VoiceGraphNode = {
                "id": person_id,
                "name": name_cn or row["name_original"],
                "name_original": row["name_original"],
                "avatar": self._avatar_url(avatar_remote),
                "works": len(works_by_person[person_id]),
                "lead_roles": lead_by_person[person_id],
                # 代表作按首次出现序取前几部, 供 tooltip 快速展示。
                "top_works": list(works_by_person[person_id])[:NODE_TOP_WORKS],
            }
            nodes.append(node)
        nodes.sort(key=lambda node: (-node["works"], -node["lead_roles"], node["name"]))
        nodes = nodes[:DEFAULT_NODE_LIMIT]
        kept_ids = {node["id"] for node in nodes}

        weight_by_pair: dict[tuple[int, int], int] = defaultdict(int)
        subjects_by_pair: dict[tuple[int, int], list[int]] = defaultdict(list)
        for subject_id, pids in subject_cast.items():
            if len(pids) < 2:
                continue
            for a, b in combinations(sorted(pids), 2):
                weight_by_pair[(a, b)] += 1
                subjects_by_pair[(a, b)].append(subject_id)
        edges: list[VoiceGraphEdge] = []
        for (a, b), weight in weight_by_pair.items():
            if a not in kept_ids or b not in kept_ids:
                continue
            edge: VoiceGraphEdge = {
                "a": a,
                "b": b,
                "weight": weight,
                "subjects": subjects_by_pair[(a, b)][:MAX_EDGE_SUBJECT_REFS],
            }
            edges.append(edge)
        edges.sort(key=lambda edge: (-edge["weight"], edge["a"], edge["b"]))
        edges = edges[:MAX_EDGES]

        subjects_meta: dict[str, VoiceGraphSubject] = {}
        referenced: set[int] = set()
        for edge in edges:
            referenced.update(edge["subjects"])
        for node in nodes:
            referenced.update(node["top_works"])
        for subject_id in sorted(referenced):
            item = subjects.get(subject_id)
            if not item:
                continue
            subject = ((item.get("bangumi_tv") or {}).get("subject") or {})
            subjects_meta[str(subject_id)] = {
                "id": subject_id,
                "title": self._subject_title(item),
                "cover": self._avatar_url(_image(subject.get("images"))),
            }

        return {
            "state": "ready" if len(covered_subjects) >= MIN_READY_SUBJECTS else "warming",
            "generated_at": now_iso(),
            "subject_count": len(covered_subjects),
            "library_subjects": len(subjects),
            "nodes": nodes,
            "edges": edges,
            "subjects": subjects_meta,
        }

    # ------------------------------------------------------------- project

    def _project(
        self,
        snapshot: VoiceGraphSnapshot,
        limit: int,
        *,
        cache_hit: bool,
        age_seconds: int,
    ) -> dict[str, Any]:
        nodes = list(snapshot.get("nodes") or [])
        total = len(nodes)
        visible = nodes[:limit]
        kept_ids = {node["id"] for node in visible}
        edges = [
            edge
            for edge in snapshot.get("edges") or []
            if edge.get("a") in kept_ids and edge.get("b") in kept_ids
        ]
        referenced: set[int] = set()
        for edge in edges:
            referenced.update(edge.get("subjects") or [])
        for node in visible:
            referenced.update(node.get("top_works") or [])
        all_subjects = snapshot.get("subjects") or {}
        subjects_meta = {key: value for key, value in all_subjects.items() if int(key) in referenced}
        return {
            "ok": True,
            "state": snapshot.get("state") or "warming",
            "generated_at": snapshot.get("generated_at"),
            "subject_count": snapshot.get("subject_count") or 0,
            "library_subjects": snapshot.get("library_subjects") or 0,
            "total_nodes": total,
            "nodes": visible,
            "edges": edges,
            "subjects": subjects_meta,
            "cache": {"hit": cache_hit, "age_seconds": age_seconds},
        }
