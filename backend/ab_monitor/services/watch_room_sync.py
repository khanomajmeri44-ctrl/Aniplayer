"""Authoritative, revisioned start barriers for a single watch room."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

# Legacy clients exchange three elements for TV. Only SP adds a fourth.
RoomMedia = tuple[int, float, int] | tuple[int, float, int, str]


@dataclass
class StartBarrier:
    revision: int
    media: RoomMedia
    position: float
    playback_rate: float
    playing: bool
    host: str
    required: set[str]
    deadline: float
    host_deadline: float
    returning: set[str]
    ready: set[str] = field(default_factory=set)


class RoomSync:
    WAIT_SECONDS = 8.0
    HOST_WAIT_SECONDS = 16.0
    START_LEAD_SECONDS = 1.0
    REPLAY_SECONDS = 15.0

    def __init__(self) -> None:
        self.revision = 0
        self.barrier: StartBarrier | None = None
        self.latest: dict[str, Any] | None = None
        self.scheduled: StartBarrier | None = None
        self.returning: set[str] = set()
        self.transition_until = 0.0

    def switch_media(self, guests: set[str], now: float) -> None:
        self.barrier = None
        self.latest = None
        self.scheduled = None
        self.returning = guests
        self.transition_until = now + self.WAIT_SECONDS

    def snapshot(self, now: float, state_time: float | None = None) -> dict[str, Any] | None:
        latest = self.latest
        if latest is None:
            return None
        if self.barrier:
            return dict(latest)
        if now - latest["server_time"] >= self.REPLAY_SECONDS:
            return None
        # A guest joining active playback should use the live timeline once
        # the host has started, instead of rewinding to an old start anchor.
        if latest["phase"] == "start" and state_time is not None and state_time >= latest["start_at"] + 0.5:
            return None
        return dict(latest)

    def begin(
        self, payload: dict[str, Any], media: RoomMedia, host: str, participants: set[str], now: float,
    ) -> dict[str, Any] | None:
        action = payload.get("action")
        if action not in ("play", "seek", "pause") or payload.get("media") != list(media):
            return None
        try:
            position = float(payload["position"])
            rate = float(payload.get("playback_rate", 1))
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        if not (math.isfinite(position) and math.isfinite(rate) and 0 <= position <= 86400 and 0.25 <= rate <= 4):
            return None
        self.revision += 1
        returning = self.returning if now < self.transition_until else set()
        draft = StartBarrier(
            self.revision, media, position, rate,
            action == "play" or (action == "seek" and payload.get("playing") is True),
            host, participants | returning, now + self.WAIT_SECONDS, now + self.HOST_WAIT_SECONDS, returning,
        )
        self.scheduled = None
        if action == "pause":
            self.barrier = None
            return self._publish(draft, "pause", now)
        self.barrier = draft
        return self._publish(draft, "prepare", now, deadline=draft.deadline, host_deadline=draft.host_deadline)

    def acknowledge(self, revision: Any, peer: str, now: float) -> dict[str, Any] | None:
        draft = self.barrier
        if not draft or type(revision) is not int or revision != draft.revision or peer not in draft.required:
            return None
        if now >= draft.host_deadline:
            return self._resolve(now)
        draft.ready.add(peer)
        return self._resolve(now)

    def disconnect(self, peer: str, now: float) -> dict[str, Any] | None:
        draft = self.barrier
        if draft is None:
            scheduled = self.scheduled
            if (scheduled and self.latest and peer == scheduled.host
                    and now - self.latest["server_time"] < self.REPLAY_SECONDS):
                self.scheduled = None
                return self._publish(scheduled, "cancel", now, reason="host_disconnected")
            return None
        if peer not in draft.required:
            return None
        if peer == draft.host:
            self.barrier = None
            return self._publish(draft, "cancel", now, reason="host_disconnected")
        if peer in draft.returning:
            return None
        draft.required.discard(peer)
        draft.ready.discard(peer)
        return self._resolve(now)

    def expire(self, revision: int, now: float) -> dict[str, Any] | None:
        if self.barrier and self.barrier.revision == revision:
            return self._resolve(now)
        return None

    def _resolve(self, now: float) -> dict[str, Any] | None:
        draft = self.barrier
        if draft is None:
            return None
        if draft.host not in draft.ready:
            if now < draft.host_deadline:
                return None
            self.barrier = None
            return self._publish(draft, "cancel", now, reason="host_not_ready")
        if now < draft.deadline and not draft.required <= draft.ready:
            return None
        self.barrier = None
        self.scheduled = draft
        self.returning = set()
        lead = self.START_LEAD_SECONDS if len(draft.required) > 1 else 0.0
        return self._publish(
            draft, "start", now, start_at=now + lead,
            ready_count=len(draft.ready), expected_count=len(draft.required),
        )

    def _publish(self, draft: StartBarrier, phase: str, now: float, **fields: Any) -> dict[str, Any]:
        self.latest = {
            "type": "room_sync", "phase": phase, "revision": draft.revision,
            "media": list(draft.media), "position": draft.position,
            "playback_rate": draft.playback_rate, "playing": draft.playing, "server_time": now,
            **fields,
        }
        return self.latest
