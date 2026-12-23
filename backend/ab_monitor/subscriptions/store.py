"""Project-owned subscription rows consumed by catalog, downloads and upload."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..repositories.models import SubscriptionBangumi, SubscriptionRss, SubscriptionTorrent
from ..repositories.state import StateRepository

# 引擎命名空间必须与媒体虚拟 id(MEDIA_ID_OFFSET=1e9) 分段: 订阅卡目录 id 与
# 媒体卡虚拟 id 相等时目录返回重复 id, 前端 React key 冲突会复制卡片(生产
# 2026-10-26: 订阅 1000000001 与媒体 1 同 id)。新分配一律 >=2e9; 1e9 段的
# 存量行由一次性数据迁移搬入 2e9 段。
ENGINE_ID_BASE = 2_000_000_000


def payload_json(row: dict[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))


def identifier(row: dict[str, Any]) -> int:
    value = row.get("id")
    if value is None:
        raise ValueError("subscription row has no id")
    return int(value)


def optional_integer(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def bangumi_values(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": identifier(row),
        "deleted": optional_integer(row.get("deleted")),
        "rss_link": str(row.get("rss_link") or ""),
        "payload_json": payload_json(row),
    }


def rss_values(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": identifier(row),
        "url": str(row.get("url") or ""),
        "payload_json": payload_json(row),
    }


def torrent_values(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": identifier(row),
        "bangumi_id": optional_integer(row.get("bangumi_id")),
        "rss_id": optional_integer(row.get("rss_id")),
        "payload_json": payload_json(row),
    }


def _upsert(db: Any, model: type[Any], values: list[dict[str, Any]]) -> None:
    if not values:
        return
    statement = sqlite_insert(model).values(values)
    columns = [column for column in values[0] if column != "id"]
    db.execute(statement.on_conflict_do_update(
        index_elements=[model.id],
        set_={column: getattr(statement.excluded, column) for column in columns},
    ))


class SqliteSubscriptionStore:
    def __init__(self, repository: StateRepository, *, execution: ExecutionControl | None = None) -> None:
        self.repository = repository
        self.execution = execution if execution is not None else ContextExternalExecution()

    def read_rows(self, query: Any) -> list[dict[str, Any]]:
        self.execution.checkpoint()
        try:
            with self.repository.session() as db:
                result = [json.loads(payload) for payload in db.scalars(query).all()]
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return result

    @staticmethod
    def _active(model: type[SubscriptionBangumi]) -> Any:
        return or_(model.deleted.is_(None), model.deleted == 0)

    def bangumi_items(self) -> list[dict[str, Any]]:
        return self.read_rows(select(SubscriptionBangumi.payload_json)
                          .where(self._active(SubscriptionBangumi))
                          .order_by(SubscriptionBangumi.id))

    def rss_items(self) -> list[dict[str, Any]]:
        return self.read_rows(select(SubscriptionRss.payload_json).order_by(SubscriptionRss.id))

    def torrent_items(self) -> list[dict[str, Any]]:
        return self.read_rows(select(SubscriptionTorrent.payload_json).order_by(SubscriptionTorrent.id))

    def catalog_rows(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        return self.bangumi_items(), self.rss_items(), self.torrent_items()

    def bangumi_by_id(self, identifier: int) -> list[dict[str, Any]]:
        return self.read_rows(select(SubscriptionBangumi.payload_json)
                          .where(SubscriptionBangumi.id == identifier)
                          .where(self._active(SubscriptionBangumi)))

    def torrent_by_id(self, identifier: int) -> list[dict[str, Any]]:
        return self.read_rows(select(SubscriptionTorrent.payload_json).where(SubscriptionTorrent.id == identifier))

    def rss_by_id(self, identifier: int) -> list[dict[str, Any]]:
        return self.read_rows(select(SubscriptionRss.payload_json).where(SubscriptionRss.id == identifier))

    def rss_by_url(self, url: str) -> list[dict[str, Any]]:
        return self.read_rows(select(SubscriptionRss.payload_json)
                          .where(SubscriptionRss.url == url)
                          .order_by(SubscriptionRss.id).limit(1))

    def bangumi_by_rss(self, url: str) -> list[dict[str, Any]]:
        return self.read_rows(select(SubscriptionBangumi.payload_json)
                          .where(SubscriptionBangumi.rss_link == url)
                          .where(self._active(SubscriptionBangumi))
                          .order_by(SubscriptionBangumi.id).limit(1))

    def upsert_rss(self, row: dict[str, Any]) -> None:
        with self.repository.session() as db, db.begin():
            _upsert(db, SubscriptionRss, [rss_values(row)])

    def upsert_bangumi(self, row: dict[str, Any]) -> None:
        with self.repository.session() as db, db.begin():
            _upsert(db, SubscriptionBangumi, [bangumi_values(row)])

    def upsert_torrent(self, row: dict[str, Any]) -> None:
        with self.repository.session() as db, db.begin():
            _upsert(db, SubscriptionTorrent, [torrent_values(row)])

    def delete_rss(self, identifier: int) -> None:
        with self.repository.session() as db, db.begin():
            db.execute(delete(SubscriptionRss).where(SubscriptionRss.id == identifier))
