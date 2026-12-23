"""Read work-level provider hints from local NFO sidecars."""
from __future__ import annotations

import hashlib
import heapq
import os
import re
import stat
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

_MAX_BYTES = 1_048_576
_MAX_FILES = 8
_CANONICAL = {"tvshow.nfo", "movie.nfo"}
_TAG_PROVIDERS = {
    "bangumiid": "bangumi",
    "bangumitvid": "bangumi",
    "bgmid": "bangumi",
    "tmdbid": "tmdb",
    "themoviedbid": "tmdb",
    "imdbid": "imdb",
    "id": "imdb",
}
_PROVIDERS = {
    "bangumi": ("bangumi_subject_id", r"[0-9]{1,9}"),
    "tmdb": ("tmdb_id", r"[0-9]{1,10}"),
    "imdb": ("imdb_id", r"tt[0-9]{5,12}"),
}


_EXPORT_MARKER = "\n<!-- AniPlayer generated SHA-256: "


def _export_signature(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest() + " -->\n"


def mark_nfo_export(text: str) -> bytes:
    return (text + _EXPORT_MARKER + _export_signature(text)).encode()


def _is_unchanged_export(text: str) -> bool:
    # A trailing XML comment stays portable when the file is copied without
    # its receipt. The digest becomes invalid when someone edits the NFO.
    normalized = text.replace("\r\n", "\n")
    payload, separator, signature = normalized.rpartition(_EXPORT_MARKER)
    return bool(separator) and signature == _export_signature(payload)


class _NoDTD(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ValueError("NFO document types are not supported")


def _read_regular_nfo(path: Path) -> str:
    source = path.lstat()
    if not stat.S_ISREG(source.st_mode) or source.st_size > _MAX_BYTES:
        return ""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as handle:
        current = os.fstat(handle.fileno())
        if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino) != (source.st_dev, source.st_ino):
            return ""
        data = handle.read(_MAX_BYTES + 1)
    return data.decode("utf-8-sig") if len(data) <= _MAX_BYTES else ""


def _tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1].lower()


def _url_hints(text: str) -> dict[str, str | int]:
    if not re.fullmatch(r"https?://[^\s<>]+", text, flags=re.IGNORECASE):
        return {}
    url = urlsplit(text)
    host = url.netloc.lower().removeprefix("www.")
    if host in {"bangumi.tv", "bgm.tv", "chii.in"}:
        match = re.fullmatch(r"/subject/([1-9][0-9]{0,8})/?", url.path)
        if match:
            return {"bangumi_subject_id": int(match[1])}
    if host == "themoviedb.org":
        match = re.fullmatch(r"/(tv|movie)/([1-9][0-9]{0,9})(?:-[^/]+)?/?", url.path)
        if match:
            return {"tmdb_id": int(match[2]), "tmdb_media_type": match[1]}
    if host == "imdb.com":
        match = re.fullmatch(r"/title/(tt[0-9]{5,12})/?", url.path)
        if match:
            return {"imdb_id": match[1]}
    return {}


def _work_hints(text: str) -> dict[str, str | int]:
    if not text.lstrip().startswith("<"):
        return _url_hints(text.strip())
    root = ET.fromstring(text, parser=ET.XMLParser(target=_NoDTD()))
    kind = _tag(root)
    if kind not in {"tvshow", "movie"}:
        return {}
    hints: dict[str, str | int] = {}
    for element in root:
        tag = _tag(element)
        value = (element.text or "").strip().lower()
        if tag == "tmdbtype" and value in {"tv", "movie"}:
            field = "tmdb_media_type"
            parsed: str | int = value
        else:
            provider = (
                (element.get("type") or "").strip().lower() if tag == "uniqueid" else _TAG_PROVIDERS.get(tag, "")
            )
            if provider not in _PROVIDERS:
                continue
            field, pattern = _PROVIDERS[provider]
            if not re.fullmatch(pattern, value):
                continue
            parsed = value if provider == "imdb" else int(value)
            if parsed == 0:
                continue
        if field in hints and hints[field] != parsed:
            return {}
        hints[field] = parsed
    if kind == "movie":
        hints.setdefault("tmdb_media_type", "movie")
    return hints


def read_nfo_hints(item_dir: Path) -> dict[str, str | int]:
    """Prefer canonical sidecars and avoid combining unrelated work identities."""
    try:
        paths = heapq.nsmallest(
            _MAX_FILES,
            (path for path in item_dir.iterdir() if path.suffix.lower() == ".nfo" and not path.name.startswith(".")),
            key=lambda path: (path.name.lower() not in _CANONICAL, path.name.lower(), path.name),
        )
    except OSError:
        return {}
    hints: dict[str, str | int] = {}
    canonical = False
    for path in paths:
        if hints and path.name.lower() not in _CANONICAL and canonical:
            break
        try:
            data = _read_regular_nfo(path)
            if _is_unchanged_export(data):
                continue
            candidate = _work_hints(data)
        except (OSError, UnicodeError, ET.ParseError, ValueError):
            continue
        if not candidate:
            continue
        if hints and hints != candidate:
            return {}
        hints = candidate
        canonical = path.name.lower() in _CANONICAL
    return hints
