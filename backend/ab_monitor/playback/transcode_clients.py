"""Playback leases and replacement decisions owned beside transcode lifecycle."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..media_storage import MediaStorageBusy
from ..services.transcodes import TranscodeSupervisor, normalize_transcode_client_id, release_exclusive_stale_leases
from .transcoding import TranscodeService


class TranscodePlaybackService:
    def __init__(self, lifecycle: TranscodeService, *, execution: ExecutionControl | None = None,
                 foreground_activity: Callable[[], None] = lambda: None) -> None:
        self.lifecycle = lifecycle
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.supervisor: TranscodeSupervisor | None = None
        self.foreground_activity = foreground_activity
        self._replacement_lock = threading.RLock()

    def begin_shutdown(self) -> None:
        self.lifecycle.begin_shutdown()
        if self.supervisor is not None:
            self.supervisor.begin_shutdown()

    def close(self) -> None:
        self.begin_shutdown()
        try:
            if self.supervisor is not None:
                self.supervisor.shutdown()
        finally:
            self.lifecycle.close()

    def attach_supervisor(self, supervisor: TranscodeSupervisor) -> None:
        if self.supervisor is not None and self.supervisor is not supervisor:
            raise RuntimeError("transcode supervisor already attached")
        self.supervisor = supervisor

    @contextmanager
    def _replacing(self) -> Iterator[None]:
        deadline = time.monotonic() + 8
        while not self._replacement_lock.acquire(timeout=0.05):
            self.execution.checkpoint()
            if time.monotonic() >= deadline:
                raise MediaStorageBusy("转码正在准备，请稍后重试")
            self.execution.wait(0)
        try:
            self.execution.checkpoint()
            yield
        finally:
            self._replacement_lock.release()

    def start_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.execution.checkpoint()
        self.foreground_activity()
        supervisor = self.supervisor
        if supervisor is None:
            return self.lifecycle.start_transcode_payload(payload)
        with self._replacing(), supervisor.starting():
            client_id = normalize_transcode_client_id(payload.get("client_id"))
            result = self.lifecycle.start_transcode_payload(payload)
            replaced = []
            if result.get("status") == "queued":
                target_key = result.get("key")
                explicit_replace = (
                    [key for key in payload.get("replace_keys", []) if key != target_key]
                    if isinstance(payload.get("replace_keys"), list)
                    else []
                )
                owned_replace = (
                    [key for key in supervisor.exclusive_keys(client_id) if key != target_key]
                    if client_id
                    else []
                )
                candidates = dict(payload)
                candidates["replace_keys"] = list(dict.fromkeys([*explicit_replace, *owned_replace]))
                self.execution.checkpoint()
                try:
                    replaced = release_exclusive_stale_leases(supervisor.capabilities, supervisor, candidates)
                except BaseException:
                    self.execution.checkpoint()
                    raise
                self.execution.checkpoint()
                if replaced:
                    result = self.lifecycle.start_transcode_payload(payload)
            key = str(result.get("key") or "")
            if key:
                if not supervisor.register(key, payload.get("client_id")):
                    self.lifecycle.stop_transcode_payload({"key": key, "stop_reason": "service shutdown"})
                    raise RuntimeError("transcode service is shutting down")
                result["client_count"] = supervisor.client_count(key)
            if replaced:
                result["replaced_keys"] = replaced
            return result

    def transcode_status_payload(self, key: str, client_id: Any = None) -> dict[str, Any]:
        self.execution.checkpoint()
        self.foreground_activity()
        if self.supervisor is not None:
            self.supervisor.touch(key, client_id)
        return self.lifecycle.read_transcode_status(key)

    def transcode_heartbeat_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.execution.checkpoint()
        self.foreground_activity()
        key = str(payload.get("key") or "").strip()
        self.lifecycle.transcode_paths(key)
        supervisor = self.supervisor
        if supervisor is None:
            return self.lifecycle.read_transcode_status(key)
        if not supervisor.touch(key, payload.get("client_id")):
            raise RuntimeError("transcode service is shutting down")
        status = self.lifecycle.read_transcode_status(key)
        status["ok"] = True
        status["client_count"] = supervisor.client_count(key)
        return status

    def stop_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.execution.checkpoint()
        key = str(payload.get("key") or "").strip()
        client_id = normalize_transcode_client_id(payload.get("client_id"))
        supervisor = self.supervisor
        if supervisor is None:
            return self.lifecycle.stop_transcode_payload(payload)
        # Serialize with start_transcode_payload so an unload/switch stop can
        # neither kill a session concurrently reused by another client nor
        # forget the new client's freshly registered lease.
        with self._replacing():
            if key and client_id and supervisor.release(key, client_id):
                status = self.lifecycle.read_transcode_status(key)
                status.update(ok=True, stopped=False, shared=True, client_count=supervisor.client_count(key))
                return status
            result = self.lifecycle.stop_transcode_payload(payload)
            if key:
                supervisor.forget(key)
            return result

    def touch_transcode_activity(self, key: str) -> None:
        self.execution.checkpoint()
        self.foreground_activity()
        if self.supervisor is not None:
            self.supervisor.touch(key)
