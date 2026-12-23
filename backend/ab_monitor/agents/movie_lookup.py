"""Numbered-film evidence shared by lookup and submission."""

from __future__ import annotations

from typing import Any

from ..rules import movie_release as film


def verified_names(subject: dict[str, Any], wanted: set[int]) -> tuple[str, ...]:
    if (
        len(wanted) != 1
        or subject.get("type") not in (None, 2)
        or not film.movie(str(subject.get("platform") or ""))
        or str(subject.get("eps") or 0) not in {"0", "1"}
        or film.film_numbers(subject) != wanted
    ):
        return ()
    # An unnumbered release must contain a distinctive official title, never
    # the bare franchise (which is often itself listed among aliases).
    bases = [film.title_key(n) for n in film.names(subject) if film.ordinals(n)]
    return tuple(
        n
        for n in (subject.get("name_cn"), subject.get("name"))
        if isinstance(n, str)
        and not film.ordinals(n)
        and len(film.title_key(n)) >= 4
        and any(
            len(base) >= 2 and base in film.title_key(n) and len(film.title_key(n)) >= len(base) + 2 for base in bases
        )
    )


def identify(context: Any, query: str, ids: list[int]) -> dict[int, dict[str, Any]]:
    wanted = film.ordinals(context.query)
    if len(wanted) != 1 or film.ordinals(query) - wanted:
        return {}
    hits = {}
    for sid in ids[:4]:
        try:
            subject = context.runtime.research.metadata.subject(sid, False) or {}
        except InterruptedError:
            raise
        except Exception:
            continue
        if subject.get("id") != sid or not verified_names(subject, wanted):
            continue
        if any(
            film.title_key(query) == film.title_key(n)
            or (
                film.ordinals(query) == wanted == film.ordinals(n)
                and len(film.title_key(query)) >= 2
                and film.title_key(n).endswith(film.title_key(query))
            )
            for n in film.names(subject)
        ):
            hits[sid] = subject
    return hits


def prioritize(context: Any, query: str, rows: list[dict[str, Any]]) -> None:
    ids = [r["bangumi_subject_id"] for r in rows if r.get("bangumi_subject_id") in context.seen.get("bangumi", set())]
    hits = identify(context, query, ids)
    if len(hits) != 1:
        return
    sid, subject = next(iter(hits.items()))
    rows.sort(key=lambda row: row.get("bangumi_subject_id") != sid)
    rows[0]["download_query"] = (
        f"{subject.get('name_cn') or subject['name']} M{next(iter(film.ordinals(context.query)))}"
    )
    rows[0]["verified_movie"] = True
    context.seen.setdefault("verified_movies", set()).add(sid)
