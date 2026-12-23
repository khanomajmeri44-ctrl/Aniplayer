from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from .configuration import ConfigurationWrite


class ProxyAudit(Protocol):
    def record_audit(self, request_id: str, actor_id: str | None, action: str, resource: str, details: dict[str, Any]) -> None: ...


class ProxyRuntime(Protocol):
    @property
    def configuration(self) -> ConfigurationWrite: ...
    @property
    def refresh_proxy(self) -> Callable[[], None]: ...
    @property
    def repository(self) -> ProxyAudit: ...


class BuiltinProxyRuntime(Protocol):
    @property
    def configuration(self) -> ConfigurationWrite: ...
    @property
    def refresh_clients(self) -> Callable[[], None]: ...
    @property
    def repository(self) -> ProxyAudit | None: ...


class ProxyCoreRuntime(Protocol):
    @property
    def configuration(self) -> ConfigurationWrite: ...
    @property
    def refresh_proxy(self) -> Callable[[], None]: ...
    @property
    def repository(self) -> ProxyAudit | None: ...
