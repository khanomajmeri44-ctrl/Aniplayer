"""Bind user scope to release evidence before any submission or fallback."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..rules import movie_release as film
from ..rules.installments import parse_season_number
from .presentation import _clean_text
from .release_selection import classify_release, select_download_candidates
from .season_markers import non_tv, season_numbers, without_season
from .work_identity import _base_work_title, _candidate_season, _normalized

_EP = re.compile(r"第\s*(\d+(?:\.\d+)?)\s*[集话話]|(?<![a-z0-9])(?:S\d+)?EP?\s*(\d+(?:\.\d+)?)(?!\d)", re.I)
_WHOLE = re.compile(r"全季|整季|全集|整部|合集|全套|全\d+[话集]|\b(?:batch|complete|full season)\b", re.I)


def _numeric_episodes(text: str) -> str:
    def convert(match: re.Match[str]) -> str:
        number = parse_season_number(match[1])
        if not number:
            raise ValueError("请用数字指定集数")
        return f"第{number}集"

    return re.sub(r"第\s*([零〇一二两三四五六七八九十百]+)\s*[集话話]", convert, text)


def season_of(title: str) -> int | None:
    return _candidate_season(title)


def matches_title(title: str, label: str) -> bool:
    stem = _normalized(title)
    if len(stem) >= 4:
        return stem in _normalized(label)
    return bool(
        stem
        and re.search(
            r"(?<![a-z0-9\u3040-\u9fff])"
            + re.escape(title.strip())
            + r"(?=$|[^a-z0-9\u3040-\u9fff]|第|全集|合集|全季)",
            label,
            re.I,
        )
    )


def resource_matches_season(label: str, target_season: int | None) -> bool:
    if target_season is None:
        return True
    if non_tv(label):
        return False
    seasons = season_numbers(label)
    return seasons == {target_season} if seasons else target_season == 1


def resource_matches_title(label: str, terms: list[str]) -> bool:
    work = without_season(label)
    return any(matches_title(without_season(_clean_text(term, 240)), work) for term in terms)


def web_title(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "magnet":
        return urllib.parse.parse_qs(parts.query).get("dn", [""])[0]
    return urllib.parse.unquote(parts.path.rsplit("/", 1)[-1]).removesuffix(".torrent")


@dataclass(frozen=True)
class DownloadTarget:
    title: str
    season: int
    episode: float | None
    whole: bool
    total: int | None = None
    aliases: tuple[str, ...] = ()
    verified_titles: tuple[str, ...] = ()

    @classmethod
    def resolve(
        cls, query: str, args: Mapping[str, Any], request: str, hint: str, total: int | None = None
    ) -> DownloadTarget:
        query = _numeric_episodes(query)
        requested = film.ordinals(request)
        if len(requested) > 1 or (requested and requested != film.ordinals(query)):
            raise ValueError("剧场版编号与用户指定不一致，请用 lookup_work 核实后传 subject_id 和含 M 编号的完整片名，无需用户重复授权")
        if film.movie(request) and not film.movie(query):
            raise ValueError("请核实剧场版完整片名，不能改用 TV 条目")
        if film.movie(query) and len(film.ordinals(query)) > 1:
            raise ValueError("请一次指定一部剧场版")
        seasons = season_numbers(query, request, hint)
        if args.get("season") is not None:
            seasons.add(int(args["season"]))
        if len(seasons) > 1 or any(not 1 <= s <= 99 for s in seasons):
            raise ValueError("季度冲突，请核对目标季度")
        season = next(iter(seasons), 1)
        text = _numeric_episodes(" ".join((query, request, hint)))
        episodes = {float(a or b) for a, b in _EP.findall(text)}
        if args.get("episode") is not None:
            episodes.add(float(args["episode"]))
        whole = bool(_WHOLE.search(request + " " + query))
        if len(episodes) > 1 or (episodes and whole) or any(not 0 < n < 10000 for n in episodes):
            raise ValueError("集数或范围冲突，请明确单集或整季")
        title = without_season(_EP.sub(" ", query))
        if not title:
            raise ValueError("缺少独立作品名")
        if film.movie(title) and (episodes or season != 1 or whole):
            raise ValueError("单部剧场版请用片号和完整片名，不要附加季度、集数或合集范围")
        return cls(film.expand_shorthand(title), season, next(iter(episodes), None), whole, total)

    @property
    def is_movie(self) -> bool:
        return film.movie(self.title)

    def identity(self, label: str, aliases: tuple[str, ...] = ()) -> bool:
        if film.movie(self.title):
            return not season_numbers(label) and film.matches(self.title, label, (*self.aliases, *aliases), verified=self.verified_titles)
        if film.movie(label):
            return False
        if not resource_matches_title(label, [self.title, *self.aliases, *aliases]):
            return False
        return resource_matches_season(label, self.season)

    def accepts(self, label: str, *, aliases: tuple[str, ...] = ()) -> bool:
        if not self.identity(label, aliases):
            return False
        if film.movie(self.title):
            return self.episode is None and not self.whole and self.season == 1 and (self.total or 1) == 1
        info = classify_release(label, total=self.total)
        if self.episode is not None:
            return bool(info["scope"] == "episode" and info["episode"] == self.episode)
        if info["scope"] == "batch":
            return bool(info["is_full_season"])
        return info["scope"] == "unknown" and not self.whole

    def overlaps(self, label: str) -> bool:
        if film.movie(self.title) or film.movie(label):
            return self.identity(label)
        season = season_of(label)
        if season and season != self.season:
            return False
        info = classify_release(label)
        if self.episode is None:
            return True
        if info["episode"] is not None:
            return bool(info["episode"] == self.episode)
        if info["episode_span"]:
            start, end = map(int, info["episode_span"].split("-"))
            return start <= self.episode <= end
        return True


def trial_progress(result: Mapping[str, Any]) -> set[str]:
    """Count distinct checked sources and safely concluded negative trials."""
    return {str(key) for field in ("exhausted_hashes", "checked_sources") for key in result.get(field) or []}


def merge_sites(sites: list[list[dict[str, str]]]) -> list[dict[str, str]]:
    """Deduplicate before cutting the result set. Keep a slot for every site."""
    from itertools import zip_longest

    seen: set[str] = set()
    rows = []
    for group in zip_longest(*sites):
        for row in group:
            if row and row["url"] not in seen:
                seen.add(row["url"])
                rows.append(row)
    return rows


def resolve_tool_target(context: Any, args: Mapping[str, Any], query: str, hint: str) -> DownloadTarget:
    from dataclasses import replace

    from .movie_lookup import identify, verified_names
    from .release_evidence import previously_seen

    if (
        film.movie(context.query)
        and re.search(r"最新|最近一部|新出的|最新作", context.query)
        and not film.ordinals(context.query)
    ):
        raise ValueError("请先核对最新上映和已发行版本的日期、片号与完整片名，待用户选定后下载")
    total = None
    aliases: tuple[str, ...] = ()
    subject_id = args.get("subject_id")
    verified: tuple[str, ...] = ()
    wanted = film.ordinals(context.query)
    subject = None
    if not subject_id and len(wanted) == 1:
        seen = context.seen.get("bangumi", set())
        ids = sorted(seen & context.seen.get("verified_movies", set())) or sorted(seen)
        hits = identify(context, query, ids) if len(ids) <= 4 else {}
        if len(hits) == 1:
            subject_id, subject = next(iter(hits.items()))
    if subject_id:
        if subject_id not in context.seen.get("bangumi", set()) and not previously_seen(context, subject_id):
            raise ValueError("先查询并核实 Bangumi 条目")
        subject = subject or context.runtime.research.metadata.subject(subject_id, False) or {}
        if wanted:
            if film.film_numbers(subject) - wanted or (subject.get("platform") and not film.movie(str(subject["platform"]))):
                raise ValueError("条目类型或片号冲突，请重新核实剧场版")
            verified = verified_names(subject, wanted)
            if verified and not film.ordinals(query):
                query = f"{query} M{next(iter(wanted))}"
        title = str(subject.get("name_cn") or subject.get("name") or "")
        aliases = tuple(
            dict.fromkeys(
                n
                for n in (subject.get("name_cn"), subject.get("name"), *subject_aliases(subject))
                if isinstance(n, str) and n.strip()
            )
        )
        if subject.get("id") != subject_id or not any(
            film.subject_name_matches(query, name, str(subject.get("platform") or "")) for name in aliases
        ):
            raise ValueError("请使用对应条目的作品名")
        verified_season = season_of(title)
        if verified_season:
            if args.get("season") is not None and int(args["season"]) != verified_season:
                raise ValueError("目标季度与条目不符")
            args = {**args, "season": verified_season}
        total = int(subject.get("eps") or 0) or None
    return replace(DownloadTarget.resolve(query, args, context.query, hint, total), aliases=aliases, verified_titles=verified)


def subject_aliases(subject: dict[str, Any]) -> list[str]:
    from .builtin_tools import extract_subject_aliases

    return extract_subject_aliases(subject)


def scoped_candidates(target: DownloadTarget, sources: list[dict[str, Any]], hint: str) -> list[dict[str, Any]]:
    from .release_evidence import eligible

    matches = [row for row in sources if eligible(target, row)]
    if hint and not _EP.search(hint):
        matches.sort(key=lambda row: hint.casefold() not in str(row.get("label")).casefold())
    return matches


def card_candidates(proposal: dict[str, Any], sources: list[dict[str, str]], terms: list[str]) -> list[dict[str, str]]:
    if not proposal.get("target_scope"):
        return sources
    from .release_evidence import eligible

    proposal["target_scope"]["aliases"] = terms[1:]
    target = DownloadTarget(**proposal["target_scope"])
    return [
        source
        for source in sources
        if not classify_release(source.get("label", ""))["is_raw"] and eligible(target, source)
    ]


def bind_card(item: dict[str, Any], request: str) -> None:
    from dataclasses import asdict

    title = item["title"]
    try:
        target = DownloadTarget.resolve(title, {}, request, "", item.pop("_total", None))
    except ValueError:
        item["_ambiguous_scope"] = True
        return
    item["_target_season"] = target.season
    item["_target_scope"] = asdict(target)


def trial_card(service: Any, proposal: dict[str, Any], sources: list[dict[str, str]]) -> list[dict[str, str]]:
    from .builtin_tools import trial_ranked
    from .contracts import AgentToolContext

    target = DownloadTarget(**proposal["target_scope"])
    outcome = trial_ranked(
        AgentToolContext(runtime=service.runtime, seen={}, service=service),
        sources,
        proposal["title"],
        target.season,
        sources,
        target.episode is None,
        target=target,
    )
    if not outcome.get("ok"):
        raise ValueError(outcome.get("error") or "试种未成功")
    return [next(row for row in sources if row["url"] == outcome["selected_url"])]


def same_scope(item: dict[str, Any], label: str) -> bool:
    scope = item.get("_target_scope") or item.get("target_scope")
    if scope:
        return DownloadTarget(**scope).overlaps(label)
    season = item.get("target_season") or season_of(str(item.get("title") or ""))
    return not season or season_of(label) in (None, season)


def duplicate_guard(runtime: Any, proposal: dict[str, Any]) -> str:
    key = _normalized(_base_work_title(str(proposal.get("title") or "")))
    if len(key) < 2:
        return ""
    try:
        existing = runtime.downloads.qb.torrents() or []
    except InterruptedError:
        raise
    except Exception:
        return ""
    for row in existing:
        name = str(row.get("name") or "")
        scope = proposal.get("target_scope")
        matches = key in _normalized(name) or (scope and DownloadTarget(**scope).identity(name))
        if matches and same_scope(proposal, name):
            return "同一作品已存在相同范围的下载任务，请先核对现有任务。"
    return ""


def files_conflict(target: DownloadTarget, label: str, files: list[dict[str, Any]]) -> bool:
    """Only contradict a release if the video list supplies unambiguous evidence."""
    from ..rules.video_extras import video_extra

    videos = []
    for row in files:
        name = str(row.get("name") or row.get("path") or "").split("/")[-1]
        if not video_extra(name) and re.search(r"\.(mkv|mp4|avi|webm|m4v|ts|m2ts)$", name, re.I):
            videos.append(name.rsplit(".", 1)[0])
    if not videos:
        return False
    numbers: set[float] = set()
    for stem in videos:
        if (
            film.movie(target.title)
            and film.ordinals(stem)
            and film.ordinals(target.title)
            and film.ordinals(stem) != film.ordinals(target.title)
        ):
            return True
        if season_numbers(stem) - {target.season}:
            return True
        number = classify_release(stem)["episode"]
        if re.fullmatch(r"\d{1,3}(?:\.\d+)?", stem):
            number = float(stem)
        if number is not None:
            numbers.add(number)
    if len(numbers) != len(videos):
        return False
    if target.episode is not None:
        return numbers != {target.episode}
    info = classify_release(label)
    if info["scope"] != "batch":
        return False
    end = target.total or (int(info["episode_span"].split("-")[1]) if info["episode_span"] else None)
    return bool(end and (end > len(numbers) or not set(range(1, end + 1)).issubset(numbers)))


def qb_conflict(qb: Any, key: str, target: DownloadTarget, label: str) -> bool:
    try:
        files = qb.torrent_files(key)
    except InterruptedError:
        raise
    except Exception:
        return False
    return files_conflict(target, label, files or [])


def select_card(
    service: Any, proposal: dict[str, Any], candidates: list[dict[str, str]], terms: list[str], season: int | None
) -> tuple[list[dict[str, str]], bool]:
    scope = proposal.get("target_scope")
    if scope:
        return select_download_candidates(
            service,
            card_candidates(proposal, candidates, terms),
            terms,
            season=scope["season"],
            want_batch=scope["episode"] is None,
        )
    # Previously issued proposals still use direct submission, one source per episode.
    selected = service._select_sources(candidates, terms, target_season=season)
    if not selected and season is not None:
        selected = service._select_sources(candidates, terms, target_season=season, allow_collections=True)
    if selected:
        return selected, False
    selected = service._select_sources(
        candidates, terms, target_season=season, allow_collections=season is not None, relax_720p=True
    )
    return selected, bool(selected)
