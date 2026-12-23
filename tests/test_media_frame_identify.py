"""低置信度截帧画面识别(刮削)的行为契约。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.services.media_library import MediaLibraryService
from capability_test_support import inject_media_test_ports, new_media_test_service

from ab_bangumi_monitor import AppSettingsStore


class MemoryCache:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], Any] = {}

    def get(self, namespace: str, key: str, _ttl: float) -> Any:
        return self.rows.get((namespace, key))

    def set(self, namespace: str, key: str, value: Any) -> None:
        self.rows[(namespace, key)] = value


CANDIDATES = [
    {"provider": "bangumi", "provider_id": "111", "title": "候选甲", "year": "2024-01-01", "score": 0.45},
    {"provider": "bangumi", "provider_id": "222", "title": "候选乙", "year": "2023-01-01", "score": 0.31},
]

ITEM = {
    "id": 7,
    "root_id": 3,
    "title": "某疑似作品",
    "folder_name": "某疑似作品",
    "season": 1,
    "installment_kind": "tv",
    "metadata": {},
}


def _service(
    *,
    toggle: bool,
    vision: Any = lambda _messages: {"provider": "unknown", "provider_id": "", "confidence": 0.0, "explanation": ""},
    files: list[dict[str, Any]] | None = None,
    raised: list[str] | None = None,
    host_path: str = "",
) -> MediaLibraryService:
    """Bare MediaLibraryService: low-confidence candidates + controllable vision AI."""
    ai_settings = {"scrape_frame_identify": toggle}
    settings_store = SimpleNamespace(private_payload=lambda: {"ai": ai_settings})

    class Client:
        @staticmethod
        def available() -> bool:
            return True

        @staticmethod
        def chat_json(messages: list[dict[str, Any]], max_tokens: int = 900, **_kw: Any) -> dict[str, Any]:
            del max_tokens
            if isinstance(vision, Exception):
                raise vision
            if raised is not None:
                raised.append("called")
            return vision(messages)

    service = new_media_test_service()
    applied: list[dict[str, Any]] = []

    def apply_item_metadata(item_id: int, metadata: dict[str, Any], *, state: str, confidence: float) -> dict[str, Any]:
        applied.append({"item_id": item_id, "metadata": metadata, "state": state, "confidence": confidence})
        return {"state": state, "confidence": confidence}

    service.repository = SimpleNamespace(
        get_item=lambda _item_id: dict(ITEM),
        get_root=lambda _root_id: {"host_path": host_path},
        files_for_item=lambda _item_id, include_path=True: files if files is not None else [
            {"relative_path": "EP01.mkv", "size": 900_000_000, "fingerprint": "fp1",
             "mtime_ns": 1, "filename": "EP01.mkv"},
        ],
        replace_candidates=lambda _item_id, rows: rows,
        apply_item_metadata=apply_item_metadata,
    )
    service.runtime = inject_media_test_ports(SimpleNamespace(
        monitor=SimpleNamespace(
            ai_client=lambda: Client(),
            app_settings=settings_store,
            cache=MemoryCache(),
            video_metadata=lambda _path: {"duration": 1420.0},
            settings=SimpleNamespace(ffmpeg_path="ffmpeg"),
            bgm=SimpleNamespace(
                subject=lambda _id: {"id": 111, "name_cn": "候选甲", "name": "", "images": {}, "rating": {}, "date": "2024-01-01"},
                episodes=lambda _id: [],
            ),
        ),
    ))
    service.tmdb = SimpleNamespace(enabled=lambda: False)
    service.applied = applied  # type: ignore[attr-defined]
    service._bangumi_candidates = lambda _item, force=False: [dict(row) for row in CANDIDATES]  # type: ignore[method-assign]
    return service


def _fake_frames(count: int = 3) -> list[bytes]:
    return [b"\xff\xd8fake-jpeg-%d" % index for index in range(count)]


def _video_dir(tmp_path: Path) -> str:
    (tmp_path / "EP01.mkv").write_bytes(b"fake-video")
    return str(tmp_path)


def test_frame_identify_disabled_keeps_manual_review(monkeypatch: Any) -> None:
    service = _service(toggle=False)

    def _forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("开关关闭时不得调用画面识别")

    monkeypatch.setattr(MediaLibraryService, "_identify_by_frames", _forbidden)
    result = service.scrape_item(7)

    assert result["state"] == "review"
    assert service.applied and service.applied[0]["state"] == "review"


def test_frame_identify_confident_match_auto_applies_without_review(tmp_path: Path, monkeypatch: Any) -> None:
    seen: dict[str, Any] = {}

    def vision(messages: list[dict[str, Any]]) -> dict[str, Any]:
        seen["content"] = messages[-1]["content"]
        return {"provider": "bangumi", "provider_id": "111", "confidence": 0.93, "explanation": "画面与候选甲一致"}

    monkeypatch.setattr(MediaLibraryService, "_extract_video_frames", lambda self, path, count=3: _fake_frames())
    service = _service(toggle=True, vision=vision, host_path=_video_dir(tmp_path))
    result = service.scrape_item(7)

    assert result["state"] == "matched"
    assert result["frame_identify"] == "auto"
    applied = service.applied[0]
    assert applied["state"] == "matched"
    assert applied["confidence"] == 0.93
    note = (applied["metadata"].get("metadata") or {})["frame_identify"]
    assert note["auto_applied"] is True and note["confidence"] == 0.93
    assert "候选甲" in note["explanation"]
    # 请求必须带图且只允许从给定候选中选择。
    images = [part for part in seen["content"] if part.get("type") == "image_url"]
    assert len(images) == 3
    assert images[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    text = seen["content"][0]["text"]
    assert "provider_id" in text and "222" in text


def test_frame_identify_uncertain_falls_back_to_manual_review(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(MediaLibraryService, "_extract_video_frames", lambda self, path, count=3: _fake_frames())
    service = _service(toggle=True, vision=lambda _messages: {"provider": "unknown", "provider_id": "", "confidence": 0.2, "explanation": "画面不足"}, host_path=_video_dir(tmp_path))
    result = service.scrape_item(7)

    assert result["state"] == "review"
    assert result["frame_identify"] == "attempted"
    applied = service.applied[0]
    # review 路径的元数据嵌在 metadata 键下(保留原条目字段)。
    note = (applied["metadata"].get("metadata") or {}).get("frame_identify") or {}
    assert note.get("auto_applied") is False
    # AI 的解释必须带给人工确认者。
    assert "画面不足" in str(note.get("note"))
    assert "20%" in str(note.get("note"))
    assert "人工确认" in str(note.get("note"))


def test_frame_identify_low_confidence_match_still_requires_review(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(MediaLibraryService, "_extract_video_frames", lambda self, path, count=3: _fake_frames())
    service = _service(toggle=True, vision=lambda _messages: {"provider": "bangumi", "provider_id": "111", "confidence": 0.6, "explanation": "不太确定"}, host_path=_video_dir(tmp_path))
    result = service.scrape_item(7)

    assert result["state"] == "review"
    applied = service.applied[0]
    note = (applied["metadata"].get("metadata") or {}).get("frame_identify") or {}
    assert note.get("auto_applied") is False
    # 有倾向但未达采用线: 提示里带 AI 倾向, 帮助确认者取舍。
    assert "不太确定" in str(note.get("note"))
    assert "60%" in str(note.get("note"))


def test_frame_identify_call_failure_falls_back_to_manual_review(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(MediaLibraryService, "_extract_video_frames", lambda self, path, count=3: _fake_frames())
    service = _service(toggle=True, vision=RuntimeError("vision unavailable"), host_path=_video_dir(tmp_path))
    result = service.scrape_item(7)

    assert result["state"] == "review"
    assert result["frame_identify"] == "attempted"


def test_frame_identify_without_video_files_never_calls_ai(monkeypatch: Any) -> None:
    raised: list[str] = []
    service = _service(toggle=True, vision=lambda _m: {}, raised=raised, files=[])
    monkeypatch.setattr(MediaLibraryService, "_extract_video_frames", lambda self, path, count=3: _fake_frames())
    result = service.scrape_item(7)

    assert raised == []
    assert result["state"] == "review"


def test_extract_video_frames_seeks_expected_positions() -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: Any) -> SimpleNamespace:
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=b"\xff\xd8frame")

    service = _service(toggle=True, vision=lambda _m: {})
    import ab_monitor.services.media_library as ml

    original_run = ml.subprocess.run
    ml.subprocess.run = fake_run
    try:
        frames = service._extract_video_frames(Path("/media/anime/EP01.mkv"))
    finally:
        ml.subprocess.run = original_run

    assert len(frames) == 3
    # 1420s: 12% ≈ 170.4s, 50% = 710s, 85% = 1207s; 画面缩到 640 宽。
    def seek_at(argv: list[str]) -> str:
        return argv[argv.index("-ss") + 1]

    assert seek_at(calls[0]) == "170.40"
    assert seek_at(calls[1]) == "710.00"
    assert seek_at(calls[2]) == "1207.00"
    assert any("640" in arg for arg in calls[0])


def test_frame_identify_result_is_cached(tmp_path: Path, monkeypatch: Any) -> None:
    calls = {"vision": 0, "frames": 0}

    def vision(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        calls["vision"] += 1
        return {"provider": "bangumi", "provider_id": "111", "confidence": 0.9, "explanation": "一致"}

    def fake_frames(self: Any, path: Path, count: int = 3) -> list[bytes]:
        calls["frames"] += 1
        return _fake_frames()

    monkeypatch.setattr(MediaLibraryService, "_extract_video_frames", fake_frames)
    service = _service(toggle=True, vision=vision, host_path=_video_dir(tmp_path))
    first = service.scrape_item(7)
    second = service.scrape_item(7)

    assert first["state"] == second["state"] == "matched"
    # 缓存命中: 重扫不再截帧、不再调用视觉模型。
    assert calls == {"vision": 1, "frames": 1}
    cache = service.runtime.monitor.cache
    cached_rows = [value for (_ns, _key), value in cache.rows.items()]
    assert cached_rows and cached_rows[0]["confidence"] == 0.9


def test_settings_store_round_trips_scrape_frame_identify(tmp_path: Path) -> None:
    store = AppSettingsStore(tmp_path / "settings.json")
    assert store.data["ai"]["scrape_frame_identify"] is False

    store.update_from_payload({"ai": {"scrape_frame_identify": True}})
    assert store.data["ai"]["scrape_frame_identify"] is True

    store.save()
    reloaded = AppSettingsStore(tmp_path / "settings.json")
    assert reloaded.data["ai"]["scrape_frame_identify"] is True
