from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol
from urllib.request import Request


class ModelResponse(Protocol):
    def read(self, size: int = -1) -> bytes: ...
    def __iter__(self) -> Iterator[bytes]: ...
    def close(self) -> None: ...


class ModelTransport(Protocol):
    def open(self, request: Request, *, timeout: float) -> AbstractContextManager[ModelResponse]: ...


class ModelRoutes(Protocol):
    def resolve(self, base_url: str, use_proxy: bool | None) -> tuple[str | None, ModelTransport]: ...


@dataclass(frozen=True, slots=True)
class ModelRoutesCallbacks:
    proxy: Callable[[str, bool | None], str | None]
    transport: Callable[[bool | None], ModelTransport]

    def resolve(self, base_url: str, use_proxy: bool | None) -> tuple[str | None, ModelTransport]:
        return self.proxy(base_url, use_proxy), self.transport(use_proxy)
