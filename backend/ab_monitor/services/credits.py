from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections.abc import Callable
from typing import Any

from ..capabilities.credits import CreditsRuntime


def _images(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _image(value: Any) -> str:
    images = _images(value)
    return str(
        images.get("large")
        or images.get("common")
        or images.get("medium")
        or images.get("small")
        or images.get("grid")
        or ""
    )


def _text(value: Any, limit: int = 240) -> str:
    return str(value or "").strip()[:limit]


def _integer(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _number(value: Any, default: float = 0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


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


def _franchise_key(value: Any) -> str:
    text = unicodedata.normalize("NFKC", _text(value)).casefold().strip()
    if not text:
        return ""
    suffix = re.compile(
        r"(?:[\s:：_-]+)*(?:"
        r"act\.?\s*\d+(?:\.\d+)?|"
        r"(?:season\s*\d+|\d+(?:st|nd|rd|th)\s+season)|"
        r"(?:part|cour)\s*\d+|"
        r"第(?:\d+|[一二三四五六七八九十]+)(?:季|期|部|部分|クール)"
        r")\s*$",
        re.IGNORECASE,
    )
    previous = ""
    while text != previous:
        previous = text
        text = suffix.sub("", text).strip()
    return re.sub(r"[\W_]+", "", text)


def _is_auxiliary_video_title(value: Any) -> bool:
    text = unicodedata.normalize("NFKC", _text(value)).casefold()
    return bool(
        re.search(r"(?:^|[^\w])(?:mv|pv|cm)(?:$|[^\w])", text)
        or "music video" in text
        or "ノンクレジット" in text
    )


def _append_unique_roles(target: list[dict[str, Any]], roles: list[dict[str, Any]]) -> None:
    for role in roles:
        if not any(
            existing.get("id") == role.get("id") and existing.get("name") == role.get("name")
            for existing in target
        ):
            target.append(dict(role))


CORE_STAFF_RELATIONS = {
    "原作": 0,
    "导演": 1,
    "总导演": 2,
    "副导演": 3,
    "系列构成": 4,
    "脚本": 5,
    "分镜": 6,
    "演出": 7,
    "人物设定": 8,
    "总作画监督": 9,
    "美术监督": 10,
    "摄影监督": 11,
    "音响监督": 12,
    "音乐": 13,
    "CG 导演": 14,
    "3DCG 导演": 14,
}


def _staff_priority(value: Any) -> int | None:
    relation = re.sub(r"\s+", " ", _text(value, 80)).strip()
    if relation in CORE_STAFF_RELATIONS:
        return CORE_STAFF_RELATIONS[relation]
    if "分镜" in relation:
        return 15
    if relation.endswith("演出") and "主题歌" not in relation:
        return 16
    return None


def _staff_sort_priority(value: Any) -> int:
    priority = _staff_priority(value)
    return priority if priority is not None else 99


class BangumiCreditsService:
    CAST_TTL_SECONDS = 365 * 24 * 60 * 60
    STAFF_TTL_SECONDS = 365 * 24 * 60 * 60
    WORKS_TTL_SECONDS = 365 * 24 * 60 * 60
    ROLE_TTL_SECONDS = 365 * 24 * 60 * 60
    MISSING_SUBJECT_TTL_SECONDS = 30 * 24 * 60 * 60
    PRIORITY_QUEUE_TTL_SECONDS = 7 * 24 * 60 * 60
    PRIORITY_WARM_TTL_SECONDS = 365 * 24 * 60 * 60
    PRIORITY_QUEUE_LIMIT = 128
    PRIORITY_COVER_LIMIT = 12
    WORK_RESULTS_LIMIT = 256

    def __init__(self, runtime: CreditsRuntime):
        self.runtime = runtime
        self.capabilities = runtime.credits

    def _catalog_items(self) -> list[dict[str, Any]]:
        payload, _generated_at = self.runtime.repository.load_status()
        return [item for item in (payload or {}).get("items") or [] if isinstance(item, dict)]

    @staticmethod
    def _subject_id(item: dict[str, Any]) -> int:
        subject = ((item.get("bangumi_tv") or {}).get("subject") or {})
        try:
            return int(subject.get("id") or 0)
        except (TypeError, ValueError):
            return 0

    def _library_item(self, bangumi_id: int) -> dict[str, Any] | None:
        for item in self._catalog_items():
            if _integer(item.get("id")) == bangumi_id:
                return item
        # Local-media virtual ids (MEDIA_ID_OFFSET range) only exist in the
        # enriched snapshot, not the raw status items.
        resolver = self.capabilities.catalog_item
        if callable(resolver):
            try:
                virtual = resolver(bangumi_id)
            except Exception:  # pragma: no cover - defensive: snapshot rebuild failures
                virtual = None
            if isinstance(virtual, dict) and _integer(virtual.get("id")) == bangumi_id:
                return virtual
        return None

    def _local_subjects(self) -> dict[int, dict[str, Any]]:
        result: dict[int, dict[str, Any]] = {}
        for item in self._catalog_items():
            subject_id = self._subject_id(item)
            if subject_id:
                result[subject_id] = item
        return result

    def _local_image(self, remote: str, *, fetch: bool = False) -> str:
        if not remote:
            return ""
        return str(self.capabilities.covers.cached_cover_url(remote, fetch_missing=fetch) or remote)

    def _cached_actor(self, person_id: int) -> dict[str, Any] | None:
        for namespace, _key, entry in self.runtime.repository.iter_cache("bangumi_characters"):
            if namespace != "bangumi_characters":
                continue
            for character in entry.get("value") or []:
                if not isinstance(character, dict):
                    continue
                for actor in character.get("actors") or []:
                    if isinstance(actor, dict) and _integer(actor.get("id")) == person_id:
                        return actor
        return None

    def _cached_staff(self, person_id: int) -> dict[str, Any] | None:
        for namespace, _key, entry in self.runtime.repository.iter_cache("bangumi_subject_persons"):
            if namespace != "bangumi_subject_persons":
                continue
            for person in entry.get("value") or []:
                if isinstance(person, dict) and _integer(person.get("id")) == person_id:
                    return person
        return None

    def _cached_profile(self, person_id: int) -> dict[str, Any]:
        entry = self.runtime.repository.get_cache_entry("bangumi_person", str(person_id))
        value = entry.get("value") if entry else None
        return value if isinstance(value, dict) else {}

    def queue_people(self, people: list[dict[str, Any]], *, voice_actor: bool) -> int:
        queued_entries = {
            key: entry
            for namespace, key, entry in self.runtime.repository.iter_cache("bangumi_credits_priority")
            if namespace == "bangumi_credits_priority"
        }
        added = 0
        for person in people:
            person_id = _integer(person.get("id"))
            if not person_id:
                continue
            key = str(person_id)
            warmed = self.runtime.repository.get_cache_entry("bangumi_credits_warmed", key)
            warmed_raw = warmed.get("value") if isinstance(warmed, dict) else None
            warmed_value: dict[str, Any] = warmed_raw if isinstance(warmed_raw, dict) else {}
            if (
                warmed
                and time.time() - float(warmed.get("ts") or 0) <= self.PRIORITY_WARM_TTL_SECONDS
                and (not voice_actor or warmed_value.get("voice_actor"))
            ):
                continue
            queued_entry = queued_entries.get(key)
            current = queued_entry.get("value") if isinstance(queued_entry, dict) else {}
            if not isinstance(current, dict):
                current = {}
            if key not in queued_entries and len(queued_entries) >= self.PRIORITY_QUEUE_LIMIT:
                continue
            value = {
                "person_id": person_id,
                "voice_actor": bool(voice_actor or current.get("voice_actor")),
                "cover_cursor": _integer(current.get("cover_cursor"), -1),
                "queued_at": float(current.get("queued_at") or time.time()),
            }
            self.runtime.repository.set_cache(
                "bangumi_credits_priority",
                key,
                value,
                expires_at=time.time() + self.PRIORITY_QUEUE_TTL_SECONDS,
            )
            queued_entries[key] = {"value": value}
            added += 1
        return added

    def has_priority_prefetch(self) -> bool:
        now = time.time()
        return any(
            namespace == "bangumi_credits_priority"
            and float(entry.get("expires_at") or now + 1) > now
            for namespace, _key, entry in self.runtime.repository.iter_cache("bangumi_credits_priority")
        )

    def cast(self, bangumi_id: int, *, fetch: bool = True) -> dict[str, Any]:
        item = self._library_item(bangumi_id)
        if not item:
            raise FileNotFoundError("番剧不存在")
        subject_id = self._subject_id(item)
        if not subject_id:
            return {"ok": True, "state": "unmatched", "subject_id": None, "items": []}
        entry = self.runtime.repository.get_cache_entry("bangumi_characters", str(subject_id))
        cached = bool(entry and isinstance(entry.get("value"), list))
        characters: list[dict[str, Any]] = []
        if cached and entry is not None:
            characters = [row for row in entry.get("value") or [] if isinstance(row, dict)]
        elif fetch:
            characters = self.capabilities.bangumi.characters(subject_id)
        grouped: dict[int, dict[str, Any]] = {}
        for character in characters or []:
            if not isinstance(character, dict):
                continue
            role_name = _text(character.get("name_cn") or character.get("name"))
            relation = _text(character.get("relation"), 60)
            for actor in character.get("actors") or []:
                if not isinstance(actor, dict):
                    continue
                person_id = _integer(actor.get("id"))
                if not person_id:
                    continue
                profile = self._cached_profile(person_id)
                profile_name_cn = _text(profile.get("name_cn")) or _infobox_text(profile, "简体中文名")
                row = grouped.setdefault(
                    person_id,
                    {
                        "id": person_id,
                        "name": _text(profile_name_cn or actor.get("name_cn") or actor.get("name")),
                        "name_original": _text(actor.get("name")),
                        "avatar": self._local_image(_image(profile.get("images")) or _image(actor.get("images"))),
                        "roles": [],
                        "_main": False,
                    },
                )
                if role_name and not any(role.get("name") == role_name for role in row["roles"]):
                    row["roles"].append(
                        {
                            "id": _integer(character.get("id")),
                            "name": role_name,
                            "relation": relation,
                            "avatar": self._local_image(_image(character.get("images"))),
                        }
                    )
                if relation in {"主角", "main", "Main"}:
                    row["_main"] = True
        rows = sorted(
            grouped.values(),
            key=lambda row: (not bool(row["_main"]), not bool(row["avatar"]), row["name"]),
        )
        for row in rows:
            row.pop("_main", None)
        self.queue_people(rows, voice_actor=True)
        age = max(0, time.time() - float(entry.get("ts") or 0)) if entry else 0
        return {
            "ok": True,
            "state": "ready" if cached or characters else "warming",
            "subject_id": subject_id,
            "cache": {"hit": cached, "age_seconds": int(age)},
            "items": rows[:48],
        }

    def staff(self, bangumi_id: int, *, fetch: bool = True) -> dict[str, Any]:
        item = self._library_item(bangumi_id)
        if not item:
            raise FileNotFoundError("番剧不存在")
        subject_id = self._subject_id(item)
        if not subject_id:
            return {"ok": True, "state": "unmatched", "subject_id": None, "items": []}
        entry = self.runtime.repository.get_cache_entry("bangumi_subject_persons", str(subject_id))
        cached = bool(entry and isinstance(entry.get("value"), list))
        persons: list[dict[str, Any]] = []
        if cached and entry is not None:
            persons = [row for row in entry.get("value") or [] if isinstance(row, dict)]
        elif fetch:
            persons = self.capabilities.bangumi.subject_persons(subject_id)
        grouped: dict[int, dict[str, Any]] = {}
        for person in persons:
            if _integer(person.get("type"), 1) != 1:
                continue
            priority = _staff_priority(person.get("relation"))
            person_id = _integer(person.get("id"))
            if priority is None or not person_id:
                continue
            profile = self._cached_profile(person_id)
            profile_name_cn = _text(profile.get("name_cn")) or _infobox_text(profile, "简体中文名")
            row = grouped.setdefault(
                person_id,
                {
                    "id": person_id,
                    "name": _text(profile_name_cn or person.get("name_cn") or person.get("name")),
                    "name_original": _text(person.get("name")),
                    "avatar": self._local_image(_image(profile.get("images")) or _image(person.get("images"))),
                    "credits": [],
                    "_priority": priority,
                },
            )
            row["_priority"] = min(_integer(row.get("_priority"), priority), priority)
            relation = _text(person.get("relation"), 80)
            episodes = _text(person.get("eps"), 120)
            if relation and not any(
                credit.get("relation") == relation and credit.get("episodes") == episodes
                for credit in row["credits"]
            ):
                row["credits"].append({"relation": relation, "episodes": episodes})
        rows = sorted(
            grouped.values(),
            key=lambda row: (
                _integer(row.get("_priority"), 99),
                not bool(row.get("avatar")),
                row.get("name") or "",
            ),
        )
        for row in rows:
            row.pop("_priority", None)
            row["credits"].sort(key=lambda credit: _staff_sort_priority(credit.get("relation")))
        self.queue_people(rows, voice_actor=False)
        age = max(0, time.time() - float(entry.get("ts") or 0)) if entry else 0
        return {
            "ok": True,
            "state": "ready" if cached or persons else "warming",
            "subject_id": subject_id,
            "cache": {"hit": cached, "age_seconds": int(age)},
            "items": rows[:32],
        }

    def person_works(self, person_id: int, *, fetch: bool = True) -> dict[str, Any]:
        if person_id <= 0:
            raise ValueError("人物 ID 无效")
        actor = self._cached_actor(person_id)
        staff_stub = self._cached_staff(person_id)
        person_stub = actor or staff_stub
        person_entry = self.runtime.repository.get_cache_entry("bangumi_person", str(person_id))
        works_entry = self.runtime.repository.get_cache_entry("bangumi_person_subjects", str(person_id))
        characters_entry = self.runtime.repository.get_cache_entry("bangumi_person_characters", str(person_id))
        person = person_entry.get("value") if person_entry and isinstance(person_entry.get("value"), dict) else None
        if person is None and fetch:
            try:
                person = self.capabilities.bangumi.person(person_id)
            except Exception:
                if person_stub is None:
                    raise
        person = person or person_stub
        works = works_entry.get("value") if works_entry and isinstance(works_entry.get("value"), list) else None
        if works is None and fetch:
            works = self.capabilities.bangumi.person_subjects(person_id)
        works = works or []
        characters = (
            characters_entry.get("value")
            if characters_entry and isinstance(characters_entry.get("value"), list)
            else None
        )
        if characters is None and fetch:
            try:
                characters = self.capabilities.bangumi.person_characters(person_id)
            except Exception:
                # Staff members commonly have no voice-role relation. Their work
                # credits remain useful even if this optional endpoint rejects them.
                characters = []
        characters = characters or []
        roles_by_subject: dict[int, list[dict[str, Any]]] = {}
        subject_titles: dict[int, tuple[str, str]] = {}
        roles_by_franchise: dict[str, list[dict[str, Any]]] = {}
        for character in characters:
            if not isinstance(character, dict) or _integer(character.get("subject_type")) != 2:
                continue
            subject_id = _integer(character.get("subject_id"))
            role_id = _integer(character.get("id"))
            role_name = _text(character.get("name_cn") or character.get("name"))
            if not subject_id or not role_name:
                continue
            subject_name = _text(character.get("subject_name"))
            subject_name_cn = _text(character.get("subject_name_cn"))
            subject_titles.setdefault(subject_id, (subject_name, subject_name_cn))
            roles = roles_by_subject.setdefault(subject_id, [])
            role = {
                "id": role_id,
                "name": role_name,
                "staff": _text(character.get("staff"), 80),
            }
            _append_unique_roles(roles, [role])
            for title in (subject_name, subject_name_cn):
                key = _franchise_key(title)
                if len(key) >= 4:
                    _append_unique_roles(roles_by_franchise.setdefault(key, []), [role])
        local = self._local_subjects()
        normalized_by_subject: dict[int, dict[str, Any]] = {}
        for work in works:
            if not isinstance(work, dict) or _integer(work.get("type")) != 2:
                continue
            subject_id = _integer(work.get("id"))
            if not subject_id:
                continue
            work_name = _text(work.get("name"))
            work_name_cn = _text(work.get("name_cn"))
            if _is_auxiliary_video_title(work_name) or _is_auxiliary_video_title(work_name_cn):
                continue
            roles = list(roles_by_subject.get(subject_id, []))
            if not roles:
                for title in (work_name, work_name_cn):
                    key = _franchise_key(title)
                    if len(key) >= 4:
                        _append_unique_roles(roles, roles_by_franchise.get(key, []))
            local_item = local.get(subject_id)
            local_subject = ((local_item or {}).get("bangumi_tv") or {}).get("subject") or {}
            rating = local_subject.get("rating") or {}
            title = work_name_cn or work_name
            staff = _text(work.get("staff"), 120)
            if not roles and not staff:
                continue
            participation = _text(work.get("eps"), 120)
            existing = normalized_by_subject.get(subject_id)
            if existing:
                if staff and staff not in existing["staff"].split(" / "):
                    existing["staff"] = " / ".join(filter(None, (existing["staff"], staff)))
                if participation and participation not in existing["participation"].split(" / "):
                    existing["participation"] = " / ".join(filter(None, (existing["participation"], participation)))
                continue
            normalized_by_subject[subject_id] = {
                "subject_id": subject_id,
                "title": title,
                "name_original": _text(work.get("name")),
                "cover": self._local_image(_image(work.get("images")) or _text(work.get("image"), 2048)),
                "staff": staff,
                "participation": participation,
                # Kept for clients that consumed the first version of this endpoint.
                # Bangumi's `eps` field is a relation label such as "OP", not a count.
                "episode_count": 0,
                "rating": _number(rating.get("score")),
                "rating_total": _integer(rating.get("total")),
                "local_bangumi_id": _integer(local_item.get("id")) if local_item else None,
                "roles": roles,
            }
        for subject_id, roles in roles_by_subject.items():
            if subject_id in normalized_by_subject:
                continue
            subject_name, subject_name_cn = subject_titles.get(subject_id, ("", ""))
            if _is_auxiliary_video_title(subject_name) or _is_auxiliary_video_title(subject_name_cn):
                continue
            local_item = local.get(subject_id)
            local_subject = ((local_item or {}).get("bangumi_tv") or {}).get("subject") or {}
            cached_entry = self.runtime.repository.get_cache_entry("subjects", str(subject_id))
            cached_subject = (
                cached_entry.get("value")
                if cached_entry and isinstance(cached_entry.get("value"), dict)
                else {}
            )
            remote_subject = local_subject or cached_subject
            if not isinstance(remote_subject, dict):
                remote_subject = {}
            rating = remote_subject.get("rating") or {}
            normalized_by_subject[subject_id] = {
                "subject_id": subject_id,
                "title": subject_name_cn or subject_name or f"Bangumi #{subject_id}",
                "name_original": subject_name,
                "cover": self._local_image(_image(remote_subject.get("images"))),
                "staff": "",
                "participation": "",
                "episode_count": 0,
                "rating": _number(rating.get("score")),
                "rating_total": _integer(rating.get("total")),
                "local_bangumi_id": _integer(local_item.get("id")) if local_item else None,
                "roles": roles,
            }
        normalized = list(normalized_by_subject.values())
        normalized.sort(
            key=lambda work: (
                work["local_bangumi_id"] is None,
                -(work["rating_total"] or 0),
                -(work["rating"] or 0),
                -work["subject_id"],
            )
        )
        profile = person if isinstance(person, dict) else {}
        avatar_remote = _image(profile.get("images"))
        name_original = _text(profile.get("name"))
        name_cn = _text(profile.get("name_cn")) or _infobox_text(profile, "简体中文名")
        return {
            "ok": True,
            "state": "ready" if works_entry or works else "warming",
            "person": {
                "id": person_id,
                "name": name_original or name_cn or f"人物 {person_id}",
                "name_cn": name_cn if name_cn != name_original else "",
                "name_original": name_original,
                "summary": _text(profile.get("summary"), 1200),
                "avatar": self._local_image(avatar_remote),
                "bangumi_url": f"https://bangumi.tv/person/{person_id}",
                "kind": "voice_actor" if actor else "staff",
            },
            "items": normalized[: self.WORK_RESULTS_LIMIT],
        }

    def _fetch_skip_on_404(self, fetch: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[bool, Any]:
        """执行一次远端拉取。返回 (ok, value): 条目/人物已在 bgm.tv 删除时
        404 不可重试, 返回 (False, None) 由调用方推进游标跳过——游标推进
        都在调用成功之后, 一个死 id 会把轮转永久卡死。其他异常原样抛出
        (可重试错误留待下轮; InterruptedError 无 code, 同样原样抛出)。"""
        try:
            return True, fetch(*args, **kwargs)
        except Exception as exc:
            if int(getattr(exc, "code", 0) or 0) != 404:
                raise
            return False, None

    def prefetch_one(self, *, stop: threading.Event | None = None) -> bool:
        if self._prefetch_priority_one():
            return True
        items = [item for item in self._catalog_items() if self._subject_id(item)]
        if not items:
            return False
        now = time.time()
        subject_keys = [str(self._subject_id(item)) for item in items]
        # Bulk-load the long-lived credit caches once: per-key reads at this scale
        # (thousands of people x roles) pegged the worker CPU on every scan.
        character_entries = self.runtime.repository.cache_entries("bangumi_characters", subject_keys)
        staff_entries = self.runtime.repository.cache_entries("bangumi_subject_persons", subject_keys)
        cursor = _integer(self.runtime.repository.get_meta("credits_subject_cursor", "0"))
        for offset in range(len(items)):
            if stop is not None and stop.is_set():
                raise InterruptedError()
            index = (cursor + offset) % len(items)
            subject_id = self._subject_id(items[index])
            entry = character_entries.get(str(subject_id))
            if not entry or now - float(entry.get("ts") or 0) > self.CAST_TTL_SECONDS:
                ok, characters = self._fetch_skip_on_404(
                    self.capabilities.bangumi.characters, subject_id, force_refresh=bool(entry)
                )
                self.runtime.repository.set_meta("credits_subject_cursor", str((index + 1) % len(items)))
                if not ok:
                    continue
                for character in characters:
                    for actor in character.get("actors") or [] if isinstance(character, dict) else []:
                        remote = _image(actor.get("images")) if isinstance(actor, dict) else ""
                        if remote:
                            self.capabilities.covers.prefetch_cover(remote)
                            return True
                return True
            staff_entry = staff_entries.get(str(subject_id))
            if not staff_entry or now - float(staff_entry.get("ts") or 0) > self.STAFF_TTL_SECONDS:
                ok, persons = self._fetch_skip_on_404(
                    self.capabilities.bangumi.subject_persons, subject_id, force_refresh=bool(staff_entry)
                )
                self.runtime.repository.set_meta("credits_subject_cursor", str((index + 1) % len(items)))
                if not ok:
                    continue
                for person in persons:
                    if not isinstance(person, dict) or _staff_priority(person.get("relation")) is None:
                        continue
                    remote = _image(person.get("images"))
                    if remote:
                        self.capabilities.covers.prefetch_cover(remote)
                        return True
                return True
        people: list[dict[str, Any]] = []
        voice_actor_ids: set[int] = set()
        for subject_key in subject_keys:
            entry = character_entries.get(subject_key)
            for character in (entry or {}).get("value") or []:
                if isinstance(character, dict):
                    for actor in character.get("actors") or []:
                        if not isinstance(actor, dict):
                            continue
                        people.append(actor)
                        person_id = _integer(actor.get("id"))
                        if person_id:
                            voice_actor_ids.add(person_id)
            staff_entry = staff_entries.get(subject_key)
            people.extend(
                person
                for person in (staff_entry or {}).get("value") or []
                if isinstance(person, dict) and _staff_priority(person.get("relation")) is not None
            )
        unique: dict[int, dict[str, Any]] = {}
        for person in people:
            person_id = _integer(person.get("id"))
            if person_id:
                unique[person_id] = person
        person_ids = sorted(unique)
        if not person_ids:
            return False
        person_keys = [str(person_id) for person_id in person_ids]
        profile_entries = self.runtime.repository.cache_entries("bangumi_person", person_keys)
        works_entries = self.runtime.repository.cache_entries("bangumi_person_subjects", person_keys)
        roles_entries = self.runtime.repository.cache_entries("bangumi_person_characters", person_keys)
        candidate_keys: set[str] = set()
        for candidate_entry in roles_entries.values():
            for character in (candidate_entry or {}).get("value") or []:
                if not isinstance(character, dict) or _integer(character.get("subject_type")) != 2:
                    continue
                related = _integer(character.get("subject_id"))
                if related and not _is_auxiliary_video_title(character.get("subject_name")):
                    candidate_keys.add(str(related))
        known_subjects = self.runtime.repository.cached_keys("subjects", sorted(candidate_keys))
        missing_entries = self.runtime.repository.cache_entries(
            "bangumi_missing_subject",
            sorted(candidate_keys - known_subjects),
        )
        person_cursor = _integer(self.runtime.repository.get_meta("credits_person_cursor", "0"))
        for offset in range(len(person_ids)):
            if stop is not None and stop.is_set():
                raise InterruptedError()
            index = (person_cursor + offset) % len(person_ids)
            person_id = person_ids[index]
            person_key = str(person_id)
            profile_entry = profile_entries.get(person_key)
            works_entry = works_entries.get(person_key)
            roles_entry = roles_entries.get(person_key)
            if not profile_entry or now - float(profile_entry.get("ts") or 0) > self.WORKS_TTL_SECONDS:
                ok, profile = self._fetch_skip_on_404(
                    self.capabilities.bangumi.person, person_id, force_refresh=bool(profile_entry)
                )
                if not ok:
                    self.runtime.repository.set_meta("credits_person_cursor", str((index + 1) % len(person_ids)))
                    continue
                self.runtime.repository.set_meta("credits_person_cursor", str(index))
                remote = _image((profile or {}).get("images")) if isinstance(profile, dict) else ""
                if remote:
                    self.capabilities.covers.prefetch_cover(remote)
                return True
            if not works_entry or now - float(works_entry.get("ts") or 0) > self.WORKS_TTL_SECONDS:
                ok, _works = self._fetch_skip_on_404(
                    self.capabilities.bangumi.person_subjects, person_id, force_refresh=bool(works_entry)
                )
                if not ok:
                    self.runtime.repository.set_meta("credits_person_cursor", str((index + 1) % len(person_ids)))
                    continue
                self.runtime.repository.set_meta("credits_person_cursor", str(index))
                remote = _image(unique[person_id].get("images"))
                if remote:
                    self.capabilities.covers.prefetch_cover(remote)
                return True
            if person_id in voice_actor_ids and (
                not roles_entry or now - float(roles_entry.get("ts") or 0) > self.ROLE_TTL_SECONDS
            ):
                # 角色表缺失可容忍: 404 也照常推进游标, 不让死 id 卡轮转。
                _ok, _roles = self._fetch_skip_on_404(
                    self.capabilities.bangumi.person_characters, person_id, force_refresh=bool(roles_entry)
                )
                self.runtime.repository.set_meta("credits_person_cursor", str((index + 1) % len(person_ids)))
                return True
            for character in (roles_entry or {}).get("value") or []:
                if (
                    not isinstance(character, dict)
                    or _integer(character.get("subject_type")) != 2
                    or _is_auxiliary_video_title(character.get("subject_name"))
                ):
                    continue
                subject_id = _integer(character.get("subject_id"))
                subject_key = str(subject_id)
                if not subject_id or subject_key in known_subjects:
                    continue
                missing_entry = missing_entries.get(subject_key)
                if missing_entry and now - float(missing_entry.get("ts") or 0) < self.MISSING_SUBJECT_TTL_SECONDS:
                    self.runtime.repository.set_meta("credits_person_cursor", str((index + 1) % len(person_ids)))
                    continue
                try:
                    subject = self.capabilities.bangumi.subject(subject_id)
                except Exception as exc:
                    if int(getattr(exc, "code", 0) or 0) != 404:
                        raise
                    self.runtime.repository.set_cache(
                        "bangumi_missing_subject",
                        str(subject_id),
                        {"status": 404, "checked_at": now},
                        expires_at=now + self.MISSING_SUBJECT_TTL_SECONDS,
                    )
                    self.runtime.repository.set_meta("credits_person_cursor", str((index + 1) % len(person_ids)))
                    return True
                self.runtime.repository.set_meta("credits_person_cursor", str((index + 1) % len(person_ids)))
                remote = _image((subject or {}).get("images")) if isinstance(subject, dict) else ""
                if remote:
                    self.capabilities.covers.prefetch_cover(remote)
                return True
        return False

    def _prefetch_priority_one(self) -> bool:
        now = time.time()
        queued = sorted(
            (
                (key, entry)
                for namespace, key, entry in self.runtime.repository.iter_cache("bangumi_credits_priority")
                if namespace == "bangumi_credits_priority"
                and float(entry.get("expires_at") or now + 1) > now
                and isinstance(entry.get("value"), dict)
            ),
            key=lambda item: float(item[1]["value"].get("queued_at") or 0),
        )
        if not queued:
            return False
        key, entry = queued[0]
        value = dict(entry["value"])
        person_id = _integer(value.get("person_id") or key)
        if not person_id:
            self.runtime.repository.delete_cache_entry("bangumi_credits_priority", key)
            return True
        profile_entry = self.runtime.repository.get_cache_entry("bangumi_person", key)
        works_entry = self.runtime.repository.get_cache_entry("bangumi_person_subjects", key)
        roles_entry = self.runtime.repository.get_cache_entry("bangumi_person_characters", key)
        if not profile_entry or now - float(profile_entry.get("ts") or 0) > self.WORKS_TTL_SECONDS:
            ok, _profile = self._fetch_skip_on_404(
                self.capabilities.bangumi.person, person_id, force_refresh=bool(profile_entry)
            )
            if not ok:
                # 人物已删除: 清掉优先队列, 否则死 id 永远占住队首。
                self.runtime.repository.delete_cache_entry("bangumi_credits_priority", key)
            return True
        if not works_entry or now - float(works_entry.get("ts") or 0) > self.WORKS_TTL_SECONDS:
            ok, _works = self._fetch_skip_on_404(
                self.capabilities.bangumi.person_subjects, person_id, force_refresh=bool(works_entry)
            )
            if not ok:
                self.runtime.repository.delete_cache_entry("bangumi_credits_priority", key)
            return True
        if value.get("voice_actor") and (
            not roles_entry or now - float(roles_entry.get("ts") or 0) > self.ROLE_TTL_SECONDS
        ):
            _ok, _roles = self._fetch_skip_on_404(
                self.capabilities.bangumi.person_characters, person_id, force_refresh=bool(roles_entry)
            )
            return True

        profile_value = profile_entry.get("value") if isinstance(profile_entry, dict) else None
        works_value = works_entry.get("value") if isinstance(works_entry, dict) else None
        profile = profile_value if isinstance(profile_value, dict) else {}
        works = works_value if isinstance(works_value, list) else []
        remotes = [_image(profile.get("images"))]
        remotes.extend(
            _image(work.get("images")) or _text(work.get("image"), 2048)
            for work in works[: self.PRIORITY_COVER_LIMIT]
            if isinstance(work, dict) and _integer(work.get("type")) == 2
        )
        remotes = [remote for remote in remotes if remote]
        cursor = max(0, _integer(value.get("cover_cursor"), -1) + 1)
        if cursor < len(remotes):
            self.capabilities.covers.prefetch_cover(remotes[cursor])
            value["cover_cursor"] = cursor
            self.runtime.repository.set_cache(
                "bangumi_credits_priority",
                key,
                value,
                expires_at=now + self.PRIORITY_QUEUE_TTL_SECONDS,
            )
            return True
        self.runtime.repository.set_cache(
            "bangumi_credits_warmed",
            key,
            {"voice_actor": bool(value.get("voice_actor")), "completed_at": now},
            expires_at=now + self.PRIORITY_WARM_TTL_SECONDS,
        )
        self.runtime.repository.delete_cache_entry("bangumi_credits_priority", key)
        return True
