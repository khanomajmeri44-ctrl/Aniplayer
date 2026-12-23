from __future__ import annotations

import copy
import threading
from collections.abc import Callable
from contextvars import copy_context
from typing import Any

from ..capabilities.external import (
    EXTERNAL_EXECUTION_CHECK,
    EXTERNAL_EXECUTION_COMMIT,
    ContextExternalExecution,
    ExecutionControl,
    external_execution,
)
from ..notifications.ports import Clock
from ..persistence.clock import SystemClock
from ..persistence.execution import background_write_control
from .library_file_visibility import (
    BLOCKED_LIBRARY_DIRECTORY_KEYS,
    BLOCKED_LIBRARY_VIDEO_KEYS,
    BLOCKED_VIDEO_VERSIONS,
    QB_INDEX_EVIDENCE,
    VideoWriters,
    blocked_library_videos,
    blocked_video_observations,
    blocked_video_writers,
)
from .ports import MediaEnrichment, RefreshCoordinator, RefreshLease, SnapshotStore
from .publication import acknowledge_publication, catalog_publication


class CatalogSnapshotService:
    def __init__(self, store: SnapshotStore, interval: Callable[[], int], settings_payload: Callable[[], dict[str, Any]],
                 builder: Callable[[bool], dict[str, Any]], process_queue: Callable[[int], dict[str, Any]],
                 waiting_queue: Callable[[], list[dict[str, Any]]], notify: Callable[[dict[str, Any]], None], version: str,
                 *, media: Callable[[], MediaEnrichment | None] = lambda: None,
                 media_revision: Callable[[], Any] = lambda: None, clock: Clock | None = None,
                 execution: ExecutionControl | None = None, coordinator: RefreshCoordinator | None = None) -> None:
        self.store, self.interval, self.settings_payload = store, interval, settings_payload
        self.builder, self.process_queue, self.waiting_queue, self.notify = builder, process_queue, waiting_queue, notify
        self.version, self.media, self.media_revision = version, media, media_revision
        self.clock = clock if clock is not None else SystemClock()
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.status_lock = threading.RLock()
        self.latest_status: dict[str, Any] | None
        self.latest_status, timestamp = self.store.load()
        self.latest_status_ts = float(timestamp or 0)
        self._blocked_video_marker: object = None
        self._pending_video_writers: VideoWriters = {}
        self.refreshing = False
        self.refresh_requested = False
        self.refresh_started_at: str | None = None
        self.last_refresh_error: str | None = None
        self._stopped = threading.Event()
        self._refresh_thread: threading.Thread | None = None
        self.coordinator = coordinator
        self._refresh_lease: RefreshLease | None = None

    def _checkpoint(self) -> None:
        if self._stopped.is_set():
            raise InterruptedError('catalog snapshot service is shutting down')
        self.execution.checkpoint()

    def _empty_status(self) -> dict[str, Any]:
        return {'ok': False, 'version': self.version, 'generated_at': None, 'settings': self.settings_payload(),
                'totals': {'items': 0, 'ok': 0, 'downloading': 0, 'missing': 0, 'partial': 0, 'unknown': 0, 'qb_total': 0},
                'errors': [], 'items': [], 'qb_health': {}, 'smart_follow_waiting': []}

    def _load_status_cache(self) -> dict[str, Any] | None:
        payload, timestamp = self.store.load()
        with self.status_lock:
            if timestamp is not None:
                self.latest_status_ts = timestamp
        return payload

    def cached_snapshot(self) -> dict[str, Any] | None:
        self._checkpoint()
        with self.status_lock:
            payload = copy.deepcopy(self.latest_status)
        if not payload:
            payload = self._load_status_cache()
        self._checkpoint()
        return copy.deepcopy(payload)

    def _save_status_cache(self, payload: dict[str, Any], ts: float) -> None:
        def save() -> None:
            with self.status_lock:
                self._checkpoint()
                self.store.save(payload, ts)
        self._checkpoint()
        self.execution.commit(save)

    def begin(self, force_refresh: bool = False) -> bool:
        self._checkpoint()
        with self.status_lock:
            if self._stopped.is_set():
                raise InterruptedError('catalog snapshot service is shutting down')
            if self.refreshing:
                return False
            if self.coordinator is not None:
                lease = self.coordinator.claim(max(185, self.interval()))
                if lease is None:
                    return False
                self._refresh_lease = lease
            self.refreshing = True
            self.refresh_started_at = self.clock.iso()
            if force_refresh:
                self.last_refresh_error = None
            return True

    def request_background_refresh(self, force_refresh: bool = False) -> bool:
        """Start a refresh, queueing one forced round if a rebuild is running.

        User actions (replacement, retry) need a snapshot built *after* their
        qB mutation. Simply dropping the request while another rebuild runs
        leaves the UI on the old snapshot until the next periodic refresh.
        """
        started = self.start_background_refresh(force_refresh)
        if not started and force_refresh:
            with self.status_lock:
                if self.refreshing:
                    self.refresh_requested = True
        return started

    def _run_requested_refresh(self) -> None:
        with self.status_lock:
            if self._stopped.is_set() or not self.refresh_requested:
                return
            self.refresh_requested = False
        try:
            self.start_background_refresh(force_refresh=True)
        except Exception as exc:
            with self.status_lock:
                self.last_refresh_error = f"queued refresh failed: {type(exc).__name__}: {exc}"

    def start_background_refresh(self, force_refresh: bool = False) -> bool:
        if not self.begin(force_refresh):
            return False
        with self.status_lock:
            context = copy_context()
            thread = threading.Thread(target=context.run, args=(self._refresh_worker, force_refresh),
                                      daemon=True, name='catalog-refresh')
            self._refresh_thread = thread
            try:
                if self._stopped.is_set():
                    raise InterruptedError('catalog snapshot service is shutting down')
                thread.start()
            except Exception:
                self._refresh_thread = None
                self._release_refresh_lease(self._refresh_lease)
                raise
        return True

    def _refresh_worker(self, force_refresh: bool) -> None:
        # Private compatibility seam permits direct runs. Modern callers reserve
        # a round via begin(), shared by Web and Worker in every process.
        with self.status_lock:
            reserved = self.refreshing
        if self.coordinator is not None and not reserved and not self.begin(force_refresh):
            return
        with self.status_lock:
            lease = self._refresh_lease
        parent_check, parent_commit = EXTERNAL_EXECUTION_CHECK.get(), EXTERNAL_EXECUTION_COMMIT.get()

        def check() -> None:
            if self._stopped.is_set():
                raise InterruptedError('catalog snapshot service is shutting down')
            if parent_check is not None:
                parent_check()
            if lease is not None:
                lease.checkpoint()

        def commit(callback: Callable[[], None]) -> None:
            def publish_owned() -> None:
                if lease is None:
                    callback()
                else:
                    lease.commit(callback)
            if parent_commit is None:
                publish_owned()
            else:
                parent_commit(publish_owned)

        try:
            with external_execution(check, commit), background_write_control(check):
                self._checkpoint()
                queue_result = self.process_queue(2)
                self._checkpoint()
                payload = self.builder(force_refresh)
                payload['ok'] = True
                payload['smart_follow_result'] = queue_result
                payload['smart_follow_waiting'] = self.waiting_queue()
                timestamp = self.clock.time()

                def publish() -> None:
                    with self.status_lock:
                        self._checkpoint()
                        self.store.save(payload, timestamp)
                        self.latest_status, self.latest_status_ts = payload, timestamp
                        self.last_refresh_error = None
                        acknowledge_publication()

                self._checkpoint()
                with catalog_publication():
                    self.execution.commit(publish)
                try:
                    self._checkpoint()
                    self.notify(payload)
                except Exception:
                    pass
        except Exception as exc:
            with self.status_lock:
                self.last_refresh_error = f'{type(exc).__name__}: {exc}'
        finally:
            self._release_refresh_lease(lease)
            self._run_requested_refresh()

    def _release_refresh_lease(self, lease: RefreshLease | None) -> None:
        try:
            if lease is not None:
                lease.close()
        except Exception as exc:
            with self.status_lock:
                self.last_refresh_error = f'lease release failed: {type(exc).__name__}: {exc}'
        finally:
            with self.status_lock:
                if self._refresh_lease is lease:
                    self._refresh_lease = None
                    self.refreshing = False

    def abandon(self) -> None:
        """Release a reserved round whose executor failed to launch."""
        with self.status_lock:
            lease = self._refresh_lease
        self._release_refresh_lease(lease)

    def try_adopt_persisted_status(self) -> bool:
        try:
            payload, timestamp = self.store.load()
        except Exception:
            return False
        if not isinstance(payload, dict) or not payload or timestamp is None:
            return False
        with self.status_lock:
            if timestamp <= float(self.latest_status_ts or 0):
                return False
            self.latest_status, self.latest_status_ts = payload, timestamp
        return True

    def _enriched_snapshot(self, payload: dict[str, Any], timestamp: float) -> dict[str, Any]:
        media = self.media()
        if media is None:
            payload.pop(BLOCKED_LIBRARY_VIDEO_KEYS, None)
            payload.pop(BLOCKED_LIBRARY_DIRECTORY_KEYS, None)
            payload.pop(BLOCKED_VIDEO_VERSIONS, None)
            payload.pop(QB_INDEX_EVIDENCE, None)
            return payload
        try:
            revision = round(timestamp, 3), self.media_revision()
        except Exception:
            revision = None
        return media.enrich_catalog(payload) if revision is None else media.enrich_cached(payload, revision)

    def _refresh_if_needed(self, refresh_now: bool = False, force_refresh: bool = False) -> None:
        with self.status_lock:
            stale = not self.latest_status or self.clock.time() - self.latest_status_ts > self.interval()
        if refresh_now or force_refresh or (stale and not self.try_adopt_persisted_status()):
            self.start_background_refresh(force_refresh)

    def _snapshot_input(self, *, copy_source: bool = True) -> tuple[Callable[[], dict[str, Any]], float]:
        # Publication replaces the snapshot, never mutates it. Pin its source
        # and timestamp together; materialize only if the projection is stale.
        with self.status_lock:
            source = self.latest_status
            timestamp = float(self.latest_status_ts or 0.0)
            age = int(self.clock.time() - self.latest_status_ts) if self.latest_status_ts else None
            fields = dict(refreshing=self.refreshing, refresh_started_at=self.refresh_started_at,
                          last_refresh_error=self.last_refresh_error, cache_age_seconds=age,
                          refresh_interval_seconds=self.interval(),
                          next_refresh_in_seconds=max(self.interval() - age, 0) if age is not None else None)

        def materialize() -> dict[str, Any]:
            # Item enrichment owns the deep copy. Borrow only this pinned,
            # immutable publication to avoid copying the entire catalog twice.
            payload = (copy.deepcopy(source) if copy_source else dict(source)) if source else self._empty_status()
            payload.update(fields, smart_follow_waiting=self.waiting_queue())
            return payload

        return materialize, timestamp

    def status_snapshot(self, refresh_now: bool = False, force_refresh: bool = False) -> dict[str, Any]:
        self._refresh_if_needed(refresh_now, force_refresh)
        payload, timestamp = self._snapshot_input()
        return self._enriched_snapshot(payload(), timestamp)

    def enriched_cached_snapshot(self) -> dict[str, Any] | None:
        """Project the pinned snapshot without starting a background refresh.

        Background scheduling runs inside an external-execution scope; spawning
        a refresh thread from there would copy a scope that ends with the round.
        """
        self._checkpoint()
        with self.status_lock:
            source = self.latest_status
            timestamp = float(self.latest_status_ts or 0.0)
        if not source:
            source = self._load_status_cache()
            with self.status_lock:
                timestamp = float(self.latest_status_ts or 0.0)
        if not source:
            return None
        result = self._enriched_snapshot(copy.deepcopy(source), timestamp)
        self._checkpoint()
        return result

    def pending_video_writers(self) -> VideoWriters:
        with self.status_lock:
            marker = (self.latest_status or {}).get(BLOCKED_VIDEO_VERSIONS)
            if marker is not self._blocked_video_marker:
                self._pending_video_writers = blocked_video_writers(blocked_video_observations(marker))
                self._blocked_video_marker = marker
            return self._pending_video_writers

    def status_item_by_id(self, bangumi_id: int) -> dict[str, Any] | None:
        self._checkpoint()
        media = self.media()
        if media is not None:
            item_reader = getattr(media, 'enrich_cached_item', None)
            if callable(item_reader):
                self._refresh_if_needed()
                source, timestamp = self._snapshot_input(copy_source=False)
                try:
                    revision = round(timestamp, 3), self.media_revision()
                except Exception:
                    revision = None
                if revision is not None:
                    item = item_reader(source, revision, bangumi_id)
                    self._checkpoint()
                    return item if item is not None else media.lookup_virtual_item(
                        bangumi_id, video_visibility=blocked_library_videos(source()))
            payload = self.status_snapshot()
            for item in payload.get('items') or []:
                if isinstance(item, dict) and int(item.get('id') or 0) == int(bangumi_id):
                    return copy.deepcopy(item)
            source, _timestamp = self._snapshot_input(copy_source=False)
            return media.lookup_virtual_item(bangumi_id, video_visibility=blocked_library_videos(source()))
        raw_payload: dict[str, Any] | None
        with self.status_lock:
            raw_payload = copy.deepcopy(self.latest_status) if self.latest_status else None
        if not raw_payload:
            raw_payload, _ = self.store.load()
        for item in (raw_payload or {}).get('items') or []:
            if int(item.get('id') or 0) == int(bangumi_id):
                return copy.deepcopy(dict(item))
        return None

    def close(self, timeout: float = 1.0) -> None:
        with self.status_lock:
            self._stopped.set()
            lease = self._refresh_lease
        self._release_refresh_lease(lease)
        thread = self._refresh_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
