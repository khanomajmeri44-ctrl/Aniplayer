"""Identify a single feature and its disc companions from the complete file set."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from .folder_identity import (
    clean_media_folder_title,
    is_credit_release,
    is_extra_release,
    is_spinoff_subdir,
    parse_media_episode,
)
from .media_catalog import normalize_title
from .movie_release import _MARKER, movie, movie_folder, ordinals

_FIELDS = re.compile(r"[\[【]([^\]】]+)[\]】]")
_DISC = re.compile(r"(?i)(?:bd(?:rip|remux)?|blu[- ]?ray|dvd(?:rip)?)")
_SERIES = re.compile(r"(?i)合集|全集|全套|collection|\bbatch\b|第.{1,3}季|\bseason\s*\d|\bS\d+E\d+|\d\s*[-~～至]\s*\d")


@dataclass(frozen=True)
class MovieBundle:
    title: str
    feature: str
    companion: str | None

    def refine(self, identity: dict[str, Any], directory: str) -> dict[str, Any]:
        # Preserve an explicit movie folder (often localized) over a release title.
        if movie(directory):
            return identity
        return {
            **identity,
            "title": self.title,
            "normalized_title": normalize_title(self.title),
            "installment_kind": "movie",
            "season": 1,
        }


def _fields(path: str) -> list[str]:
    return [value.strip() for value in _FIELDS.findall(PurePosixPath(path).stem)]


def _disc_companion(feature: str, other: str, title: str) -> bool:
    # An isolated bracketed index is weak evidence. Require a common publisher,
    # franchise and disc encode in the same directory, never an explicit TV slot.
    if PurePosixPath(feature).parent != PurePosixPath(other).parent:
        return False
    fields = _fields(other)
    main = _fields(feature)
    if len(fields) < 5 or len(main) < 3 or not re.fullmatch(r"[0-9]{1,4}", fields[2]):
        return False
    if "".join(_FIELDS.split(PurePosixPath(other).stem)[::2]).strip():
        return False
    prefix = _MARKER.split(title, maxsplit=1)[0].strip(" -._:")
    shared = set(main[2:]) & set(fields[3:])
    return (
        bool(prefix and fields[0])
        and main[0] == fields[0]
        and prefix.casefold() == fields[1].casefold()
        and len(shared) >= 2
        and any(_DISC.fullmatch(tag) for tag in shared)
    )


def movie_bundle(paths: list[str]) -> MovieBundle | None:
    remaining = []
    for path in paths:
        name = PurePosixPath(path).name
        if not is_credit_release(name) and not is_extra_release(name, allow_numbered_specials=True):
            remaining.append(path)
            if len(remaining) > 2:
                return None
    features = [path for path in remaining if movie(PurePosixPath(path).stem)]
    if len(features) != 1:
        return None
    feature = features[0]
    stem = PurePosixPath(feature).stem
    if (
        _SERIES.search(feature)
        or is_spinoff_subdir(str(PurePosixPath(feature).parent))
        or re.search(r"(?i)(?<![a-z0-9])(?:OVA|OAD|SP|SPECIALS?|EP?)\s*\d*(?![a-z0-9])|第\d+[話话集]", stem)
        or len(ordinals(stem)) > 1
        or parse_media_episode(PurePosixPath(feature).name, 1)[2] == "sp"
    ):
        return None
    title = next((field for field in _fields(feature) if movie(field) and not _MARKER.fullmatch(field)), "")
    if not title:
        title = movie_folder(stem, clean_media_folder_title(stem))
    if not movie(title) or not _MARKER.sub("", title).strip():
        return None
    companion = next((path for path in remaining if path != feature), None)
    # A movie beside a separately downloaded episode is not sufficient.
    # Require another disc extra carrying this exact feature title.
    if companion and (
        not _disc_companion(feature, companion, title)
        or not any(
            path not in remaining
            and PurePosixPath(path).parent == PurePosixPath(feature).parent
            and title.casefold() in PurePosixPath(path).stem.casefold()
            for path in paths
        )
    ):
        return None
    return MovieBundle(title, feature, companion)
