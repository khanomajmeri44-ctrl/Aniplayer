"""Side material belonging to a single installment, separate from episode numbering."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, Any

from ..catalog.library_file_visibility import VideoWriters, blocks_observed_video
from ..catalog.root_scan import scan_file_fingerprint
from ..file_identity import FileVersion, media_file_version
from ..media_storage import MEDIA_STORAGE_GUARD
from ..rules.folder_identity import (
    is_extra_release,
    is_hardsub_staging,
    is_spinoff_subdir,
    parse_media_episode,
    performance_date,
)
from ..rules.installments import season_identity_from_title
from ..rules.media_formats import VIDEO_EXTENSIONS
from ..uploads.ownership import upload_binding_fingerprint

if TYPE_CHECKING:
    from .sources import PlaybackSourcesService

AUDIO = {".mp3", ".flac", ".wav", ".aac", ".ogg", ".opus", ".m4a", ".oga"}
_ALBUM = re.compile(r"(?i)(?<![a-z])(?:cds?|disc|disk|ost|soundtrack|music|audio)(?![a-z])|原声|原聲|サントラ|特典CD")
_MARKERS = {
    "OP / ED": r"(?:NC|CREDITLESS[ _-]*)?(?:OP|ED)|NON[ -]?CREDIT|CREDITLESS|OPENING|ENDING|片头|片尾",
    "PV / CM": r"PV|CM|PROMO|SPOT|PREVIEW|TRAILER|预告片?|予告編",
    "菜单": r"(?:BD|DVD)?MENUS?|菜单画面",
    "声音特典": r"VOICE[ _.-]?SAMPLES?|语音样本|声优样本|語音樣本",
}
_TAGS = [
    (label, re.compile(r"(?i)(?<![a-z0-9])(?:" + pattern + r")(?:[ _.-]*\d{1,4})?(?:v\d+)?(?![a-z0-9])"))
    for label, pattern in _MARKERS.items()
]
_SPECIAL = re.compile(r"(?i)(?<![a-z0-9])(OVA|OAD|TVSP|SP|SPECIALS?|特别篇|特別篇)(?![a-z])")


def category(relative: Path, row: dict[str, Any]) -> str:
    if relative.suffix.lower() in AUDIO:
        return "CD"
    if relative.suffix.lower() not in VIDEO_EXTENSIONS or is_hardsub_staging(relative.name):
        return ""
    if row.get("movie_companion") and row.get("episode") is None:
        return "随片收录"
    # Numbered specials and standalone installments already have full episode cards.
    if (
        row.get("episode") is not None
        and not is_extra_release(relative.name, allow_numbered_specials=True)
        and re.search(r"(?i)(?:^|[ ._\[-])(?:S\d+E|EP?)\d+| - \d+ - ", relative.stem)
    ):
        return ""
    for label, pattern in _TAGS:
        if pattern.search(relative.stem) or pattern.fullmatch(relative.parent.name):
            return label
    if is_extra_release(relative.name, allow_numbered_specials=True):
        return "其他特典"
    if row.get("episode") is not None:
        return ""
    # Season-labelled files left without a unique installment are still
    # available as local material, never as episodes of the wrong season.
    if row.get("episode_kind") == "tv" and row.get("source_id"):
        number, season, kind = parse_media_episode(relative.name, 0)
        season = season or int((season_identity_from_title(relative.name) or {}).get("season") or 0)
        if season and number is not None and kind == "tv":
            return f"S{season:02d}"
    if performance_date(relative.stem):
        return "Live"
    if re.search(r"[\[【(]\s*(?:movie|剧场版|劇場版|电影|電影)\s*[\]】)]", relative.stem, re.I):
        return "Movie"
    if re.search(r"\bvoice[ ._-]+(?:comic|drama)\b|有声漫画|有聲漫畫|广播剧|廣播劇", relative.stem, re.I):
        return "声音特典"
    if relative.parent.name.upper() in ("OVA", "OAD"):
        return relative.parent.name.upper()
    if match := _SPECIAL.search(relative.stem):
        key = match[1].upper()
        return key if key in ("OVA", "OAD") else "SP"
    if row.get("_short_companion") or is_spinoff_subdir(str(relative.parent)) or re.search(
        r"访谈|花絮|映像特典|特典映像|making[ _-]of", relative.stem, re.I
    ):
        return "其他特典"
    return ""


@dataclass(frozen=True)
class Bonus:
    path: Path
    version: FileVersion
    group: str
    duration: float
    album: str = ""

    @property
    def key(self) -> str:
        return hashlib.sha256(os.fsencode(self.path) + repr(self.version).encode()).hexdigest()

    def public(self) -> dict[str, Any]:
        return {
            "id": self.key,
            "name": self.path.name,
            "group": self.group,
            "album": self.album,
            "audio": self.group == "CD",
            "duration": self.duration,
            "size": self.version[2],
        }


def _tracks(base: Path) -> list[Path]:
    """Only direct tracks and named album trees, never neighboring seasons or symlinks."""
    found = []
    for directory, dirs, names in os.walk(base, followlinks=False):
        parent = Path(directory)
        depth = len(parent.relative_to(base).parts)
        dirs[:] = [
            d
            for d in dirs
            if depth < 4
            and not d.startswith((".", "@", "#", "$"))
            and (depth or _ALBUM.search(d))
            and not (parent / d).is_symlink()
        ]
        for name in names:
            if not name.startswith(".") and Path(name).suffix.lower() in AUDIO:
                found.append(parent / name)
    return found


def _checked(
    sources: PlaybackSourcesService, base: Path, relative: Path, row: dict[str, Any], writers: VideoWriters
) -> Bonus | None:
    group = category(relative, row)
    if not group or relative.is_absolute() or any(p.startswith(".") for p in relative.parts):
        return None
    path = base / relative
    info = row.get("media_info") or {}
    if not row.get("completed") or row.get("truncated") or info.get("truncated") or row.get("sparse_partial"):
        return None
    try:
        if sources.files.resolve(path, strict=True) != path or sources.ensure_media_file_path(path) != path:
            return None
        stat = sources.files.stat(path)
        if not S_ISREG(stat.st_mode) or stat.st_size <= 0 or blocks_observed_video(writers, path, stat):
            return None
        if (
            group == "CD"
            and getattr(stat, "st_blocks", None) is not None
            and stat.st_blocks * 512 < stat.st_size * 0.85
        ):
            return None
        if ("qb_progress" in row or "_scanned_fingerprint" in row) and (
            row.get("_scanned_fingerprint") != scan_file_fingerprint(relative.as_posix(), stat)
        ):
            return None
        if row.get("size") and row["size"] != stat.st_size:
            return None
        if row.get("mtime_ns") and row["mtime_ns"] != stat.st_mtime_ns:
            return None
        if row.get("upload_binding_fingerprint") and row["upload_binding_fingerprint"] != upload_binding_fingerprint(
            stat
        ):
            return None
        album = relative.parent.name if group == "CD" else ""
        return Bonus(path, media_file_version(stat), group, float(info.get("duration") or 0), album)
    except (OSError, ValueError, OverflowError):
        return None


def collect(
    sources: PlaybackSourcesService, item: dict[str, Any], writers: VideoWriters, target: Path | None = None
) -> list[Bonus]:
    local = item.get("local") or {}
    bases = [Path(value) for value in local.get("paths") or []]
    results: dict[str, Bonus] = {}
    anchors: dict[Path, list[Path]] = {}
    audio_rows: dict[Path, dict[str, Any]] = {}
    for row in local.get("files") or []:
        idx = row.get("scan_path_index", 0)
        if type(idx) is not int or not 0 <= idx < len(bases):
            continue
        relative = Path(row.get("path_relative") or row.get("relative") or row.get("name") or "")
        base = bases[idx]
        if not base.is_absolute() or relative.is_absolute() or ".." in relative.parts:
            continue
        if relative.suffix.lower() in AUDIO:
            audio_rows[base / relative] = row
            continue
        if row.get("kind") != "video":
            continue
        if row.get("completed") and relative.suffix.lower() in VIDEO_EXTENSIONS:
            anchors.setdefault(base, []).append(base / relative)
        if target and target != base / relative:
            continue
        entry = _checked(sources, base, relative, row, writers)
        if entry:
            results[entry.key] = entry
    for base, videos in anchors.items():
        if target and (not target.is_relative_to(base) or target.suffix.lower() not in AUDIO):
            continue
        try:
            if base == sources.settings.downloads_host or sources.files.resolve(base, strict=True) != base:
                continue
            for anchor in videos:
                try:
                    if (
                        sources.files.resolve(anchor, strict=True) == anchor
                        and sources.ensure_media_file_path(anchor) == anchor
                    ):
                        break
                except (OSError, ValueError):
                    continue
            else:
                continue
            if target:
                parts = target.relative_to(base).parts
                if len(parts) > 5 or (len(parts) > 1 and not _ALBUM.search(parts[0])):
                    continue
                tracks = [target]
            else:
                tracks = MEDIA_STORAGE_GUARD.album_tracks(base, partial(_tracks, base))
        except (OSError, ValueError):
            continue
        for path in tracks:
            entry = _checked(sources, base, path.relative_to(base), audio_rows.get(path, {"completed": True}), writers)
            if entry:
                results[entry.key] = entry
    return sorted(
        results.values(),
        key=lambda e: (e.group, e.album, re.sub(r"\d+", lambda m: m[0].zfill(10), e.path.name.lower())),
    )
