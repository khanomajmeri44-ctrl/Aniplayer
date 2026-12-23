"""Independent Bangumi metadata service.

领域规则归本服务所有: 缓存命名空间与 TTL、stale-while-revalidate 单飞刷新、
失败退避、错误分类(可重试与否)、结果规范化。Provider 负责请求构造与解析;
网络/缓存/配置/时钟/执行控制全部经 ports 注入, 本模块不依赖旧核心。

行为基线: tests/fixtures/metadata_parity_transcript.json 由迁移前的旧
BangumiClient 捕获, 本实现必须逐字节复现(见 tests/test_metadata_domain.py)。
"""
from __future__ import annotations

import json
import ssl
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from contextvars import copy_context
from typing import Any

from .contracts import (
    CALENDAR_CACHE_KEY,
    CREDITS_TTL_SECONDS,
    NAMESPACE_CALENDAR,
    NAMESPACE_CHARACTERS,
    NAMESPACE_EPISODES,
    NAMESPACE_PERSON,
    NAMESPACE_PERSON_CHARACTERS,
    NAMESPACE_PERSON_SEARCH,
    NAMESPACE_PERSON_SUBJECTS,
    NAMESPACE_RELATED_SUBJECTS,
    NAMESPACE_SEARCH,
    NAMESPACE_SEARCH_BY_TAG,
    NAMESPACE_SUBJECT_PERSONS,
    NAMESPACE_SUBJECTS,
    PERSON_TTL_SECONDS,
    TAG_SEARCH_MAX_TAGS,
)
from .ports import BangumiConfiguration, Clock, MetadataCache, MetadataExecution, MetadataNetwork, SystemClock
from .provider import BANGUMI_USER_AGENT, BangumiProvider

SWR_FAILURE_BACKOFF_SECONDS = 60.0


class BangumiMetadataService:
    """Caching, refresh, single-flight and error policy for Bangumi metadata."""

    def __init__(
        self,
        *,
        cache: MetadataCache,
        configuration: BangumiConfiguration,
        network: MetadataNetwork,
        execution: MetadataExecution,
        clock: Clock | None = None,
        provider: BangumiProvider | None = None,
    ) -> None:
        self.cache = cache
        self.configuration = configuration
        self.network = network
        self.execution = execution
        self.clock: Clock = clock if clock is not None else SystemClock()
        self.provider = provider if provider is not None else BangumiProvider(self.request_json)
        self._swr_lock = threading.Lock()
        self._swr_inflight: set[str] = set()
        self._swr_failed_at: dict[str, float] = {}
        self._swr_closed = False
        self._swr_threads: set[threading.Thread] = set()

    def _cache_value(self, namespace: str, key: str, value: Any) -> None:
        # The cache port has no task knowledge. Ownership protection belongs to
        # this domain's explicit execution capability, including after parsing.
        self.execution.commit(lambda: self.cache.set(namespace, key, value))

    # ---------------------------------------------------------------- transport

    @staticmethod
    def is_retryable(exc: BaseException) -> bool:
        if isinstance(exc, urllib.error.HTTPError):
            return exc.code == 429 or exc.code >= 500
        return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ssl.SSLError))

    def request_json(self, method: str, path: str, body: Any | None = None) -> Any:
        url = self.configuration.api_base + path
        data = None
        headers = {"User-Agent": BANGUMI_USER_AGENT, "Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        attempts = max(self.configuration.retries, 1)
        last_exc: BaseException | None = None
        for attempt in range(attempts):
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                self.execution.checkpoint()
                with self.network.open(request, purpose="bangumi", timeout=self.network.timeout_seconds) as response:
                    raw = response.read()
                self.execution.checkpoint()
                return json.loads(raw.decode("utf-8", "replace"))
            except InterruptedError:
                raise
            except Exception as exc:
                # Cancellation/lease loss wins even on the final failed read,
                # before stale fallback or SWR provider-failure bookkeeping.
                self.execution.checkpoint()
                last_exc = exc
                if not self.is_retryable(exc):
                    raise
            if attempt >= attempts - 1:
                if last_exc is not None:
                    raise last_exc
                raise RuntimeError("Bangumi request failed without error")
            self.execution.wait(self.configuration.retry_delay_seconds * (attempt + 1))
        raise RuntimeError(f"Bangumi request failed: {last_exc}")

    # --------------------------------------------------------------------- swr

    def _spawn_stale_refresh(self, tag: str, refresh: Callable[[], Any]) -> None:
        """后台刷新过期缓存(stale-while-revalidate): 单飞去重, 失败记 60s 退避。

        同步拉取 api.bgm.tv 最坏可阻塞 ~40s(12s 超时 x 3 重试+递增退避),
        详情页/媒体库的请求不能陪等, 过期一律先回旧值再由守护线程刷新。
        copy_context 保留调用方的执行上下文, 取消/停止语义跟随原请求。
        """
        with self._swr_lock:
            if self._swr_closed or tag in self._swr_inflight:
                return
            failed_at = self._swr_failed_at.get(tag)
            if failed_at is not None and self.clock.time() - failed_at < SWR_FAILURE_BACKOFF_SECONDS:
                return
            self._swr_inflight.add(tag)

        def worker() -> None:
            try:
                refresh()
            except InterruptedError:
                # A canceled/lost generation is an expected daemon exit, not a
                # provider failure or an unhandled thread exception.
                return
            except Exception:
                with self._swr_lock:
                    self._swr_failed_at[tag] = self.clock.time()
            finally:
                with self._swr_lock:
                    self._swr_inflight.discard(tag)
                    self._swr_threads.discard(threading.current_thread())

        thread = threading.Thread(target=copy_context().run, args=(worker,), daemon=True, name=f"bgm-swr-{tag}")
        with self._swr_lock:
            if self._swr_closed:
                self._swr_inflight.discard(tag)
                return
            self._swr_threads.add(thread)
            try:
                thread.start()
            except BaseException:
                self._swr_threads.discard(thread)
                self._swr_inflight.discard(tag)
                raise

    def close(self) -> None:
        """Stop spawning refreshes and join every refresh this owner started."""
        with self._swr_lock:
            self._swr_closed = True
            threads = tuple(self._swr_threads)
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join()

    # ----------------------------------------------------------------- search

    def search_subject(
        self, query: str, force_refresh: bool = False, types: list[int] | None = None
    ) -> dict[str, Any] | None:
        query = query.strip()
        if not query:
            return None
        cache_key = query if types is None else json.dumps([query, types], ensure_ascii=False)
        cached: dict[str, Any] | None = None if force_refresh else self.cache.get(NAMESPACE_SEARCH, cache_key, self.configuration.cache_ttl_seconds)
        if cached is not None:
            return cached
        try:
            value = self.provider.search_subject(query, types=types)
        except InterruptedError:
            raise
        except Exception:
            stale: dict[str, Any] | None = self.cache.get_any(NAMESPACE_SEARCH, cache_key)
            if stale is not None:
                return stale
            raise
        self._cache_value(NAMESPACE_SEARCH, cache_key, value)
        return value

    def search_subjects_by_tag(
        self,
        keyword: str,
        tags: list[str],
        year_from: int | None = None,
        year_to: int | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any] | None:
        """Subject search filtered by tags and optionally an air-date window.

        标签是 Bangumi 上表达"题材/氛围"的一级维度, 关键词搜索覆盖不了
        "日常系+搞笑、近三年"这类组合条件。注: v0 搜索的 air_dates/sort
        参数实测不生效, 年份窗口在结果侧过滤(多取一些再筛)。
        """
        clean_tags = [str(tag).strip() for tag in tags if str(tag).strip()][:TAG_SEARCH_MAX_TAGS]
        if not clean_tags:
            return None
        clean_keyword = keyword.strip()
        cache_key = json.dumps(
            {"keyword": clean_keyword, "tags": clean_tags, "from": year_from, "to": year_to},
            ensure_ascii=False,
            sort_keys=True,
        )
        cached: dict[str, Any] | None = None if force_refresh else self.cache.get(NAMESPACE_SEARCH_BY_TAG, cache_key, self.configuration.cache_ttl_seconds)
        if cached is not None:
            return cached
        try:
            value = self.provider.search_subjects_by_tag(clean_keyword, clean_tags)
        except InterruptedError:
            raise
        except Exception:
            stale: dict[str, Any] | None = self.cache.get_any(NAMESPACE_SEARCH_BY_TAG, cache_key)
            if stale is not None:
                return stale
            raise
        result = self.provider.normalize_tag_search(value, year_from, year_to)
        self._cache_value(NAMESPACE_SEARCH_BY_TAG, cache_key, result)
        return result

    def search_persons(self, query: str, force_refresh: bool = False) -> dict[str, Any] | None:
        query = query.strip()
        if not query:
            return None
        cache_key = query
        cached: dict[str, Any] | None = None if force_refresh else self.cache.get(NAMESPACE_PERSON_SEARCH, cache_key, self.configuration.cache_ttl_seconds)
        if cached is not None:
            return cached
        try:
            value = self.provider.search_persons(query)
        except InterruptedError:
            raise
        except Exception:
            stale: dict[str, Any] | None = self.cache.get_any(NAMESPACE_PERSON_SEARCH, cache_key)
            if stale is not None:
                return stale
            raise
        self._cache_value(NAMESPACE_PERSON_SEARCH, cache_key, value)
        return value

    def calendar(self, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Weekly airing calendar (open API), one entry per weekday."""
        cached: list[dict[str, Any]] | None = None if force_refresh else self.cache.get(NAMESPACE_CALENDAR, CALENDAR_CACHE_KEY, self.configuration.cache_ttl_seconds)
        if cached is not None:
            return cached if isinstance(cached, list) else []
        try:
            value = self.provider.calendar()
        except InterruptedError:
            raise
        except Exception:
            stale: list[dict[str, Any]] | None = self.cache.get_any(NAMESPACE_CALENDAR, CALENDAR_CACHE_KEY)
            if stale is not None:
                return stale if isinstance(stale, list) else []
            raise
        result = value if isinstance(value, list) else []
        self._cache_value(NAMESPACE_CALENDAR, CALENDAR_CACHE_KEY, result)
        return result

    # --------------------------------------------------------------- subjects

    def subject(self, subject_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
        key = str(subject_id)
        cached: dict[str, Any] | None = None if force_refresh else self.cache.get(NAMESPACE_SUBJECTS, key, self.configuration.cache_ttl_seconds)
        if cached is not None:
            return cached
        stale: dict[str, Any] | None = None if force_refresh else self.cache.get_any(NAMESPACE_SUBJECTS, key)
        if isinstance(stale, dict):
            self._spawn_stale_refresh(f"subjects:{key}", lambda: self._refresh_subject_now(subject_id))
            return stale
        try:
            return self._refresh_subject_now(subject_id)
        except InterruptedError:
            raise
        except Exception:
            fallback: dict[str, Any] | None = self.cache.get_any(NAMESPACE_SUBJECTS, key)
            if fallback is not None:
                return fallback
            raise

    def _refresh_subject_now(self, subject_id: int) -> dict[str, Any]:
        value = self.provider.subject(subject_id)
        self._cache_value(NAMESPACE_SUBJECTS, str(subject_id), value)
        return value

    def episodes(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        key = str(subject_id)
        cached: list[dict[str, Any]] | None = None if force_refresh else self.cache.get(NAMESPACE_EPISODES, key, self.configuration.cache_ttl_seconds)
        if cached is not None:
            return cached
        stale: list[dict[str, Any]] | None = None if force_refresh else self.cache.get_any(NAMESPACE_EPISODES, key)
        if isinstance(stale, list):
            if self.configuration.fetch_episode_detail:
                self._spawn_stale_refresh(f"episodes:{key}", lambda: self._refresh_episodes_now(subject_id))
            return stale

        if not self.configuration.fetch_episode_detail:
            # A forced catalog rebuild must not discard a usable episode cache
            # just because external fetching is disabled.
            cached_fallback: list[dict[str, Any]] | None = self.cache.get_any(NAMESPACE_EPISODES, key)
            return cached_fallback if isinstance(cached_fallback, list) else []
        try:
            return self._refresh_episodes_now(subject_id)
        except InterruptedError:
            raise
        except Exception:
            fallback: list[dict[str, Any]] | None = self.cache.get_any(NAMESPACE_EPISODES, key)
            if fallback is not None:
                return fallback
            raise

    def _refresh_episodes_now(self, subject_id: int) -> list[dict[str, Any]]:
        all_items = self.provider.episodes(subject_id)
        if not all_items:
            # A transient empty 200 response must not overwrite a known episode
            # list; otherwise the whole catalog loses official numbering until
            # the next successful fetch.
            previous: list[dict[str, Any]] | None = self.cache.get_any(
                NAMESPACE_EPISODES, str(subject_id)
            )
            if isinstance(previous, list) and previous:
                return previous
        self._cache_value(NAMESPACE_EPISODES, str(subject_id), all_items)
        return all_items

    def related_subjects(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Related subjects (sequels, side stories, similar works) of a subject.

        相似推荐的关键检索入口: 关键词搜索无法回答"氛围相近",
        只有从种子作品的相关关系出发才能扩展出真正的相似候选。
        """
        key = str(subject_id)
        cached = None if force_refresh else self.cache.get(NAMESPACE_RELATED_SUBJECTS, key, self.configuration.cache_ttl_seconds)
        if cached is not None:
            return cached if isinstance(cached, list) else []
        try:
            value = self.provider.related_subjects(subject_id)
        except InterruptedError:
            raise
        except Exception:
            stale = self.cache.get_any(NAMESPACE_RELATED_SUBJECTS, key)
            if stale is not None:
                return stale if isinstance(stale, list) else []
            raise
        result = value if isinstance(value, list) else []
        self._cache_value(NAMESPACE_RELATED_SUBJECTS, key, result)
        return result

    def cached_related_subjects(self, subject_id: int) -> list[dict[str, Any]] | None:
        """Read related subjects from cache only; catalog projection must not fetch."""
        value = self.cache.get_any(NAMESPACE_RELATED_SUBJECTS, str(subject_id))
        return value if isinstance(value, list) else None

    # ---------------------------------------------------------------- credits

    def characters(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        key = str(subject_id)
        cached = None if force_refresh else self.cache.get(NAMESPACE_CHARACTERS, key, CREDITS_TTL_SECONDS)
        if cached is not None:
            return cached if isinstance(cached, list) else []
        try:
            value = self.provider.characters(subject_id)
        except InterruptedError:
            raise
        except Exception:
            stale = self.cache.get_any(NAMESPACE_CHARACTERS, key)
            if stale is not None:
                return stale if isinstance(stale, list) else []
            raise
        result = value if isinstance(value, list) else []
        self._cache_value(NAMESPACE_CHARACTERS, key, result)
        return result

    def subject_persons(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        key = str(subject_id)
        cached = None if force_refresh else self.cache.get(NAMESPACE_SUBJECT_PERSONS, key, CREDITS_TTL_SECONDS)
        if cached is not None:
            return cached if isinstance(cached, list) else []
        try:
            value = self.provider.subject_persons(subject_id)
        except InterruptedError:
            raise
        except Exception:
            stale = self.cache.get_any(NAMESPACE_SUBJECT_PERSONS, key)
            if stale is not None:
                return stale if isinstance(stale, list) else []
            raise
        result = value if isinstance(value, list) else []
        self._cache_value(NAMESPACE_SUBJECT_PERSONS, key, result)
        return result

    def person(self, person_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
        key = str(person_id)
        cached = None if force_refresh else self.cache.get(NAMESPACE_PERSON, key, PERSON_TTL_SECONDS)
        if cached is not None:
            return cached if isinstance(cached, dict) else None
        try:
            value = self.provider.person(person_id)
        except InterruptedError:
            raise
        except Exception:
            stale = self.cache.get_any(NAMESPACE_PERSON, key)
            if stale is not None:
                return stale if isinstance(stale, dict) else None
            raise
        result = value if isinstance(value, dict) else None
        if result is not None:
            self._cache_value(NAMESPACE_PERSON, key, result)
        return result

    def person_subjects(self, person_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        key = str(person_id)
        cached = None if force_refresh else self.cache.get(NAMESPACE_PERSON_SUBJECTS, key, PERSON_TTL_SECONDS)
        if cached is not None:
            return cached if isinstance(cached, list) else []
        try:
            value = self.provider.person_subjects(person_id)
        except InterruptedError:
            raise
        except Exception:
            stale = self.cache.get_any(NAMESPACE_PERSON_SUBJECTS, key)
            if stale is not None:
                return stale if isinstance(stale, list) else []
            raise
        result = value if isinstance(value, list) else []
        self._cache_value(NAMESPACE_PERSON_SUBJECTS, key, result)
        return result

    def person_characters(self, person_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        key = str(person_id)
        cached = None if force_refresh else self.cache.get(NAMESPACE_PERSON_CHARACTERS, key, PERSON_TTL_SECONDS)
        if cached is not None:
            return cached if isinstance(cached, list) else []
        try:
            value = self.provider.person_characters(person_id)
        except InterruptedError:
            raise
        except Exception:
            stale = self.cache.get_any(NAMESPACE_PERSON_CHARACTERS, key)
            if stale is not None:
                return stale if isinstance(stale, list) else []
            raise
        result = value if isinstance(value, list) else []
        self._cache_value(NAMESPACE_PERSON_CHARACTERS, key, result)
        return result
