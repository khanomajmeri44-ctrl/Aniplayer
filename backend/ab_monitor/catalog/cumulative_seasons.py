"""Resolve contiguous, disjoint official ranges in sibling season folders."""
from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath
from typing import Any

from ..rules.combined_video import combined_cards, combined_span
from ..rules.folder_identity import parse_media_episode
from ..rules.installments import season_identity_from_title
from ..rules.media_catalog import normalize_title
from .projection import episode_matches_season

Row = dict[str, Any]


def _slots(item: Row) -> set[float]:
    meta = item.get("metadata") or {}
    numbers = {float(e["episode"]) for e in meta.get("episodes") or []
               if isinstance(e, dict) and isinstance(e.get("episode"), (float, int))}
    if (len(numbers) < 2 or len(numbers) != meta.get("eps") or min(numbers) < 0
            or not all(n.is_integer() for n in numbers) or max(numbers) - min(numbers) + 1 != len(numbers)):
        return set()
    return numbers


def _refresh(row: Row, slots: set[float]) -> None:
    local = row["local"]
    files = local["files"]
    done = {f["episode"] for f in files if f["completed"] and f["episode_kind"] == "tv" and f["episode"] is not None}
    local.update(video_count=len(files), completed_video_count=sum(f["completed"] for f in files),
                 episodes=sorted(done), completed_episode_count=len(done))
    landed = len(slots & (done | combined_cards(row["episode_statuses"], files)))
    row["summary"].update(landed_count=landed, missing_count_estimate=len(slots) - landed)
    row["series_entries"][0]["landed_count"] = landed
    row["qb"]["progress_ratio"] = landed / len(slots)
    row["status"] = "ok" if done else "unknown"


def _transfer(src: Row, target: Row, selected: list[tuple[Row, float]], own: set[float], slots: set[float]) -> None:
    local, dest = src["local"], target["local"]
    for f, number in selected:
        path = local["paths"][f["scan_path_index"]]
        if path not in dest["paths"]:
            dest["paths"].append(path)
        dest["files"].append({**f, "episode": number, "scan_path_index": dest["paths"].index(path)})
    moved = {id(f) for f, _ in selected}
    local["files"] = [f for f in local["files"] if id(f) not in moved]
    remaining = {f["episode"] for f in local["files"] if f["episode_kind"] == "tv"}
    removed = {f["episode"] for f, _ in selected} - remaining - own
    src["episode_statuses"] = [s for s in src["episode_statuses"] if s["episode"] not in removed]
    numbers = {number for f, number in selected if f["episode_kind"] == "tv"}
    specials = {number for f, number in selected if f["episode_kind"] == "sp"}
    if specials:
        statuses = target["special_episode_statuses"]
        for number in specials - {s["episode"] for s in statuses}:
            statuses.append(dict(episode=number, episode_kind="sp", status="complete", playable=True, video_files=[]))
        statuses.sort(key=lambda s: s["episode"])
    for status in target["episode_statuses"]:
        if status["episode"] in numbers:
            status.update(status="complete", playable=True)
    _refresh(src, own)
    _refresh(target, slots)


def _explicit_seasons(group: list[tuple[Row, Row, set[float]]], *, parent: tuple[Row, Row, set[float]] | None = None) -> None:
    # A mixed folder may contain S02E01 while S01E01 is also present.
    for source, src, own in ([parent] if parent else group):
        for other, target, slots in group:
            season = other.get("season")
            if (not season or season == source.get("season") or source["bangumi_subject_id"] == other["bangumi_subject_id"]
                    or sum(i.get("season") == season for i, _, _ in group) != 1):
                continue
            selected = []
            for f in src["local"]["files"]:
                if (not f["completed"] or f["episode"] is not None
                        or combined_span(f["name"]) or episode_matches_season(f, source["season"], len(own))):
                    continue
                number, named, kind = parse_media_episode(f["name"], 0)
                named = named or int((season_identity_from_title(f["name"]) or {}).get("season") or 0)
                if (named != season or kind != f["episode_kind"] or number is None
                        or not episode_matches_season(f, season, len(slots))):
                    continue
                if kind == "sp":
                    selected.append((f, number))
                    continue
                if number not in slots and min(slots) > 1 and number.is_integer() and 1 <= number <= len(slots):
                    number += min(slots) - 1
                if number in slots:
                    selected.append((f, number))
            if selected:
                _transfer(src, target, selected, own, slots)


def route_cumulative_seasons(rows: list[tuple[Row, Row]]) -> None:
    """Only reassign already admitted files. Keep paths and version proofs intact."""
    groups: dict[tuple[int, str, str], list[tuple[Row, Row, set[float]]]] = defaultdict(list)
    for item, row in rows:
        parent = str(PurePosixPath(item.get("relative_path") or "").parent)
        if (parent == "." or item.get("installment_kind") != "tv" or not item.get("bangumi_subject_id")
                or item.get("scrape_state") != "matched" or row.get("local", {}).get("_smb_root_id")):
            continue
        slots = _slots(item)
        title = normalize_title(item.get("title") or "")
        if slots and title:
            groups[item["root_id"], parent, title].append((item, row, slots))
    for group in groups.values():
        _explicit_seasons(group)
        for source, src, own in group:
            candidates = [(other, target, slots) for other, target, slots in group
                          if other.get("season") == int(source.get("season") or 1) + 1
                          and other["bangumi_subject_id"] != source["bangumi_subject_id"]
                          and min(slots) == max(own) + 1]
            if len(candidates) != 1:
                continue
            other, target, slots = candidates[0]
            if sum(bool(s & slots) for _, _, s in group) != 1:
                continue
            local, dest = src["local"], target["local"]
            eligible = [f for f in local["files"] if f["episode_kind"] == "tv" and f["completed"]
                        and f["episode"] in slots and not combined_span(f["name"]) and episode_matches_season(f, other["season"], len(slots))]
            transferring = {f["episode"] for f in eligible}
            # One stray out-of-range bonus must never move to a sequel.
            if len(transferring) < 3 or not (set(dest["episodes"]) & slots):
                continue
            _transfer(src, target, [(f, f["episode"]) for f in eligible], own, slots)

    # Releases sometimes land directly under the series folder, alongside
    # season directories. A unique complete official interval and a matching
    # run of absolute numbers in both locations identify the destination.
    by_parent: dict[tuple[int, str], list[tuple[Row, Row, set[float]]]] = defaultdict(list)
    for (root_id, parent, _), siblings in groups.items():
        by_parent[root_id, parent].extend(siblings)
    for source, src in rows:
        path = source.get("relative_path")
        if (not path or path == "." or source.get("installment_kind") != "tv"
                or src.get("local", {}).get("_smb_root_id") or source.get("scrape_state") != "matched"):
            continue
        children = by_parent.get((source.get("root_id", -1), path), [])
        if not children:
            continue
        own = _slots(source)
        folder = normalize_title(PurePosixPath(path).name)
        if own and folder and source.get("bangumi_subject_id") and normalize_title(source.get("title") or "") == folder:
            same_series = [child for child in children if normalize_title(child[0].get("title") or "") == folder]
            _explicit_seasons(same_series, parent=(source, src, own))
        for other, target, slots in children:
            if folder != normalize_title(other.get("title") or ""):
                continue
            if (not own or min(slots) <= max(own) or source.get("bangumi_subject_id") == other["bangumi_subject_id"]
                    or sum(bool(s & slots) for _, _, s in children) != 1):
                continue
            shared = slots & set(target["local"]["episodes"])
            selected = [(f, f["episode"]) for f in src["local"]["files"] if f["completed"]
                        and f["episode_kind"] == "tv" and f["episode"] in slots
                        and not combined_span(f["name"]) and episode_matches_season(f, other["season"], len(slots))]
            if len(shared & {n for _, n in selected}) >= 3:
                _transfer(src, target, selected, own, slots)
