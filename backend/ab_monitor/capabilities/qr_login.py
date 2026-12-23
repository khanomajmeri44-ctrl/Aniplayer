"""QR ticket storage and user lookup; no account administration capability."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol


class QrTicketRepository(Protocol):
    def create_qr_login_ticket(self, ticket_id: str, secret_hash: str, requester_device: str, expires_at: float) -> dict[str, Any]: ...
    def inspect_qr_login_ticket(self, ticket_id: str, secret_hash: str) -> dict[str, Any] | None: ...
    def approve_qr_login_ticket(self, ticket_id: str, secret_hash: str, user_id: str) -> dict[str, Any] | None: ...
    def consume_qr_login_ticket(self, ticket_id: str, secret_hash: str) -> dict[str, Any] | None: ...
    def cancel_qr_login_ticket(self, ticket_id: str, secret_hash: str) -> dict[str, Any] | None: ...


@dataclass(frozen=True, slots=True)
class QrLoginCapabilities:
    user_lookup: Callable[[str], dict[str, Any] | None]


class QrLoginRuntime(Protocol):
    @property
    def qr_login(self) -> QrLoginCapabilities: ...
    @property
    def repository(self) -> QrTicketRepository: ...
