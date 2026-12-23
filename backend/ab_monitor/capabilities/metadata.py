from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol, TypeVar
from urllib.request import Request

from .cache import MetadataCache
from .configuration import ConfigurationRead

_T = TypeVar("_T")


class MetadataExecutionControl(Protocol):
    def checkpoint(self) -> None: ...
    def commit(self, callback: Callable[[], _T]) -> _T: ...


class ResponseBody(Protocol):
    def read(self, size: int = -1) -> bytes: ...


class MetadataNetwork(Protocol):
    @property
    def timeout_seconds(self) -> float: ...
    def open(self, request: Request, *, purpose: str, timeout: float) -> AbstractContextManager[ResponseBody]: ...


@dataclass(frozen=True, slots=True)
class TmdbCapabilities:
    configuration: ConfigurationRead
    cache: MetadataCache
    network: MetadataNetwork
