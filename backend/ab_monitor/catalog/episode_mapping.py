"""Low-confidence filename mapping rules over narrow cache/config/model ports."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Any, Protocol, TypeVar, cast

from ..capabilities.cache import CacheReadWrite
from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..rules.episodes import extract_rss_episode_span
from ..rules.folder_identity import is_extra_release
from ..rules.resources import resource_episode

_T = TypeVar("_T")


class MappingModel(Protocol):
    def available(self) -> bool: ...
    def chat_json(self, messages: list[dict[str, Any]], *, max_tokens: int) -> dict[str, Any]: ...


class EpisodeMappingService:
    def __init__(
        self,
        cache: CacheReadWrite,
        settings: Callable[[], dict[str, Any]],
        model: Callable[[], MappingModel],
        *,
        execution: ExecutionControl | None = None,
    ) -> None:
        self.cache = cache
        self.ai_settings = settings
        self.model = model
        self.lock = threading.Lock()
        self.execution = execution if execution is not None else ContextExternalExecution()

    def _request(self, callback: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            result = callback()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return result

    @contextmanager
    def _model_lock(self) -> Iterator[None]:
        while not self.lock.acquire(blocking=False):
            self.execution.wait(0.05)
        try:
            self.execution.checkpoint()
            yield
        finally:
            self.lock.release()

    @staticmethod
    def _assign(row: dict[str, Any], pair: tuple[str, int | float], confidence: float, rule: str) -> None:
        row["episode"] = pair[1]
        row["episode_kind"] = pair[0]
        row["episode_mapping_confidence"] = confidence
        row["episode_mapping_rule"] = rule

    def _persist_mapping(self, row: dict[str, Any], key: str, value: dict[str, Any], accepted: bool) -> None:
        self.cache.set("episode_ai_mapping", key, value)
        if accepted:
            self._assign(row, (str(value["kind"]), value["episode"]), float(value["confidence"]), "ai-validated")

    def resolve_low_confidence_episode_mappings(
        self,
        local: dict[str, Any],
        main_episodes: list[dict[str, Any]],
        special_episodes: list[dict[str, Any]],
        subject: dict[str, Any] | None,
    ) -> None:
        self.execution.checkpoint()
        ai_settings = self._request(self.ai_settings)
        if ai_settings.get("episode_mapping_enabled") is False:
            return
        unresolved = [
            row
            for row in local.get("files") or []
            if row.get("kind") == "video" and row.get("episode") in (None, "")
            and row.get("episode_kind") != "sp" and not row.get("upload_episode_bound")
            and not is_extra_release(str(row.get("name") or ""))
            and not extract_rss_episode_span(str(row.get("name") or ""))
        ]
        if not unresolved:
            return
        subject_id = int((subject or {}).get("id") or 0)
        candidates = [
            {
                "kind": "tv",
                "episode": resource_episode(row.get("sort") or row.get("ep")),
                "name": row.get("name_cn") or row.get("name") or "",
            }
            for row in main_episodes
        ] + [
            {
                "kind": "sp",
                "episode": resource_episode(row.get("sort") or row.get("ep")),
                "name": row.get("name_cn") or row.get("name") or "",
            }
            for row in special_episodes
        ]
        valid = {(str(row["kind"]), cast(int | float, row["episode"])) for row in candidates if row.get("episode")}
        if not valid:
            return
        pending: list[tuple[dict[str, Any], str]] = []
        for row in unresolved:
            cache_key = hashlib.sha256(f"{subject_id}:{row.get('name')}".encode("utf-8", "ignore")).hexdigest()
            cached = self._request(partial(self.cache.get, "episode_ai_mapping", cache_key, 365 * 24 * 60 * 60))
            if isinstance(cached, dict):
                try:
                    pair = (str(cached.get("kind") or ""), resource_episode(cached.get("episode")) or 0)
                except (TypeError, ValueError):
                    pair = ("", 0)
                try:
                    confidence = float(cached.get("confidence") or 0)
                except (TypeError, ValueError):
                    confidence = 0.0
                if pair in valid and 0.72 <= confidence <= 1:
                    self.execution.commit(
                        partial(self._assign, row, pair, confidence, "ai-cache")
                    )
                continue
            pending.append((row, cache_key))
        if not pending:
            return
        client = self._request(self.model)
        if not self._request(client.available):
            return
        try:
            with self._model_lock():
                response = self._request(
                    lambda: client.chat_json(
                        [
                            {
                                "role": "system",
                                "content": '你是番剧文件集数映射器。只根据文件名在给定候选中选择，无法可靠判断必须返回 null。不得生成候选列表以外的集号。kind 只能是 tv 或 sp。返回 JSON：{"mappings":[{"filename":string,"kind":"tv|sp","episode":number|null,"confidence":number}]}。confidence 低于 0.72 视为无法判断。',
                            },
                            {
                                "role": "user",
                                "content": json.dumps(
                                    {
                                        "subject": (subject or {}).get("name_cn") or (subject or {}).get("name"),
                                        "candidates": candidates[:200],
                                        "filenames": [str(row.get("name") or "") for row, _ in pending[:20]],
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        ],
                        max_tokens=1200,
                    )
                )
        except InterruptedError:
            raise
        except Exception as exc:
            logging.getLogger("ab_monitor.episode_mapping").warning("AI episode mapping failed: %s", exc)
            return
        mapped_by_name = {
            str(row.get("filename") or ""): row for row in response.get("mappings") or [] if isinstance(row, dict)
        }
        for file_row, cache_key in pending[:20]:
            name = str(file_row.get("name") or "")
            mapped = mapped_by_name.get(name) or {}
            try:
                confidence = float(mapped.get("confidence") or 0)
                pair = (str(mapped.get("kind") or ""), resource_episode(mapped.get("episode")) or 0)
            except (TypeError, ValueError):
                confidence, pair = (0.0, ("", 0))
            cached_value = {"kind": pair[0], "episode": pair[1], "confidence": confidence}
            self.execution.commit(
                partial(self._persist_mapping, file_row, cache_key, cached_value, 0.72 <= confidence <= 1 and pair in valid)
            )
