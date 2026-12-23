"""Share active foreground source selection without caching media or authority."""
from __future__ import annotations

import copy
import threading
from collections.abc import Callable, Hashable
from concurrent.futures import Future, wait
from dataclasses import dataclass
from typing import Any


@dataclass
class _Selection:
    owner: int
    future: Future[dict[str, Any]]


class ForegroundSelectionFlights:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._active: dict[tuple[int, float, str, int, Hashable], _Selection] = {}

    def run(self, key: tuple[int, float, str, int, Hashable], select: Callable[[], dict[str, Any]],
            checkpoint: Callable[[], None]) -> dict[str, Any]:
        owner = threading.get_ident()
        with self._guard:
            flight = self._active.get(key)
            leader = flight is None
            if flight is None:
                flight = _Selection(owner, Future())
                self._active[key] = flight
            recursive = not leader and flight.owner == owner
        # Never wait on a callback owned by this same thread. No source or
        # lifecycle lock is held while running inspection or waiting on it.
        if recursive:
            checkpoint()
            result = select()
            checkpoint()
            return result
        if leader:
            try:
                checkpoint()
                flight.future.set_result(select())
            except BaseException as error:
                flight.future.set_exception(error)
            finally:
                with self._guard:
                    del self._active[key]
        else:
            checkpoint()
            while not flight.future.done():
                wait([flight.future], timeout=0.1)
                checkpoint()
        checkpoint()
        # The future keeps its private result; no caller can mutate a result
        # still being copied by a concurrent API. Completed flights are gone.
        return copy.deepcopy(flight.future.result())
