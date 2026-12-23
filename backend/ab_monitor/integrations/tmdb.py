from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from ..capabilities.metadata import MetadataExecutionControl, TmdbCapabilities


class TmdbError(RuntimeError):
    pass


class TmdbClient:
    SEARCH_TTL = 7 * 24 * 60 * 60
    DETAIL_TTL = 30 * 24 * 60 * 60
    EXTERNAL_ID_TTL = 365 * 24 * 60 * 60

    def __init__(self, capabilities: TmdbCapabilities,
                 execution: Callable[[], MetadataExecutionControl | None] | None = None):
        self.capabilities = capabilities
        self._execution = execution

    def _control(self) -> MetadataExecutionControl | None:
        return self._execution() if self._execution is not None else None

    def _checkpoint(self) -> None:
        control = self._control()
        if control is not None:
            control.checkpoint()

    def _wait(self, seconds: float) -> None:
        if self._control() is None:
            time.sleep(seconds)
            return
        deadline = time.monotonic() + seconds
        while True:
            self._checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.1, remaining))

    def configuration(self) -> dict[str, Any]:
        raw = self.capabilities.configuration.private_payload().get("metadata") or {}
        return raw if isinstance(raw, dict) else {}

    def enabled(self) -> bool:
        config = self.configuration()
        return bool(config.get("tmdb_enabled") and config.get("tmdb_bearer_token"))

    def _request(self, path: str, params: dict[str, Any] | None = None) -> Any:
        self._checkpoint()
        config = self.configuration()
        token = str(config.get("tmdb_bearer_token") or "").strip()
        if not token:
            raise TmdbError("TMDB Bearer Token 未配置")
        base = str(config.get("tmdb_base_url") or "https://api.themoviedb.org/3").rstrip("/")
        query = urllib.parse.urlencode({key: value for key, value in (params or {}).items() if value not in (None, "")})
        url = f"{base}/{path.lstrip('/')}" + (f"?{query}" if query else "")
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "User-Agent": "AniPlayer/2.0",
            },
        )
        last_error: BaseException | None = None
        for attempt in range(3):
            self._checkpoint()
            try:
                with self.capabilities.network.open(request, purpose="tmdb", timeout=min(20, self.capabilities.network.timeout_seconds)) as response:
                    value = json.loads(response.read(8 * 1024 * 1024).decode("utf-8", "replace"))
                self._checkpoint()
                return value
            except InterruptedError:
                raise
            except urllib.error.HTTPError as exc:
                try:
                    self._checkpoint()
                    if exc.code not in {429, 500, 502, 503, 504}:
                        raise TmdbError(f"TMDB HTTP {exc.code}") from exc
                    last_error = exc
                finally:
                    exc.close()
            except (OSError, TimeoutError, ValueError) as exc:
                last_error = exc
            self._checkpoint()
            if attempt < 2:
                self._wait(0.8 * (attempt + 1))
        raise TmdbError(f"TMDB 请求失败: {type(last_error).__name__}")

    def _cached(self, namespace: str, key: str, ttl: int, loader: Callable[[], Any], force: bool = False) -> Any:
        self._checkpoint()
        if not force:
            cached = self.capabilities.cache.get(namespace, key, ttl)
            if cached is not None:
                return cached
        try:
            value = loader()
        except InterruptedError:
            raise
        except Exception:
            self._checkpoint()
            stale = self.capabilities.cache.get_any(namespace, key)
            if stale is not None:
                return stale
            raise
        self._checkpoint()
        control = self._control()
        if control is None:
            self.capabilities.cache.set(namespace, key, value)
        else:
            control.commit(lambda: self.capabilities.cache.set(namespace, key, value))
        return value

    def search(self, query: str, *, language: str = "zh-CN", year: int | None = None, force: bool = False) -> list[dict[str, Any]]:
        query = query.strip()
        if not query or not self.enabled():
            return []
        del year  # TMDB /search/multi ignores year; avoid fragmenting the cache key.
        key = f"{language}:{query}"
        payload = self._cached(
            "tmdb_search",
            key,
            self.SEARCH_TTL,
            lambda: self._request("search/multi", {"query": query, "language": language, "include_adult": "false"}),
            force,
        )
        results = payload.get("results") if isinstance(payload, dict) else []
        return [row for row in (results or []) if isinstance(row, dict) and row.get("media_type") in {"tv", "movie"}]

    def detail(self, media_type: str, tmdb_id: int, *, language: str = "zh-CN", force: bool = False) -> dict[str, Any]:
        if media_type not in {"tv", "movie"}:
            raise ValueError("TMDB 媒体类型无效")
        key = f"{media_type}:{tmdb_id}:{language}"
        value = self._cached(
            "tmdb_detail",
            key,
            self.DETAIL_TTL,
            lambda: self._request(f"{media_type}/{tmdb_id}", {"language": language}),
            force,
        )
        result = dict(value) if isinstance(value, dict) else {}
        try:
            result["external_ids"] = self.external_ids(media_type, tmdb_id, force=force)
        except InterruptedError:
            raise
        except Exception:
            result["external_ids"] = {}
        return result

    def external_ids(self, media_type: str, tmdb_id: int, *, force: bool = False) -> dict[str, Any]:
        if media_type not in {"tv", "movie"}:
            raise ValueError("TMDB 媒体类型无效")
        value = self._cached(
            "tmdb_external_ids",
            f"{media_type}:{tmdb_id}",
            self.EXTERNAL_ID_TTL,
            lambda: self._request(f"{media_type}/{tmdb_id}/external_ids"),
            force,
        )
        return value if isinstance(value, dict) else {}

    def season(
        self,
        tmdb_id: int,
        season_number: int,
        *,
        language: str = "zh-CN",
        force: bool = False,
    ) -> dict[str, Any]:
        if season_number < 0 or season_number > 200:
            raise ValueError("TMDB 季度编号无效")
        value = self._cached(
            "tmdb_season",
            f"{tmdb_id}:{season_number}:{language}",
            self.DETAIL_TTL,
            lambda: self._request(f"tv/{tmdb_id}/season/{season_number}", {"language": language}),
            force,
        )
        return value if isinstance(value, dict) else {}

    def test(self) -> dict[str, Any]:
        started = time.monotonic()
        value = self._request("configuration")
        return {
            "ok": isinstance(value, dict) and bool(value.get("images")),
            "latency_ms": round((time.monotonic() - started) * 1000),
        }
