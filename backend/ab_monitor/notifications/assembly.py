from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..capabilities.external import ExecutionControl
from ..persistence.clock import SystemClock
from .follows import UserFollowService
from .ports import Clock, FollowFeedStore
from .service import NotificationService


def services(store: FollowFeedStore, users: Callable[[], list[dict[str, Any]]],
             forwarder: Callable[[str, dict[str, Any]], None] | None,
             lookup: Callable[[int], dict[str, Any] | None], *, clock: Clock | None = None,
             execution: ExecutionControl | None = None) -> tuple[UserFollowService, NotificationService]:
    clock = clock if clock is not None else SystemClock()
    follows = UserFollowService(store, clock, lookup, execution)
    return follows, NotificationService(store, follows, clock, users, forwarder, execution)
