"""Daily owner budget. Persist provider usage independently of final run status."""

import time
from datetime import date
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert

from ..repositories.models import AgentTokenCharge as Charge
from ..repositories.models import AgentTokenLimit as Limit
from .usage import RunUsageTracker


def set_limit(repo: Any, owner: str, limit: int | None) -> None:
    with repo.session() as db, db.begin():
        if limit is None:
            db.execute(delete(Limit).where(Limit.owner_id == owner))
        else:
            stmt = insert(Limit).values(owner_id=owner, daily_limit=limit)
            db.execute(stmt.on_conflict_do_update(index_elements=["owner_id"], set_={"daily_limit": limit}))


def balance(repo: Any, owner: str) -> dict[str, Any]:
    day = date.today().isoformat()
    with repo.session() as db:
        limit = db.scalar(select(Limit.daily_limit).where(Limit.owner_id == owner))
        incoming, outgoing, used = db.execute(
            select(func.sum(Charge.input_tokens), func.sum(Charge.output_tokens), func.sum(Charge.total_tokens)).where(
                Charge.owner_id == owner, Charge.day == day
            )
        ).one()
    return dict(
        day=day,
        daily_limit=limit,
        input_tokens=incoming or 0,
        output_tokens=outgoing or 0,
        used=used or 0,
        remaining=None if limit is None else max(0, limit - (used or 0)),
    )


def require_balance(repo: Any, owner: str) -> None:
    if balance(repo, owner)["remaining"] == 0:
        raise ValueError("今日小寻 Token 额度已用完，明天重置")


def meter(repo: Any, owner: str, run_id: str) -> RunUsageTracker:
    def charge(usage: dict[str, int], model: str) -> None:
        now = time.time()
        incoming, outgoing = usage["prompt_tokens"], usage["completion_tokens"]
        with repo.session() as db, db.begin():
            db.add(
                Charge(
                    owner_id=owner,
                    run_id=run_id,
                    model=model[:128],
                    created_at=now,
                    day=date.fromtimestamp(now).isoformat(),
                    input_tokens=incoming,
                    output_tokens=outgoing,
                    total_tokens=max(usage["total_tokens"], incoming + outgoing),
                )
            )

    return RunUsageTracker(charge=charge, before_request=lambda: require_balance(repo, owner))
