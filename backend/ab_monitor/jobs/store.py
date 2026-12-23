"""Job storage boundary over the existing persisted format.

第一步继续沿用 cache_entries(namespace='background_jobs', key='items') 的
单行 JSON 存储: 历史任务 ID、归属、时间戳、幂等键、结果、取消标记与未知
扩展字段全部原样保留。取改写(read-modify-write)事务只发生在这一层, 现代
业务模块不再自己"读整个字典 -> 改几个字段 -> 存整个字典"。

锁的要点: ProcessFileRLock 每次进入都新开文件描述符, 同一路径的两个实例
在同进程内会互相阻塞。因此 Monitor 的 job_lock 与本存储共享同一个实例
(见 integrations/legacy.py 的接线), 线程级重入语义保持不变。
"""

from __future__ import annotations

import copy
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any, Protocol

from ..persistence.locks import ProcessFileRLock
from ..repositories.state import StateRepository
from .contracts import MEDIA_SCAN_RECEIPTS

JOB_NAMESPACE = "background_jobs"
JOB_CACHE_KEY = "items"
MEDIA_SCAN_RECEIPT_GRACE_SECONDS = 24 * 60 * 60


def _scan_receipt(job: Mapping[str, Any] | None) -> tuple[str, dict[str, Any]] | None:
    if not job or job.get("type") != "media_scan" or job.get("rescrape_only"):
        return None
    job_id = str(job.get("id") or "")
    if not job_id:
        return None
    status = job.get("status")
    if status in {"canceling", "canceled"}:
        return job_id, {"status": "canceled"}
    if status not in {"succeeded", "failed"}:
        return None
    result = job.get("result")
    if not isinstance(result, dict):
        return None
    roots = [
        {"root_id": row["root_id"]}
        for row in result.get("roots") or []
        if isinstance(row, dict) and type(row.get("root_id")) is int
    ]
    if not roots:
        return None
    return job_id, {"status": status, "result": {"roots": roots}}


class JobStore(Protocol):
    """Storage capabilities the job service depends on (and nothing else)."""

    @property
    def lock(self) -> AbstractContextManager[Any]: ...

    def read(self) -> dict[str, dict[str, Any]]:
        """Latest persisted snapshot (deep copy); never serves a cached value."""
        ...

    def replace_all(
        self, jobs: dict[str, dict[str, Any]], *, changed_job: Mapping[str, Any] | None = None,
    ) -> None:
        """Overwrite the whole jobs document under the cross-process lock."""
        ...

    def apply(self, mutator: Callable[[dict[str, dict[str, Any]]], Any]) -> Any:
        """Atomic read-modify-write: lock, load latest, mutate in place, persist."""
        ...


class SqliteJobStore:
    def __init__(self, repository: StateRepository, lock_path: Path) -> None:
        self._repository = repository
        self._lock = ProcessFileRLock(lock_path)

    @property
    def lock(self) -> ProcessFileRLock:
        return self._lock

    def read(self) -> dict[str, dict[str, Any]]:
        # 与旧核心 _background_jobs_unlocked 相同: 绕过进程内读缓存, 直接读
        # SQLite, 保证跨进程文件锁保护的一定是最新持久化值。
        entry = self._repository.get_cache_entry(JOB_NAMESPACE, JOB_CACHE_KEY)
        value = entry.get("value") if isinstance(entry, dict) else {}
        return copy.deepcopy(value) if isinstance(value, dict) else {}

    def replace_all(
        self, jobs: dict[str, dict[str, Any]], *, changed_job: Mapping[str, Any] | None = None,
    ) -> None:
        with self._lock:
            receipt = _scan_receipt(changed_job)
            if receipt is None:
                self._repository.set_cache(JOB_NAMESPACE, JOB_CACHE_KEY, jobs)
                return
            job_id, outcome = receipt
            self._repository.set_cache_entries([
                (JOB_NAMESPACE, JOB_CACHE_KEY, jobs, None),
                (MEDIA_SCAN_RECEIPTS, job_id, outcome, time.time() + MEDIA_SCAN_RECEIPT_GRACE_SECONDS),
            ])

    def apply(self, mutator: Callable[[dict[str, dict[str, Any]]], Any]) -> Any:
        with self._lock:
            jobs = self.read()
            result = mutator(jobs)
            self._repository.set_cache(JOB_NAMESPACE, JOB_CACHE_KEY, jobs)
            return result


class CacheJobStore:
    """Standalone document storage with explicit latest-read/write capabilities.

    Composition chooses a persisted reader (SQLite or standalone JSON). This
    adapter has no knowledge of Monitor, the general cache or a repository.
    """

    def __init__(
        self,
        read_document: Callable[[], Any],
        write_document: Callable[[dict[str, dict[str, Any]]], None],
        lock: AbstractContextManager[Any],
    ) -> None:
        self._read_document, self._write_document, self._lock = read_document, write_document, lock

    @property
    def lock(self) -> AbstractContextManager[Any]:
        return self._lock

    def read(self) -> dict[str, dict[str, Any]]:
        value = self._read_document()
        return copy.deepcopy(value) if isinstance(value, dict) else {}

    def replace_all(
        self, jobs: dict[str, dict[str, Any]], *, changed_job: Mapping[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._write_document(copy.deepcopy(jobs))

    def apply(self, mutator: Callable[[dict[str, dict[str, Any]]], Any]) -> Any:
        with self._lock:
            jobs = self.read()
            result = mutator(jobs)
            self.replace_all(jobs)
            return result


class LifetimeJobStore:
    """Storage decorator admitting operations without recursively committing jobs.

    The scope is a lifetime-only capability supplied by composition. It never
    reads a job ContextVar, and holds no lifecycle mutex around the task lock.
    """

    def __init__(self, store: JobStore, scope: Callable[[], AbstractContextManager[Any]]) -> None:
        self._store, self._scope = store, scope

    @property
    def lock(self) -> AbstractContextManager[Any]:
        return self._locked()

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._scope(), self._store.lock:
            yield

    def read(self) -> dict[str, dict[str, Any]]:
        return self._store.read()

    def replace_all(
        self, jobs: dict[str, dict[str, Any]], *, changed_job: Mapping[str, Any] | None = None,
    ) -> None:
        with self.lock:
            if changed_job is None:
                self._store.replace_all(jobs)
            else:
                self._store.replace_all(jobs, changed_job=changed_job)

    def apply(self, mutator: Callable[[dict[str, dict[str, Any]]], Any]) -> Any:
        with self.lock:
            return self._store.apply(mutator)


class ReadOnlyJobCache(Protocol):
    def get_any(self, namespace: str, key: str) -> Any: ...


class CacheJobQuery:
    """Standalone compatibility query. Modern runtime uses BackgroundJobService.find."""

    def __init__(self, cache: ReadOnlyJobCache, lock: AbstractContextManager[Any]) -> None:
        self._cache, self._lock = cache, lock

    def find(self, predicate: Callable[[Mapping[str, Any]], bool]) -> list[dict[str, Any]]:
        # Local import avoids the JobStore/BackgroundJobService construction cycle.
        from .service import BackgroundJobService

        with self._lock:
            raw = self._cache.get_any(JOB_NAMESPACE, JOB_CACHE_KEY)
            jobs = BackgroundJobService.cleanup(copy.deepcopy(raw) if isinstance(raw, dict) else {})
            return [
                copy.deepcopy(job) for job in jobs.values() if isinstance(job, dict) and predicate(copy.deepcopy(job))
            ]
