"""Context-local acknowledgment of accepted catalog publication, never cache writes."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol


class PublicationObserver(Protocol):
    def publication_started(self) -> None: ...
    def publication_accepted(self) -> None: ...
    def publication_finished(self) -> None: ...


_OBSERVER: ContextVar[PublicationObserver | None] = ContextVar('catalog_publication_observer', default=None)


@contextmanager
def observe_publication(observer: PublicationObserver) -> Iterator[None]:
    binding = _OBSERVER.set(observer)
    try:
        yield
    finally:
        _OBSERVER.reset(binding)


@contextmanager
def catalog_publication() -> Iterator[None]:
    observer = _OBSERVER.get()
    if observer is not None:
        observer.publication_started()
    try:
        yield
    finally:
        if observer is not None:
            observer.publication_finished()


def acknowledge_publication() -> None:
    observer = _OBSERVER.get()
    if observer is not None:
        observer.publication_accepted()
