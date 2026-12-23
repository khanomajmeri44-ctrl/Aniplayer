from __future__ import annotations

import numpy as np
from ab_monitor.hardsub.ocr import TextBox
from ab_monitor.hardsub.tracking import Observation, TrackBuilder


def region(x: int, y: int = 120) -> TextBox:
    return TextBox(np.array([[x, y], [x + 180, y], [x + 180, y + 30], [x, y + 30]], float), 0.95)


def test_track_keeps_one_layout_over_jitter_and_single_frame_loss() -> None:
    builder = TrackBuilder()
    builder.push(0, [Observation(region(40), "これは字幕です", 0.96)])
    builder.push(1, [Observation(region(41), "これは字幕です", 0.91)])
    builder.push(2, [])
    builder.push(3, [Observation(region(39), "これは字幕です", 0.94)])
    tracks = builder.finish()
    assert len(tracks) == 1
    assert list(tracks[0].boxes) == [0, 1, 2, 3]
    assert tracks[0].stationary
    assert tracks[0].layout_box(0).center == tracks[0].layout_box(3).center


def test_text_change_at_same_location_and_cut_end_previous_track() -> None:
    builder = TrackBuilder()
    builder.push(0, [Observation(region(40), "第一話", 0.97)])
    builder.push(1, [Observation(region(40), "第一話", 0.98)])
    builder.push(2, [Observation(region(40), "第二話", 0.98)])
    builder.push(3, [Observation(region(40), "第二話", 0.98)])
    builder.push(4, [Observation(region(40), "第二話", 0.98)], cut=True)
    builder.push(5, [Observation(region(40), "第二話", 0.98)])
    assert [list(track.boxes) for track in builder.finish()] == [[0, 1], [2, 3], [4, 5]]


def test_moving_track_retains_motion_and_separate_lines_at_same_time() -> None:
    builder = TrackBuilder()
    for frame in range(6):
        builder.push(frame, [
            Observation(region(40 + frame * 6, 60), "移動する案内", 0.96),
            Observation(region(40), "これは字幕です", 0.96),
        ])
    moving, static = builder.finish()
    assert not moving.stationary and static.stationary
    assert moving.layout_box(0).center != moving.layout_box(5).center
    assert static.layout_box(0).center == static.layout_box(5).center


def test_ocr_falls_back_to_cpu_in_lazy_model_loading(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from ab_monitor.hardsub.config import resolve_config
    from ab_monitor.hardsub.ocr import RapidOcrEngine

    requested: list[bool] = []

    class Engine:
        def __init__(self, *, params):
            self.cuda = params.get("EngineConfig.onnxruntime.use_cuda", False)
            requested.append(self.cuda)

        def _load_det_model(self):
            if self.cuda:
                raise RuntimeError("CUDA init failed")
            session = SimpleNamespace(get_providers=lambda: ["CPUExecutionProvider"])
            return SimpleNamespace(session=SimpleNamespace(session=session))

    monkeypatch.setattr("rapidocr.RapidOCR", Engine)
    monkeypatch.setattr(RapidOcrEngine, "_probe_cuda", staticmethod(lambda _config: True))
    engine = RapidOcrEngine(resolve_config(None), model_root_dir=tmp_path, mode="det")
    assert requested == [True, False]
    assert not engine.using_gpu


def test_keyframe_analysis_refines_short_text_and_keeps_static_run() -> None:
    from types import SimpleNamespace

    from ab_monitor.hardsub.config import resolve_config
    from ab_monitor.hardsub.pipeline import HardsubPipeline
    from ab_monitor.hardsub.spans import TextSpan

    box = region(40)
    frames = [np.full((180, 320, 3), 90, np.uint8) for _ in range(16)]
    for index, frame in enumerate(frames):
        frame[123:130, 45:50] = 113 if index == 2 else 91 if index >= 5 else 90

    def detect(frame):
        return [box] if frame[124, 46, 0] != 90 else []

    def recognize(frame, _box):
        return ("短い看板" if frame[124, 46, 0] == 113 else "字幕です"), 0.98

    # Quantized crop identity does not change across the static frames.
    reader = SimpleNamespace(meta=SimpleNamespace(width=320, height=180, fps=24),
                             frames=lambda: iter(frames))
    pipeline = HardsubPipeline(resolve_config(None), SimpleNamespace(detect=detect),
                               SimpleNamespace(recognize=recognize), None, checkpoint=lambda: None)
    tracks = pipeline.analyze_pass(reader, [TextSpan(0, 16)], on_progress=lambda _index: None)
    assert [(track.text, list(track.boxes)) for track in tracks] == [
        ("短い看板", [2]), ("字幕です", list(range(5, 16))),
    ]
    assert pipeline.stats.detection_frames < len(frames)


def test_visual_translation_is_bounded_persisted_and_resumable() -> None:
    import json

    from ab_monitor.hardsub.translation import translate_tracks

    builder = TrackBuilder()
    for index in range(39):
        builder.push(index, [Observation(region(40), f"台詞 {index}", 0.99)], cut=True)
    tracks = builder.finish()
    batches: list[list[dict]] = []

    class Model:
        def chat_json(self, messages, max_tokens=900):
            prompt = messages[-1]["content"]
            if "台词清单" in prompt:
                return {"style": "译文简洁"}
            rows = json.loads(prompt)["lines"]
            batches.append(rows)
            return {"lines": [{"id": cue["id"], "zh": f"译 {cue['text']}"} for cue in rows]}

    stored: list[dict] = []
    arguments = {"title": "番剧", "signature": "model-version", "sleep": lambda _seconds: None,
                 "checkpoint": lambda: None, "persist": stored.append}
    translations = translate_tracks(Model(), tracks, None, **arguments)
    assert len(translations) == 39
    assert [len(batch) for batch in batches] == [16, 16, 7]
    assert batches[0][0]["region"]["max_lines"] == 2
    assert len(stored) == 3
    assert translate_tracks(Model(), tracks, stored[-1], **arguments) == translations
    assert len(batches) == 3


def test_renderer_uses_clean_frame_from_same_shot_and_keeps_buffered_timestamps(monkeypatch) -> None:
    from types import SimpleNamespace

    from ab_monitor.hardsub.config import resolve_config
    from ab_monitor.hardsub.frame_packets import FrameStamp
    from ab_monitor.hardsub.pipeline import HardsubPipeline

    builder = TrackBuilder()
    for index in (0, 1):
        builder.push(index, [Observation(region(40), "画面文字", 0.98)])
    tracks = builder.finish()
    output: list[int] = []
    references: list[int | None] = []

    class Reader:
        current_stamp = None

        def frames(self):
            for value, time in [(50, 0), (52, 42), (54, 83), (200, 160)]:
                self.current_stamp = FrameStamp(time, 40)
                yield np.full((180, 320, 3), value, np.uint8)

    def replace(_frame, _box, _layout_box, _appearance, _layout, *, clean_reference, stable_mask=None):
        references.append(int(clean_reference[0, 0, 0]) if clean_reference is not None else None)
        return True

    monkeypatch.setattr("ab_monitor.hardsub.pipeline.inspect_region", lambda *_args: object())
    monkeypatch.setattr("ab_monitor.hardsub.pipeline.prepare_erase_mask", lambda *_args: None)
    renderer = SimpleNamespace(prepare=lambda *_args, **_kwargs: object(), replace=replace)
    writer = SimpleNamespace(write=lambda _frame, stamp: output.append(stamp.pts))
    pipeline = HardsubPipeline(resolve_config(None), None, None, renderer, checkpoint=lambda: None)
    pipeline.stats.total_frames = 4
    pipeline.render_pass(Reader(), writer, tracks, {tracks[0].translation_key: "画面文字"},
                         shorten=lambda *_args: "", on_progress=lambda _index: None)
    assert references == [54, 54] and output == [0, 42, 83, 160]


def test_persistent_corner_mark_crossing_scene_cuts_is_preserved() -> None:
    builder = TrackBuilder(image_height=360, image_width=640, fps=24)
    fixed = TextBox(np.array([[18, 12], [110, 12], [110, 32], [18, 32]], float), 0.98)
    for index in range(0, 360, 4):
        builder.push(index, [Observation(fixed, "テレビ局", 0.99)], cut=index > 0 and index % 36 == 0)
    assert not builder.finish()


def test_aligned_dialogue_lines_are_translated_as_a_block() -> None:
    from ab_monitor.hardsub.tracking import merge_subtitle_lines

    one = Observation(region(48, 130), "第一行", 0.97)
    two = Observation(region(52, 163), "第二行", 0.96)
    banner = Observation(region(40, 54), "画面奥", 0.96)
    result = merge_subtitle_lines([two, banner, one], image_height=210)
    assert [entry.text for entry in result] == ["画面奥", "第一行\n第二行"]
    assert result[1].box.height == 63


def test_hardsub_starts_without_optional_ocr_dependencies() -> None:
    import os
    import subprocess
    import sys
    from pathlib import Path

    script = """
import sys
from importlib.abc import MetaPathFinder

class NoOCR(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in {"numpy", "cv2", "rapidocr", "onnxruntime"}:
            raise ImportError("OCR extra intentionally absent")
        return None

sys.meta_path.insert(0, NoOCR())
from ab_monitor.hardsub import HardsubService, engine_available
assert HardsubService and not engine_available()
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "backend")}
    result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_real_video_ocr_jitter_merges_instead_of_exploding() -> None:
    """生产实测: 真实视频逐帧 OCR 对同一行中文产生抖动读法, 0.80 容差下
    2 分钟片段膨胀 13433 条 track; 放宽到 0.62+长度护栏后应回归合并。"""
    builder = TrackBuilder()
    reads = ["世界最强的魔女 就此开始", "世界最强的魔女 就此开始。", "世界最強的魔女 就此开始",
             "世界最强的魔女 就此开始!", "世界最强的魔女 就此开始"]
    for frame, text in enumerate(reads):
        builder.push(frame, [Observation(region(40 + frame % 3), text, 0.9)])
    tracks = builder.finish()
    assert len(tracks) == 1
    assert tracks[0].text == "世界最强的魔女 就此开始"


def test_different_sentences_stay_separate_after_tolerance_widening() -> None:
    builder = TrackBuilder()
    builder.push(0, [Observation(region(40), "おはよう、先輩！", 0.95)])
    builder.push(1, [Observation(region(40), "今日はいい天気ですね", 0.95)])
    builder.push(2, [Observation(region(40), "本当ですね", 0.95)])
    tracks = builder.finish()
    assert len(tracks) == 3
