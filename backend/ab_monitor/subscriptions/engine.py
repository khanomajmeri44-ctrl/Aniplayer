"""Project-owned RSS polling engine with shadow-first behaviour.

Shadow mode (the default) computes decisions and writes only a bounded cache
summary. Live mode adds new episodes through the existing guarded qB channel
and records them in ``subscription_torrent`` under the engine id namespace.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError

from ..capabilities.cache import MetadataCache
from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..repositories.models import MetaEntry, SubscriptionBangumi, SubscriptionRss, SubscriptionTorrent
from ..repositories.state import StateRepository
from ..rules.sources import ab_filter_values, filter_matches_title, source_quality_score
from ..rules.torrent_metadata import index_qb_tasks, lookup_qb_task
from .store import (
    ENGINE_ID_BASE,
    SqliteSubscriptionStore,
    bangumi_values,
    rss_values,
)
from .title_parser import ParsedRelease, parse_release_title

LOG = logging.getLogger("ab_monitor.subscription_engine")
NAMESPACE = "subscription_engine"
ENGINE_ID_META_KEY = "subscription_engine.next_id"
SEEN_TTL_SECONDS = 30 * 24 * 3600
SEEN_LIMIT = 1000
PARSE_RETRY_SECONDS = 3600
SUBMIT_RETRY_SECONDS = 1800
STATUS_SAMPLE_LIMIT = 8
DEFAULT_POLL_SECONDS = 600
MIN_POLL_SECONDS = 300


def _fingerprint(item: dict[str, Any]) -> str:
    raw = (
        str(item.get("hash") or "").strip().lower()
        or str(item.get("url") or "").strip()
        or str(item.get("name") or "").strip()
        or str(item.get("guid") or "").strip()
    )
    return hashlib.sha256(raw.encode("utf-8", "ignore")).hexdigest()[:24]


def _allocate_in_session(db: Any, count: int) -> list[int]:
    row = db.get(MetaEntry, ENGINE_ID_META_KEY)
    try:
        current = int(row.value) if row else ENGINE_ID_BASE - 1
    except (TypeError, ValueError):
        current = ENGINE_ID_BASE - 1
    # A restored/mixed state can contain engine rows written before the
    # counter existed; never reuse an id that is already present.
    existing_max = max(
        db.scalar(select(func.max(SubscriptionBangumi.id))) or 0,
        db.scalar(select(func.max(SubscriptionRss.id))) or 0,
        db.scalar(select(func.max(SubscriptionTorrent.id))) or 0,
    )
    current = max(current, int(existing_max))
    first = max(current + 1, ENGINE_ID_BASE)
    ids = [first + offset for offset in range(count)]
    db.execute(
        sqlite_insert(MetaEntry)
        .values(key=ENGINE_ID_META_KEY, value=str(ids[-1]))
        .on_conflict_do_update(index_elements=[MetaEntry.key], set_={"value": str(ids[-1])})
    )
    return ids


def allocate_engine_ids(
    repository: StateRepository,
    count: int = 1,
    *,
    execution: ExecutionControl | None = None,
) -> list[int]:
    """Allocate monotonic ids in the reserved engine namespace (>= 1e9)."""
    control = execution if execution is not None else ContextExternalExecution()
    control.checkpoint()
    for attempt in range(3):
        try:
            with repository.session() as db, db.begin():
                return _allocate_in_session(db, max(1, int(count)))
        except OperationalError:
            if attempt >= 2:
                raise
            control.wait(0.05 * (attempt + 1))
    raise RuntimeError("engine id allocation failed")


def save_local_subscription(
    store: SqliteSubscriptionStore,
    rss: dict[str, Any],
    bangumi: dict[str, Any],
    *,
    execution: ExecutionControl | None = None,
) -> dict[str, Any]:
    """Atomically persist one subscription in the project-owned tables.

    The RSS URL is the idempotency key. Existing rows win, so a retried job
    returns the same ``rss_id`` as the original submit.
    """
    control = execution if execution is not None else store.execution
    control.checkpoint()
    url = str(rss.get("url") or "").strip()
    if not url:
        raise ValueError("local subscription needs an RSS url")
    with store.repository.session() as db, db.begin():
        existing_payload = db.scalars(
            select(SubscriptionRss.payload_json)
            .where(SubscriptionRss.url == url)
            .order_by(SubscriptionRss.id)
            .limit(1)
        ).first()
        if existing_payload:
            existing = json.loads(existing_payload)
            return {
                "status": True,
                "subscribed": True,
                "already_subscribed": True,
                "local": True,
                "rss_id": existing.get("id"),
                "msg_zh": "该 RSS 已保存到本地订阅库，已按幂等成功处理。",
                "msg_en": "This RSS already exists in the local subscription store; handled as an idempotent success.",
            }
        ids = _allocate_in_session(db, 2)
        rss_row = {**rss, "id": ids[0]}
        bangumi_row = {**bangumi, "id": ids[1], "rss_link": bangumi.get("rss_link") or url}
        db.execute(
            sqlite_insert(SubscriptionRss).values(rss_values(rss_row)).on_conflict_do_update(
                index_elements=[SubscriptionRss.id],
                set_={key: value for key, value in rss_values(rss_row).items() if key != "id"},
            )
        )
        db.execute(
            sqlite_insert(SubscriptionBangumi).values(bangumi_values(bangumi_row)).on_conflict_do_update(
                index_elements=[SubscriptionBangumi.id],
                set_={key: value for key, value in bangumi_values(bangumi_row).items() if key != "id"},
            )
        )
        control.checkpoint()
        return {
            "status": True,
            "subscribed": True,
            "already_subscribed": False,
            "local": True,
            "rss_id": ids[0],
            "bangumi_id": ids[1],
            "msg_zh": "订阅已保存到本地订阅库。",
            "msg_en": "Subscription saved to the local subscription store.",
        }


class SubscriptionEngine:
    def __init__(
        self,
        *,
        store: SqliteSubscriptionStore,
        feed: Callable[..., list[dict[str, Any]]],
        add_source: Callable[..., Any],
        save_paths_match: Callable[[object, str], bool],
        confirm_submission: Callable[[str, str], dict[str, Any] | None],
        settings: Callable[[], dict[str, Any]],
        cache: MetadataCache,
        torrents: Callable[[], list[dict[str, Any]]] | None = None,
        clock: Callable[[], float] = time.time,
        execution: ExecutionControl | None = None,
    ) -> None:
        self.store = store
        self.repository = store.repository
        self.feed = feed
        self.add_source = add_source
        self.save_paths_match = save_paths_match
        self.confirm_submission = confirm_submission
        self.settings = settings
        self.cache = cache
        self.torrents = torrents if torrents is not None else (lambda: [])
        self.clock = clock
        self.execution = execution if execution is not None else ContextExternalExecution()

    def enabled(self) -> bool:
        return bool(self.settings().get("subscription_engine_enabled"))

    def dry_run(self) -> bool:
        return bool(self.settings().get("subscription_engine_dry_run", True))

    def poll_interval_seconds(self) -> int:
        try:
            value = int(self.settings().get("rss_poll_interval_seconds", DEFAULT_POLL_SECONDS))
        except (TypeError, ValueError):
            return DEFAULT_POLL_SECONDS
        return max(MIN_POLL_SECONDS, value)

    def _cache_get(self, key: str, ttl: int) -> Any:
        try:
            return self.cache.get(NAMESPACE, key, ttl)
        except Exception:
            return None

    def _cache_set(self, key: str, value: Any) -> None:
        try:
            self.cache.set(NAMESPACE, key, value)
        except Exception:
            LOG.debug("subscription engine cache write failed key=%s", key, exc_info=True)

    def _retry_blocked(self, kind: str, rss_key: str, fingerprint: str) -> bool:
        ttl = PARSE_RETRY_SECONDS if kind == "parse" else SUBMIT_RETRY_SECONDS
        return self._cache_get(f"retry:{kind}:{rss_key}:{fingerprint}", ttl) is not None

    def _mark_retry(self, kind: str, rss_key: str, fingerprint: str) -> None:
        self._cache_set(f"retry:{kind}:{rss_key}:{fingerprint}", int(self.clock()))

    def _remember(self, seen: dict[str, int], *fingerprints: str) -> None:
        stamp = int(self.clock())
        for fingerprint in fingerprints:
            if fingerprint:
                seen[fingerprint] = stamp

    def _flush_seen(self, rss_key: str, seen: dict[str, int]) -> None:
        if len(seen) > SEEN_LIMIT:
            cutoff = sorted(seen.items(), key=lambda entry: entry[1])[: len(seen) - SEEN_LIMIT]
            for key, _stamp in cutoff:
                seen.pop(key, None)
        self._cache_set(f"seen:{rss_key}", seen)

    def _active_subscriptions(self) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
        rss_by_url = {
            str(row.get("url") or "").strip(): row
            for row in self.store.rss_items()
            if str(row.get("url") or "").strip()
        }
        subscriptions: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
        seen_urls: set[str] = set()
        for bangumi in self.store.bangumi_items():
            url = str(bangumi.get("rss_link") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            subscriptions.append((bangumi, rss_by_url.get(url)))
        return subscriptions

    def _known_torrents(self) -> tuple[set[str], set[str], set[tuple[str, int | None]]]:
        hashes: set[str] = set()
        urls: set[str] = set()
        names: set[tuple[str, int | None]] = set()
        for row in self.store.torrent_items():
            info_hash = str(row.get("hash") or "").strip().lower()
            if info_hash:
                hashes.add(info_hash)
            url = str(row.get("url") or "").strip()
            if url:
                urls.add(url)
            name = str(row.get("name") or "").strip()
            if name:
                rss_id = row.get("rss_id")
                names.add((name, int(rss_id) if rss_id is not None else None))
        return hashes, urls, names

    def _write_torrent(
        self,
        *,
        bangumi: dict[str, Any],
        rss: dict[str, Any] | None,
        parsed: ParsedRelease,
        episode: int | float,
        item: dict[str, Any],
        save_path: str,
        qb_id: str | None = None,
    ) -> dict[str, Any]:
        ids = allocate_engine_ids(self.repository, 1, execution=self.execution)
        label = parsed.episode_label if parsed.episode_kind == "sp" else f"{episode:g}"
        row = {
            "id": ids[0],
            "bangumi_id": int(bangumi["id"]),
            "rss_id": int(rss["id"]) if rss and rss.get("id") is not None else None,
            "episode": episode,
            "episode_kind": parsed.episode_kind,
            "episode_label": label,
            "hash": str(item.get("hash") or "").lower() or None,
            "name": str(item.get("name") or ""),
            "url": item.get("url"),
            "magnet": item.get("magnet"),
            "save_path": save_path,
            "pubdate": item.get("pubdate"),
            "added": True,
            "deleted": False,
            "engine": True,
            "created_at": int(self.clock()),
        }
        if qb_id:
            row["qb_hash"] = qb_id
        self.store.upsert_torrent(row)
        return row

    def run_once(self) -> dict[str, Any]:
        if not self.enabled():
            return {"status": "disabled"}
        shadow = self.dry_run()
        hashes, urls, names = self._known_torrents()
        subscriptions = self._active_subscriptions()
        polled = new_episodes = submitted = skipped = parse_failures = errors = feeds = 0
        samples: list[dict[str, Any]] = []
        qb_tasks: dict[str, dict[str, Any] | None] | None = None

        def existing_qb_task(info_hash: str) -> dict[str, Any] | None:
            nonlocal qb_tasks
            if qb_tasks is None:
                qb_tasks = index_qb_tasks(self.torrents())
            return lookup_qb_task(qb_tasks, info_hash)

        def sample(**fields: Any) -> None:
            if len(samples) < STATUS_SAMPLE_LIMIT:
                samples.append(fields)

        for bangumi, rss in subscriptions:
            self.execution.checkpoint()
            url = str(bangumi.get("rss_link") or "").strip()
            rss_key = str(rss.get("id")) if rss and rss.get("id") is not None else url
            parser = str((rss or {}).get("parser") or "").strip().lower()
            purpose = "general" if parser in {"rss", "general"} else "mikan"
            try:
                items = self.feed(url, force_refresh=False, purpose=purpose)
            except InterruptedError:
                raise
            except Exception as exc:
                errors += 1
                sample(rss_id=rss.get("id") if rss else None, rss=url, decision="error",
                       reason=f"feed: {type(exc).__name__}: {exc}"[:240])
                continue
            feeds += 1
            items = items if isinstance(items, list) else []
            polled += len(items)
            seen = self._cache_get(f"seen:{rss_key}", SEEN_TTL_SECONDS)
            seen = dict(seen) if isinstance(seen, dict) else {}
            filters = ab_filter_values(bangumi.get("filter"))
            try:
                offset = int(bangumi.get("episode_offset") or 0)
            except (TypeError, ValueError):
                offset = 0
            save_path = str(bangumi.get("save_path") or "")
            rss_id = int(rss["id"]) if rss and rss.get("id") is not None else None
            # 同集多版本(如 720p ABEMA 与 1080p B-Global 同时在 RSS 里): 按画质/语言
            # 评分先择出每集最优候选, 避免同集被重复提交多个清晰度版本。
            best_by_episode: dict[tuple[str, int | float], tuple[float, str, dict[str, Any], ParsedRelease, int | float]] = {}
            duplicates_by_episode: dict[tuple[str, int | float], list[str]] = {}
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "")
                fingerprint = _fingerprint(item)
                if fingerprint in seen:
                    skipped += 1
                    continue
                try:
                    parsed = parse_release_title(name)
                except Exception as exc:
                    if self._retry_blocked("parse", rss_key, fingerprint):
                        skipped += 1
                        continue
                    parse_failures += 1
                    self._mark_retry("parse", rss_key, fingerprint)
                    sample(rss_id=rss_id, rss=url, title=name[:160], decision="parse_failed",
                           reason=f"{type(exc).__name__}: {exc}"[:240])
                    continue
                if parsed.is_collection:
                    skipped += 1
                    self._remember(seen, fingerprint)
                    continue
                if parsed.is_extra:
                    skipped += 1
                    self._remember(seen, fingerprint)
                    continue
                if parsed.episode is None or parsed.episode <= 0:
                    if self._retry_blocked("parse", rss_key, fingerprint):
                        skipped += 1
                        continue
                    parse_failures += 1
                    self._mark_retry("parse", rss_key, fingerprint)
                    sample(rss_id=rss_id, rss=url, title=name[:160], decision="parse_failed")
                    continue
                if filters and any(filter_matches_title(name, value) for value in filters):
                    skipped += 1
                    self._remember(seen, fingerprint)
                    continue
                info_hash = str(item.get("hash") or "").strip().lower()
                item_url = str(item.get("url") or "").strip()
                pair = (name, rss_id)
                if (info_hash and info_hash in hashes) or (item_url and item_url in urls) or pair in names:
                    skipped += 1
                    self._remember(seen, fingerprint)
                    continue
                episode: int | float = parsed.episode
                if parsed.episode_kind != "sp":
                    episode = parsed.episode + offset
                if episode <= 0:
                    skipped += 1
                    self._remember(seen, fingerprint)
                    continue
                ep_key = (parsed.episode_kind, episode)
                score = source_quality_score(item)
                existing_best = best_by_episode.get(ep_key)
                if existing_best is None:
                    best_by_episode[ep_key] = (score, fingerprint, item, parsed, episode)
                elif score > existing_best[0]:
                    duplicates_by_episode.setdefault(ep_key, []).append(existing_best[1])
                    best_by_episode[ep_key] = (score, fingerprint, item, parsed, episode)
                    skipped += 1
                else:
                    duplicates_by_episode.setdefault(ep_key, []).append(fingerprint)
                    skipped += 1
            for ep_key, (_score, fingerprint, item, parsed, episode) in best_by_episode.items():
                name = str(item.get("name") or "")
                info_hash = str(item.get("hash") or "").strip().lower()
                item_url = str(item.get("url") or "").strip()
                pair = (name, rss_id)
                extra_fps = duplicates_by_episode.get(ep_key) or []
                if not shadow:
                    if self._retry_blocked("submit", rss_key, fingerprint):
                        skipped += 1
                        continue
                    if info_hash:
                        try:
                            existing = existing_qb_task(info_hash)
                            if existing is not None:
                                if not self.save_paths_match(existing.get("save_path"), save_path):
                                    raise ValueError("qB 中的同哈希任务无法确认属于此订阅的保存目录")
                                existing = self.confirm_submission(info_hash, save_path)
                        except InterruptedError:
                            raise
                        except Exception as exc:
                            errors += 1
                            self._mark_retry("submit", rss_key, fingerprint)
                            sample(rss_id=rss_id, rss=url, title=name[:160], episode=episode,
                                   decision="error", reason=f"qb: {type(exc).__name__}: {exc}"[:240])
                            continue
                        if existing is not None:
                            try:
                                self._write_torrent(
                                    bangumi=bangumi, rss=rss, parsed=parsed, episode=episode,
                                    item=item, save_path=save_path,
                                    qb_id=str(existing["hash"]).lower(),
                                )
                            except InterruptedError:
                                raise
                            except Exception as exc:
                                errors += 1
                                self._remember(seen, fingerprint, *extra_fps)
                                sample(rss_id=rss_id, rss=url, title=name[:160], episode=episode,
                                       decision="error", reason=f"store: {type(exc).__name__}: {exc}"[:240])
                                continue
                            skipped += 1
                            self._remember(seen, fingerprint, *extra_fps)
                            sample(rss_id=rss_id, rss=url, title=name[:160], episode=episode,
                                   decision="already_in_qb")
                            continue
                new_episodes += 1
                if not save_path:
                    errors += 1
                    self._mark_retry("submit", rss_key, fingerprint)
                    sample(rss_id=rss_id, rss=url, title=name[:160], episode=episode,
                           decision="error", reason="subscription has no save_path")
                    continue
                if shadow:
                    self._remember(seen, fingerprint, *extra_fps)
                    sample(rss_id=rss_id, rss=url, title=name[:160], episode=episode,
                           decision="download", mode="shadow")
                    continue
                try:
                    submitted_source = self.add_source(
                        source_url=item.get("url"),
                        magnet=item.get("magnet"),
                        title=name,
                        info_hash=info_hash or None,
                        save_path=save_path,
                    )
                    submitted_hash = (submitted_source or {}).get("hash", info_hash)
                    confirmed = self.confirm_submission(submitted_hash, save_path) if submitted_hash else None
                    if submitted_hash and confirmed is None:
                        raise RuntimeError("qB 暂未列出提交的任务，等待下次轮询确认")
                except InterruptedError:
                    raise
                except Exception as exc:
                    errors += 1
                    self._mark_retry("submit", rss_key, fingerprint)
                    sample(rss_id=rss_id, rss=url, title=name[:160], episode=episode,
                           decision="error", reason=f"{type(exc).__name__}: {exc}"[:240])
                    continue
                try:
                    row = self._write_torrent(
                        bangumi=bangumi, rss=rss, parsed=parsed, episode=episode,
                        item={**item, "hash": submitted_hash}, save_path=save_path,
                        qb_id=str(confirmed["hash"]).lower() if confirmed is not None else None,
                    )
                except InterruptedError:
                    raise
                except Exception as exc:
                    errors += 1
                    # qB already accepted the task: remember it so a store failure
                    # cannot duplicate the download on the next poll.
                    self._remember(seen, fingerprint, *extra_fps)
                    sample(rss_id=rss_id, rss=url, title=name[:160], episode=episode,
                           decision="error", reason=f"store: {type(exc).__name__}: {exc}"[:240])
                    continue
                submitted += 1
                self._remember(seen, fingerprint, *extra_fps)
                hashes.update(value for value in (info_hash, submitted_hash) if value)
                if item_url:
                    urls.add(item_url)
                names.add(pair)
                sample(rss_id=rss_id, rss=url, title=name[:160], episode=episode,
                       decision="submitted", torrent_id=row["id"], mode="live")
            self._flush_seen(rss_key, seen)
        summary = {
            "status": "ok" if not errors else "with_errors",
            "mode": "shadow" if shadow else "live",
            "subscriptions": len(subscriptions),
            "feeds": feeds,
            "polled": polled,
            "new_episodes": new_episodes,
            "submitted": submitted,
            "skipped": skipped,
            "parse_failures": parse_failures,
            "errors": errors,
            "samples": samples,
            "generated_at": int(self.clock()),
        }
        self._cache_set("last", summary)
        return summary
