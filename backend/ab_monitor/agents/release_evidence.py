"""Keep short-lived source provenance private to a completed owner/thread turn."""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import PurePosixPath
from typing import Any

from ..rules import movie_release as film
from ..rules.video_extras import video_extra
from .download_target import DownloadTarget, web_title
from .release_selection import classify_release
from .season_markers import season_numbers

_NAMESPACE = "agent_download_evidence_v1"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class SourceLedger(set[str]):
    """Only fresh URLs enter the general action whitelist. Prior URLs work for scoped downloads only."""

    def __init__(self, repository: Any, previous: dict[str, Any] | None, user: str, thread: str):
        super().__init__()
        self.accepted_items: set[int] = set()
        self.failed_pages: set[str] = set()
        self.old: dict[str, float] = {}
        self.page_titles: dict[str, set[str]] = {}
        self.subjects: set[int] = set()
        if (
            previous
            and user
            and thread
            and previous.get("owner_id") == user
            and previous.get("thread_id") == thread
            and previous.get("status") == "completed"
        ):
            entry = repository.get_cache_entry(_NAMESPACE, previous["id"]) or {}
            now = time.time()
            self.old = {k: v for k, v in (entry.get("value") or {}).items() if v > now}

    def save(self, repository: Any, run: str) -> None:
        until = time.time() + 1800
        keys = dict(self.old)
        keys.update({digest(url): until for url in sorted(self) if url.startswith(("magnet:", "https://", "http://"))})
        keys.update({f"id:{i}": until for i in self.subjects})
        if keys:
            repository.set_cache(
                _NAMESPACE, run, dict(sorted(keys.items(), key=lambda pair: pair[1])[-512:]), expires_at=until
            )

    def valid(self, key: str) -> bool:
        return self.old.get(key, 0) > time.time()


def record_movie_page(context: Any, magnets: list[str], links: list[tuple[str, str]], title: str) -> None:
    """Bind a unique bare magnet to its release page only for this tool turn."""
    seen = context.seen_urls
    if not isinstance(seen, SourceLedger) or len(magnets) != 1:
        return
    url = magnets[0]
    anchors = [text for href, text in links if href == url]
    if not anchors or web_title(url) or not film.movie(title) or len(film.ordinals(title)) != 1:
        return
    if not re.search(r"(?i)BDRip|Blu[ -]?ray|WEB[ .-]?DL|(?:720|1080|2160)[pi]", title):
        return
    labels = seen.page_titles.setdefault(url, set())
    labels.add(title)
    if any(film.movie(text) and not film.matches(title, text) for text in anchors):
        labels.add("")


def witnessed(context: Any, url: str) -> bool:
    seen = context.seen_urls
    return bool((seen and url in seen) or (isinstance(seen, SourceLedger) and seen.valid(digest(url))))


def previously_seen(context: Any, subject: int) -> bool:
    seen = context.seen_urls
    return isinstance(seen, SourceLedger) and seen.valid(f"id:{subject}")


def candidate(context: Any, url: str, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    from .builtin_tools import _valid_agent_download_url

    if not url:
        return None
    row = next((r for r in rows if r.get("url") == url), None)
    if row is not None:
        return row
    if not witnessed(context, url) or not _valid_agent_download_url(url):
        return None
    label = web_title(url)
    if not label and isinstance(context.seen_urls, SourceLedger):
        titles = context.seen_urls.page_titles.get(url, set())
        if len(titles) == 1:
            label = next(iter(titles))
    return {
        "url": url,
        "release_title": label,
        "label": "本轮工具返回的来源" if url in context.seen_urls else "同一会话近期核实的来源",
        "kind": "magnet" if url.lower().startswith("magnet:") else "torrent",
    }


def evidence_title(source: dict[str, Any]) -> str:
    return str(source.get("release_title") or source.get("label") or source.get("title") or "")


def needs_manifest(target: DownloadTarget, label: str) -> bool:
    info = classify_release(label, total=target.total)
    return bool(
        target.episode is None
        and (target.whole or (target.total or 0) > 1)
        and not info["is_full_season"]
        and info["scope"] != "episode"
    )


def eligible(target: DownloadTarget, row: dict[str, Any], aliases: tuple[str, ...] = ()) -> bool:
    label = evidence_title(row)
    if not needs_manifest(target, label):
        return target.accepts(label, aliases=aliases)
    if row.get("kind") != "torrent" or not target.total:
        return False
    info = classify_release(label, total=target.total)
    if info["episode_span"] or season_numbers(label) - {target.season}:
        return False
    return target.identity(label, aliases) or bool(re.fullmatch(r"(?:[a-f0-9]{32,64}|\d+)", label, re.I))


def prove_coverage(target: DownloadTarget, entries: list[dict[str, Any]]) -> bool:
    """An ambiguous pack needs independent file-level identity and exact episode coverage."""
    if not target.total or not 1 <= target.total <= 9999:
        return False
    numbers: set[int] = set()
    for entry in entries:
        path = PurePosixPath(entry["path"])
        if path.suffix.lower() not in {".mkv", ".mp4", ".avi", ".ts", ".webm", ".m4v", ".m2ts"} or video_extra(
            path.name
        ):
            continue
        if not target.identity(str(path)) or int(entry.get("size", 0)) <= 0:
            return False
        number = classify_release(path.stem)["episode"]
        if re.fullmatch(r"\d{1,3}", path.stem):
            number = int(path.stem)
        if not number or int(number) != number or int(number) in numbers:
            return False
        numbers.add(int(number))
    return numbers == set(range(1, target.total + 1))


def checked(rows: list[dict[str, Any]], target: DownloadTarget) -> list[str]:
    return list(
        dict.fromkeys(
            digest(str(row["url"])) for row in rows if row.get("url") and target.identity(evidence_title(row))
        )
    )[:12]


def rejection(row: dict[str, Any], target: DownloadTarget) -> dict[str, Any]:
    from ..rules.movie_release import movie

    if movie(target.title):
        return {
            "ok": False,
            "error": "缺少可核验的剧场版片名或片号不符。请换用含完整标题和对应片号的发布，不能将片号当作季集。",
            "correction_hint": True,
        }
    detail = "所选来源与作品、季度或集数范围不匹配"
    if target.identity(evidence_title(row)):
        detail += "。请查询 Bangumi 总集数，并选择含可核对文件清单的 .torrent；仅凭磁力标题不能证明全集"
    return {"ok": False, "error": detail, "correction_hint": True, "checked_sources": checked([row], target)}


def resource_lookup(service: Any, query: str) -> list[dict[str, Any]]:
    """Retry an empty over-specified search without encoding/group requirements."""
    rows = service.web_resource_search(query) or []
    if rows:
        return rows
    clean = re.sub(r"(?i)(?<![a-z0-9])(?:[0-9]{3,4}p|[248]k|bd[- ]?rip|web[- ]?dl|hevc|avc|x26[45])\b", " ", query)
    clean = re.sub(r"\s+", " ", clean).strip()
    if not film.ordinals(clean):
        clean = re.sub(r"(?:剧场版|劇場版)$", "", clean).strip()
    if clean != query and len(clean) >= 4:
        return service.web_resource_search(clean) or []
    return []


def search(service: Any, target: DownloadTarget, url: str) -> list[dict[str, Any]]:
    from .download_target import merge_sites

    sites: list[list[dict[str, Any]]] = []
    error = None
    for name in list(dict.fromkeys([target.title, *target.aliases]))[:4]:
        try:
            rows = service.web_resource_search(name)
        except InterruptedError:
            raise
        except Exception as exc:
            error = exc
            continue
        rows = [row for row in rows or [] if isinstance(row, dict) and row.get("url")]
        sites.append(rows)
        if url and any(row.get("url") == url for row in rows):
            break
        if not url and any(eligible(target, r) and classify_release(evidence_title(r))["has_zh_sub"] for r in rows):
            break
    if not sites and error:
        raise error
    return merge_sites(sites)


def _harvest_web_urls(result: dict[str, Any]) -> list[str]:
    """Collect every URL a web tool actually returned (search hits, page links,
    magnets, torrent files) into the proposal whitelist."""
    urls: list[str] = []
    for key in ("results", "torrents", "links"):
        rows = result.get(key)
        for row in rows or []:
            if isinstance(row, dict) and row.get("url"):
                urls.append(str(row["url"]))
    for magnet in result.get("magnets") or []:
        if isinstance(magnet, str):
            urls.append(magnet)
    page_url = result.get("url")
    if isinstance(page_url, str) and page_url:
        urls.append(page_url)
    return urls
