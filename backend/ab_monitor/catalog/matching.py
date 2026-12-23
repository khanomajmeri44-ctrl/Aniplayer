"""Subject selection rules over metadata and Mikan read capabilities."""
from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any, TypeVar, cast

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..mikan.parsing import normalize_title
from ..rules.sources import mikan_rss_ids

T = TypeVar('T')
SubjectLookup = Callable[[int, bool], dict[str, Any] | None]
SubjectSearch = Callable[[str, bool], Any]
MikanDetail = Callable[[int, bool], dict[str, Any]]


def score_subject(candidate: dict[str, Any], ab: dict[str, Any], query: str) -> float:
    names = [candidate.get('name') or '', candidate.get('name_cn') or '']
    aliases = candidate.get('infobox') or []
    if isinstance(aliases, list):
        for item in aliases:
            if isinstance(item, dict) and isinstance(item.get('value'), str):
                names.append(item['value'])
    wanted = [ab.get('official_title') or '', ab.get('title_raw') or '', query]
    norm_names = [normalize_title(n) for n in names if n]
    norm_wanted = [normalize_title(n) for n in wanted if n]
    score = 0.0
    for wanted_title in norm_wanted:
        for name in norm_names:
            if not wanted_title or not name:
                continue
            if wanted_title == name:
                score = max(score, 1.0)
            elif wanted_title in name or name in wanted_title:
                score = max(score, 0.78)
            else:
                shared = len(set(wanted_title) & set(name))
                base = max(len(set(wanted_title)), 1)
                score = max(score, shared / base * 0.55)
    return round(score, 3)


class SubjectMatchingService:
    def __init__(self, subject: SubjectLookup, search: SubjectSearch, detail: MikanDetail,
                 *, execution: ExecutionControl | None = None) -> None:
        self._subject = subject
        self._search = search
        self._detail = detail
        self._execution = execution or ContextExternalExecution()

    def _request(self, callback: Callable[[], T]) -> T:
        self._execution.checkpoint()
        result = callback()
        self._execution.checkpoint()
        return result

    def choose_subject(self, ab: dict[str, Any], overrides: dict[str, Any], force_refresh: bool) -> dict[str, Any] | None:
        self._execution.checkpoint()
        override_id = overrides.get(str(ab.get('id'))) or overrides.get(ab.get('official_title') or '')
        if override_id:
            subject = self._request(lambda: self._subject(int(override_id), force_refresh))
            if subject:
                return {'subject': subject, 'score': 1.0, 'query': 'override', 'override': True}

        mikan_id, _ = mikan_rss_ids(ab.get('rss_link'))
        mikan_fallback: dict[str, Any] | None = None
        mikan_error: str | None = None
        if mikan_id:
            try:
                detail = self._request(lambda: self._detail(mikan_id, False))
                bangumi = cast(dict[str, Any], detail.get('bangumi')) if isinstance(detail.get('bangumi'), dict) else {}
                subject_id = bangumi.get('id')
                if subject_id:
                    mikan_fallback = {
                        'subject': {
                            'id': int(subject_id),
                            'name': ab.get('title_raw') or detail.get('title') or ab.get('official_title'),
                            'name_cn': ab.get('official_title') or detail.get('title'),
                            'eps': None,
                            'total_episodes': None,
                            'rating': {'score': bangumi.get('rating_score'), 'total': bangumi.get('rating_total')},
                            'rank': bangumi.get('rank'),
                        },
                        'score': 1.0, 'query': f'mikan:{mikan_id}', 'override': False,
                        'source': 'mikan', 'fallback': True,
                    }
                    subject = self._request(lambda: self._subject(int(subject_id), force_refresh))
                    if subject:
                        return {'subject': subject, 'score': 1.0, 'query': f'mikan:{mikan_id}',
                                'override': False, 'source': 'mikan'}
            except InterruptedError:
                raise
            except Exception as exc:
                self._execution.checkpoint()
                mikan_error = f'{type(exc).__name__}: {exc}'
            else:
                mikan_error = None
        else:
            mikan_error = None

        queries = []
        official = ab.get('official_title') or ''
        raw = ab.get('title_raw') or ''
        season_raw = ab.get('season_raw') or ''
        if official and season_raw:
            queries.append(f'{official} {season_raw}')
        if raw and season_raw and raw != official:
            queries.append(f'{raw} {season_raw}')
        if official:
            queries.append(official)
        if raw and raw != official:
            queries.append(raw)

        best: dict[str, Any] | None = None
        for query in dict.fromkeys(queries):
            try:
                search = self._request(partial(self._search, query, force_refresh))
            except InterruptedError:
                raise
            except Exception as exc:
                self._execution.checkpoint()
                if mikan_fallback:
                    mikan_fallback['mikan_error'] = mikan_error or f'{type(exc).__name__}: {exc}'
                    return mikan_fallback
                return {'error': f'{type(exc).__name__}: {exc}', 'query': query}
            data: Any = []
            if isinstance(search, dict):
                data = search.get('data') or []
            elif isinstance(search, list):
                data = search
            for candidate in data[:8]:
                if not isinstance(candidate, dict) or not candidate.get('id'):
                    continue
                score = score_subject(candidate, ab, query)
                choice = {'subject': candidate, 'score': score, 'query': query, 'override': False}
                if best is None or score > best.get('score', 0):
                    best = choice
            if best and best.get('score', 0) >= 0.92:
                break
        if best and mikan_error:
            best['mikan_error'] = mikan_error
        if best is None and mikan_fallback:
            if mikan_error:
                mikan_fallback['mikan_error'] = mikan_error
            return mikan_fallback
        if best is None and mikan_error:
            return {'error': mikan_error, 'query': f'mikan:{mikan_id}'}
        return best
