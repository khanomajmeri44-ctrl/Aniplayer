"""Season evidence shared by agent catalog searches and release selection."""

from __future__ import annotations

import re

from ..rules import movie_release
from ..rules.installments import parse_season_number

# Leave the episode in S02E03 intact. CJK titles frequently have no separator.
_NUMBERED = re.compile(
    r"第\s*([零〇一二两三四五六七八九十百\d]{1,4})\s*[季期]"
    r"|(?<![a-z0-9])(?:season\s*|s)(\d{1,3})(?!\d)(?=e\d|[^a-z]|$)"
    r"|(?<![a-z0-9])(\d{1,2})(?:st|nd|rd|th)\s+season(?![a-z0-9])"
    r"|(?<![a-z0-9])(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+season(?![a-z0-9])",
    re.I,
)
# A suffix needs a title to its left and a title boundary to its right.
# Neither Latin word endings nor codec/revision labels are season numbers.
_ROMAN = re.compile(
    r"(?:(?<![a-zA-Z0-9])(?:[IVX]{2,4}|[VX])|[ⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ])"
    r"(?=\s*(?:$|[\]】)）/._:：\-【\[》」』]|(?:S\d|E[Pp]?\d|\d{3,4}[Pp]\b)))"
)
_SPECIAL = re.compile(
    r"(?<![a-z0-9])(?:ova|oad|ona|sp|specials?)(?:[ ._-]*\d{1,3})?(?![a-z0-9])"
    r"|外[传傳]|番外|特[别別]篇|[总總]集篇|総集編|特典|(?<![a-z])(?:recap|spin[ -]?off)(?![a-z])",
    re.I,
)
_TV_BONUS = re.compile(
    r"(?P<series>(?:\d+\s*[-~～]\s*\d+\s*(?:TV)?(?:全集)?|TV\s*(?:全集|全\d+[话話集])?))"
    r"\s*[+＋]\s*(?:OAD|OVA|SP|特典)(?![a-z])",
    re.I,
)


def _roman_value(match: re.Match[str]) -> int | None:
    prefix = match.string[max(0, match.start() - 40):match.start()].rstrip()
    if not prefix or not (prefix[-1].isalnum() or prefix[-1] in "！!?？"):
        return None
    if re.search(r"(?i)\b(?:part|vol|disc|disk|cour|ver)$", prefix):
        return None
    token = match[0]
    return {"V": 5, "X": 10}.get(token) or parse_season_number(token)


def season_numbers(*titles: str, specials: bool = False) -> set[int]:
    """Keep conflicting markers distinct. Zero denotes an explicit invalid season."""
    numbers: set[int] = set()
    for title in titles:
        for match in _NUMBERED.finditer(title):
            value = next(part for part in match.groups() if part is not None)
            # S00 is used for specials. Only an independently verified SP
            # request can ignore this marker, never a normal TV episode.
            if specials and match[2] and not value.strip("0"):
                continue
            numbers.add(parse_season_number(value) or 0)
        if not movie_release.movie(title):
            for match in _ROMAN.finditer(title):
                season = _roman_value(match)
                if season:
                    numbers.add(season)
    return numbers


def without_season(title: str) -> str:
    text = _NUMBERED.sub(" ", title)
    if not movie_release.movie(text):
        text = _ROMAN.sub(lambda match: " " if _roman_value(match) else match[0], text)
    return re.sub(r"\s+", " ", text).strip(" \t:：-_.")


def non_tv(title: str) -> bool:
    """Allow an explicitly bundled bonus without treating a standalone extra as TV."""
    return movie_release.movie(title) or bool(_SPECIAL.search(_TV_BONUS.sub(r"\g<series>", title)))
