from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pytest
from ab_monitor.aisubs.translation import translate_batch
from ab_monitor.hardsub.config import resolve_config
from ab_monitor.hardsub.ocr import TextBox
from ab_monitor.hardsub.pipeline import HardsubPipeline
from ab_monitor.hardsub.spans import TextSpan
from ab_monitor.hardsub.tracking import Observation, TextTrack, TrackBuilder
from ab_monitor.hardsub.translation import translate_tracks


def _box(y: int = 72, score: float = 0.96) -> TextBox:
    return TextBox(np.array([[50, y], [210, y], [210, y + 25], [50, y + 25]], float), score)


def _analyze(reads: dict[int, tuple[str, float]], *, detector_score: float = 0.96
             ) -> list[TextTrack]:
    box = _box(score=detector_score)
    frames = [np.full((180, 320, 3), 16 + 8 * index, dtype=np.uint8) for index in range(12)]

    # Vary the crop without causing a shot cut or reusing the OCR cache key.
    def ocr_read(frame: np.ndarray) -> tuple[str, float]:
        return reads.get((int(frame[0, 0, 0]) - 16) // 8, ("", 0.0))

    reader = SimpleNamespace(meta=SimpleNamespace(width=320, height=180, fps=24),
                             frames=lambda: iter(frames))
    pipeline = HardsubPipeline(
        resolve_config({"text_score": 0.55}),
        SimpleNamespace(detect=lambda frame: [box] if ocr_read(frame)[0] else []),
        SimpleNamespace(recognize=lambda frame, _box: ocr_read(frame)),
        None, checkpoint=lambda: None,
    )
    return pipeline.analyze_pass(reader, [TextSpan(0, len(frames))], on_progress=lambda _index: None)


@pytest.mark.parametrize(("text", "score"), [
    ("忘れ物案内", 0.54),
    ("忘れ物案内", float("inf")),
    ("□□？・", 0.94),
    ("注\ufffd意", 0.94),
    ("A ### % @ /", 0.96),
    ("111:35", 0.96),
    ("ロロロロロ", 0.94),
])
def test_confidence_and_ocr_noise_are_filtered_before_translation(text: str, score: float) -> None:
    assert _analyze({0: (text, score), 4: (text, score)}) == []


@pytest.mark.parametrize("text", ["駅", "出口", "커피", "SALE 50%", "ＡＩ：休止中"])
def test_readable_short_signs_and_mixed_text_still_translate(text: str) -> None:
    assert len(_analyze({0: (text, 0.95)})) == 1


def test_moderate_ocr_requires_two_matching_observations() -> None:
    assert _analyze({0: ("メンテナンス中", 0.70)}) == []
    assert _analyze({0: ("メンテナンス中", 0.70), 4: ("メンテナンヌ中", 0.70)}) == []
    assert _analyze({0: ("メンテナンス中", 0.96)}, detector_score=0.70) == []
    assert _analyze({0: ("メンテナンス中", 0.96)}, detector_score=float("nan")) == []
    assert [track.text for track in _analyze({
        0: ("メンテナンス中", 0.70), 4: ("メンテナンス中", 0.72),
    })] == ["メンテナンス中"]


def test_explicitly_unreadable_frame_is_not_covered_by_interpolation() -> None:
    tracks = _analyze({0: ("立入禁止", 0.95), 4: ("■■■", 0.94), 8: ("立入禁止", 0.95)})
    assert [list(track.boxes) for track in tracks] == [[0], [8]]


def test_unreadable_fragment_breaks_only_its_overlapping_track() -> None:
    builder = TrackBuilder()
    rows = [Observation(_box(), "立入禁止", 0.95), Observation(_box(y=104), "営業中", 0.94)]
    fragment = TextBox(np.array([[50, 72], [98, 72], [98, 97], [50, 97]], float), 0.93)
    builder.push(0, rows)
    builder.push(4, [rows[1]], unreadable=[fragment])
    builder.push(8, rows)
    tracks = builder.finish()
    assert [list(track.boxes) for track in tracks if track.text == "立入禁止"] == [[0], [8]]
    assert [list(track.boxes) for track in tracks if track.text == "営業中"] == [list(range(9))]


def test_visual_model_can_skip_a_line_without_a_retry() -> None:
    model = SimpleNamespace(chat_json=lambda messages, **_kwargs: {
        "lines": [{"id": "t00001", "skip": True}, {"id": "t00002", "zh": "营业中"}],
    })
    outcome = translate_batch(model, [
        {"id": "t00001", "text": "判読不能"},
        {"id": "t00002", "text": "営業中"},
    ], title="", visual=True, max_retries=0)
    assert outcome.lines == {"t00002": "营业中"}
    assert outcome.failures == []
    assert outcome.retries == 0


def test_model_skips_are_cached_and_do_not_end_translation_early() -> None:
    builder = TrackBuilder()
    for frame in range(33):
        builder.push(frame, [Observation(_box(), f"掲示板 {frame}", 0.95)], cut=True)
    tracks = builder.finish()
    calls: list[str] = []
    states: list[dict] = []

    def translate(messages: list[dict[str, str]], **_kwargs) -> dict:
        user = messages[-1]["content"]
        if "台词清单" in user:
            return {"style": "简短"}
        assert "skip" in messages[0]["content"]
        lines = json.loads(user)["lines"]
        calls.extend(row["text"] for row in lines)
        return {"lines": [
            {"id": row["id"], "zh": "告示板"} if row["text"] == "掲示板 32"
            else {"id": row["id"], "skip": True}
            for row in lines
        ]}

    model = SimpleNamespace(chat_json=translate)
    args = dict(title="", signature="test", sleep=lambda _seconds: None,
                checkpoint=lambda: None, persist=states.append)
    translated = translate_tracks(model, tracks, None, **args)
    assert translated == {"scene:掲示板 32": "告示板"}
    assert len(calls) == 33
    assert translate_tracks(model, tracks, states[-1], **args) == translated
    assert len(calls) == 33
