"""Data minimization and bounded retention for durable diagnostic events."""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .models import AuditEvent

_MAX_EVENTS = 10_000
_KEEP_EVENTS = 9_000


def audit_payload(action: str, resource: str, details: Any) -> tuple[str, dict[str, Any]]:
    """Apply the same allowlist to all writers and non-destructive historical reads."""
    source = details if isinstance(details, dict) else {}
    if action in {"invite.create", "auth.invite_register"}:
        # Legacy records used the code itself (including all-numeric codes)
        # or the recipient's email address as the resource. Never parse it.
        public: dict[str, Any] = {
            key: source[key] for key in ("invite_id", "max_uses", "expires_days")
            if type(source.get(key)) is int and source[key] >= 0
        }
        if source.get("via") == "agent":
            public["via"] = "agent"
        return "invite", public
    if action.startswith("auth.qr."):
        return "qr-login", {}
    if action == "user.delete":
        return resource, {k: source[k] for k in ("role", "personal_state_cleaned") if k in source}
    return resource, source


def trim_events(db: Session, newest: AuditEvent) -> None:
    """Count rows only when the primary key range could exceed the limit."""
    db.flush()
    first = db.scalar(select(func.min(AuditEvent.id)))
    if first is None or newest.id - first < _MAX_EVENTS:
        return
    # Imports and manual migrations can leave gaps. An ID difference alone
    # cannot justify deleting anything from an existing audit history.
    count = int(db.scalar(select(func.count()).select_from(AuditEvent)) or 0)
    if count > _MAX_EVENTS:
        oldest_ids = select(AuditEvent.id).order_by(AuditEvent.id).limit(count - _KEEP_EVENTS)
        db.execute(delete(AuditEvent).where(AuditEvent.id.in_(oldest_ids)))
