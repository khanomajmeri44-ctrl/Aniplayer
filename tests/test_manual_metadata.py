"""网页端手动修改刮削信息: apply_manual_metadata 的绑定/覆盖/封面契约。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from ab_monitor.repositories.media import MediaRepository
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.media_library import MediaLibraryService
from capability_test_support import inject_media_test_ports


def _service(tmp_path: Path, bgm: Any) -> tuple[MediaLibraryService, MediaRepository, Path]:
    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    repository = MediaRepository(state)
    static_dir = tmp_path / "static"
    service = object.__new__(MediaLibraryService)
    service.repository = repository
    service.tmdb = SimpleNamespace(enabled=lambda: False)
    service.runtime = inject_media_test_ports(SimpleNamespace(
        monitor=SimpleNamespace(bgm=bgm, cache=SimpleNamespace(), settings=SimpleNamespace(static_dir=static_dir)),
        repository=state,
    ))
    return service, repository, static_dir


def _seed_item(repository: MediaRepository) -> dict[str, Any]:
    repository.create_root({
        "name": "本地媒体", "path": "/media/library", "host_path": "/media/library",
        "enabled": True, "metadata_language": "zh-CN", "source_priority": ["bangumi", "tmdb"],
        "scan_interval_seconds": 0,
    })
    return repository.upsert_item(1, "测试作品 (2010)", {
        "folder_name": "测试作品 (2010)", "title": "错误匹配的标题", "original_title": "Wrong Match",
        "normalized_title": "wrongmatch", "year": 2020, "season": 1, "installment_kind": "tv",
        "scrape_state": "matched", "match_confidence": 0.9,
        "metadata": {"summary": "旧的错误简介", "images": {"large": "https://example.com/wrong.jpg"}, "provider_hints": {}},
    })


def test_manual_bangumi_id_rebinds_and_replays_overrides(tmp_path: Path) -> None:
    class Bgm:
        calls: ClassVar[list[int]] = []

        @staticmethod
        def subject(subject_id: int, force_refresh: bool = False) -> dict[str, Any]:
            del force_refresh
            Bgm.calls.append(subject_id)
            return {"id": subject_id, "name_cn": "正确的名字", "name": "Right Match", "date": "2010-04-01", "platform": "TV", "images": {"large": "https://example.com/right.jpg"}}

    service, repository, _ = _service(tmp_path, Bgm())
    seeded = _seed_item(repository)
    item_id = int(seeded["id"])

    # 模拟重刮削: provider 元数据覆盖行字段(标题被冲掉), 由 apply_manual_metadata 重放 manual。
    def fake_scrape(item_id_: int, *, force: bool = False) -> dict[str, Any]:
        del force
        stored = repository.get_item(item_id_) or {}
        hint = int(((stored.get("metadata") or {}).get("provider_hints") or {}).get("bangumi_subject_id") or 0)
        subject = Bgm.subject(hint) if hint else {"name_cn": "provider title", "name": "provider", "images": {}}
        return repository.apply_item_metadata(
            item_id_,
            {
                "title": str(subject.get("name_cn") or "provider title"), "original_title": str(subject.get("name") or ""),
                "normalized_title": "rightmatch", "year": 2010, "bangumi_subject_id": hint or None,
                "metadata": {"summary": "正确简介", "images": subject.get("images") or {}, "provider_hints": {"bangumi_subject_id": hint} if hint else {}},
            },
            state="matched", confidence=1.0,
        )

    service.scrape_item = fake_scrape  # type: ignore[method-assign]

    result = service.apply_manual_metadata(str(seeded["library_key"]), {
        "bangumi_subject_id": 265,
        "title": "我的手写名", "original_title": "My Manual Title", "year": 2011,
    })

    assert Bgm.calls == [265]
    assert result["title"] == "我的手写名"
    assert result["original_title"] == "My Manual Title"
    assert result["year"] == 2011
    assert result["bangumi_subject_id"] == 265
    stored = repository.get_item(item_id)
    assert stored is not None
    metadata = stored["metadata"]
    assert metadata["provider_hints"]["bangumi_subject_id"] == 265
    assert metadata["manual"]["title"] == "我的手写名"
    # 目录载荷合并 manual: media_library 虚拟条目构建时读取 metadata.manual。
    assert metadata["manual"]["original_title"] == "My Manual Title"


def test_manual_clear_semantics_and_cover_upload(tmp_path: Path) -> None:
    class Bgm:
        @staticmethod
        def subject(subject_id: int, force_refresh: bool = False) -> dict[str, Any]:
            del force_refresh
            return {"id": subject_id, "name": "subject", "images": {}}

    service, repository, static_dir = _service(tmp_path, Bgm())
    seeded = _seed_item(repository)
    service.scrape_item = lambda item_id, *, force=False: repository.get_item(item_id) or {}  # type: ignore[method-assign]

    # 封面: 合法 JPG 写入 static/media-covers 并回传 /static 地址。
    cover_url = service.apply_manual_metadata(
        str(seeded["library_key"]), {}, cover=("cover.jpg", b"\xff\xd8\xff\xe0fakejpg"),
    )["metadata"]["manual"]["cover"]
    assert cover_url.startswith("/static/media-covers/")
    assert len(list((static_dir / "media-covers").glob("*"))) == 1

    # 非图片内容拒绝。
    with pytest.raises(ValueError, match="JPG"):
        service.apply_manual_metadata(str(seeded["library_key"]), {}, cover=("fake.jpg", b"not-an-image"))

    # 清除语义: bangumi_subject_id=0 清 hint+行绑定, 标题空串清 manual, clear_cover 清封面。
    result = service.apply_manual_metadata(str(seeded["library_key"]), {
        "bangumi_subject_id": 0, "title": "", "clear_cover": True,
    })
    assert result["metadata"]["manual"].get("cover") is None
    assert result["metadata"]["provider_hints"].get("bangumi_subject_id") is None
    assert result["metadata"]["manual"].get("title") is None
    assert result["bangumi_subject_id"] is None
