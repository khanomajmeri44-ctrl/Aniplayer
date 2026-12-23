"""画面文字翻译域测试: 配置解析, 片段构建, 擦除/重绘几何, 识别缓存,
翻译累积器, 服务提交校验/状态/重试, 以及 假 OCR + 真 ffmpeg 管道 的
端到端两轮替换与 AI 字幕完成链式派生。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from ab_monitor.aisubs.service import SubmissionRejected
from ab_monitor.configuration.service import AppSettingsStore
from ab_monitor.hardsub import service as service_module
from ab_monitor.hardsub.ass_merge import external_ass_name
from ab_monitor.hardsub.config import reset_engine_probe, resolve_config
from ab_monitor.hardsub.errors import HardsubError
from ab_monitor.hardsub.frames import FrameReader, FrameWriter, VideoMeta, parse_probe_output
from ab_monitor.hardsub.ocr import TextBox
from ab_monitor.hardsub.pipeline import HardsubPipeline, crop_cache_key
from ab_monitor.hardsub.render import TextRenderer, resolve_font_file
from ab_monitor.hardsub.service import HardsubService, output_name
from ab_monitor.hardsub.spans import build_text_spans, filter_eligible_boxes
from ab_monitor.rules.folder_identity import (
    HARDSUB_VIDEO_MARKER,
    is_extra_release,
    is_hardsub_video,
    parse_media_episode,
)

# --------------------------------------------------------------------- config


def test_resolve_config_clamps_and_defaults() -> None:
    config = resolve_config({"enabled": 1, "scan_stride": 9999, "use_gpu": "WEIRD",
                             "text_score": 2.0, "min_box_height": 1, "detect_language": "JAPAN "})
    assert config.enabled is True
    assert config.scan_stride == 96
    assert config.use_gpu == "auto"
    assert config.text_score == 0.95
    assert config.min_box_height == 6
    assert config.detect_language == "japan"
    assert config.font_for_translation


def test_engine_available_cache_and_reset() -> None:
    reset_engine_probe()
    first = service_module.engine_available()
    # 探测结果被缓存: 两次一致(本机有无 OCR 栈都成立)。
    assert service_module.engine_available() is first
    reset_engine_probe()


# ---------------------------------------------------------------------- spans


def test_build_text_spans_pads_merges_and_clamps() -> None:
    spans = build_text_spans([72, 108, 144], total_frames=1000, stride=36)
    assert len(spans) == 1
    assert spans[0].start_frame == 36 and spans[0].end_frame == 181
    # 间隔超过 merge_gap 的两段独立保留。
    two = build_text_spans([0, 500], total_frames=1000, stride=36)
    assert len(two) == 2
    # 越界命中被丢弃(负帧不存在); 空输入返回空。
    assert build_text_spans([], total_frames=100, stride=36) == []
    edge = build_text_spans([-5, 99], total_frames=100, stride=10)
    assert len(edge) == 1 and edge[0].start_frame == 89 and edge[0].end_frame == 100


def test_filter_eligible_boxes_score_height() -> None:
    image_height = 1080
    big = TextBox(points=np.array([[0, 1000], [200, 1000], [200, 1050], [0, 1050]], dtype=float), score=0.9)
    small = TextBox(points=np.array([[0, 0], [8, 0], [8, 6], [0, 6]], dtype=float), score=0.9)
    weak = TextBox(points=np.array([[0, 500], [100, 500], [100, 550], [0, 550]], dtype=float), score=0.2)
    config = resolve_config({"text_score": 0.55, "min_box_height": 14})
    kept = filter_eligible_boxes([big, small, weak], text_score=config.text_score,
                                 min_box_height=config.min_box_height, image_height=image_height)
    assert kept == [big]


# ---------------------------------------------------------------------- frames


def test_parse_probe_output_builds_meta() -> None:
    payload = json.dumps({"streams": [{"width": 1920, "height": 1080, "avg_frame_rate": "24000/1001"}],
                          "format": {"duration": "24.5"}}).encode()
    meta = parse_probe_output(payload)
    assert meta.width == 1920 and meta.height == 1080
    assert meta.fps == pytest.approx(23.976, abs=0.01)
    assert meta.frame_count == int(24.5 * meta.fps)
    with pytest.raises(HardsubError):
        parse_probe_output(b"not json")
    with pytest.raises(HardsubError):
        parse_probe_output(json.dumps({"streams": [], "format": {}}).encode())


def test_output_name_carries_marker_and_parses_back() -> None:
    name = output_name("Test - 01 [1080p].mkv")
    assert name == f"{HARDSUB_VIDEO_MARKER}Test - 01 [1080p].mkv"
    assert is_hardsub_video(name)
    # 标记文件名必须能被集数解析器还原出同一集(否则媒体库看不见它)。
    episode, season, kind = parse_media_episode(name)
    assert episode == 1.0 and season == 1 and kind == "tv"
    # 不落入特典/credit 排除。
    assert not is_extra_release(name)
    # 括号序号命名的原片同样兼容。
    episode2, _season, _kind = parse_media_episode(output_name("[01] Pilot.mkv"))
    assert episode2 == 1.0


# ----------------------------------------------------------------- render/inpaint


def _write_font(tmp_path: Path) -> Path:
    source = Path(__file__).resolve().parents[1] / "static/fonts/思源黑体 CN Medium.otf"
    target = tmp_path / "思源黑体 CN Medium.otf"
    if source.exists():
        target.write_bytes(source.read_bytes())
    else:  # 兜底: 无源字体时用任意系统字体保持测试可跑
        target.write_bytes(Path("/System/Library/Fonts/Helvetica.ttc").read_bytes())
    return tmp_path


def test_resolve_font_file_prefers_family_match(tmp_path: Path) -> None:
    _write_font(tmp_path)
    (tmp_path / "其他字体.otf").write_bytes(b"")
    found = resolve_font_file(tmp_path, "思源黑体 CN Medium")
    assert found is not None and found.stem == "思源黑体 CN Medium"


# ------------------------------------------------------------------ pipeline


def test_crop_cache_key_stable_for_static_text() -> None:
    image = np.zeros((200, 400, 3), dtype=np.uint8)
    image[70:130, 40:370] = 180  # 有内容的背景: 位移会采样到不同像素
    box = TextBox(points=np.array([[50, 80], [350, 80], [350, 120], [50, 120]], dtype=float))
    key_a = crop_cache_key(image, box)
    assert key_a == crop_cache_key(image, box)
    # 移动文字(框位移)必须换键, 否则移动场景会粘住旧识别结果。
    moved = TextBox(points=np.array([[60, 90], [360, 90], [360, 130], [60, 130]], dtype=float))
    assert crop_cache_key(image, moved) != key_a


class _FakeDet:
    """按帧号返回固定检测框的假检测引擎。"""

    def __init__(self, box: TextBox) -> None:
        self._box = box

    def detect(self, image: np.ndarray) -> list[TextBox]:
        return [self._box]

    @property
    def using_gpu(self) -> bool:
        return False


class _FakeRec:
    def __init__(self) -> None:
        self.calls = 0

    def recognize(self, image: np.ndarray, box: TextBox) -> tuple[str, float]:
        self.calls += 1
        return "テスト", 0.9

    @property
    def using_gpu(self) -> bool:
        return False


def _make_video(tmp_path: Path, *, seconds: float = 2.0) -> tuple[Path, VideoMeta]:
    """Generate a real short video containing a stable subtitle-shaped region."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (320, 180), "#606168")
    font_path = Path(__file__).resolve().parents[1] / "static/fonts/思源黑体 CN Medium.otf"
    font = ImageFont.truetype(str(font_path), 23)
    ImageDraw.Draw(image).text((160, 90), "テスト字幕", font=font, anchor="mm",
                               fill="#ffffff", stroke_width=2, stroke_fill="#111111")
    still = tmp_path / "fixture.png"
    image.save(still)
    path = tmp_path / "src.mp4"
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-loop", "1", "-framerate", "24", "-i", str(still), "-t", str(seconds),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
    ], check=True, capture_output=True)
    fps = 24.0
    duration = seconds
    return path, VideoMeta(width=320, height=180, fps=fps, duration=duration,
                           frame_count=int(duration * fps))


def test_tracked_pipeline_end_to_end(tmp_path: Path) -> None:
    """假 OCR + 真 ffmpeg 管道: 初筛采样 -> 片段逐帧擦除重绘 -> 编码产物。"""
    video_path, meta = _make_video(tmp_path)
    config = resolve_config({"scan_stride": 36, "text_score": 0.5})
    det, rec = _FakeDet(TextBox(points=np.array([[80, 70], [240, 70], [240, 110], [80, 110]], dtype=float),
                                score=0.9)), _FakeRec()
    renderer = TextRenderer(fonts_dir=_write_font(tmp_path), family="思源黑体 CN Medium")
    def checkpoint() -> None:
        pass

    pipeline = HardsubPipeline(config, det, rec, renderer, checkpoint=checkpoint)
    with FrameReader("ffmpeg", video_path, meta, checkpoint=checkpoint, sample_stride=36) as reader:
        spans = pipeline.scan_pass(reader, stride=36)
    assert spans and spans[0].contains(0)
    with FrameReader("ffmpeg", video_path, meta, checkpoint=checkpoint) as reader:
        tracks = pipeline.analyze_pass(reader, spans, on_progress=lambda _done: None)
    assert len(tracks) == 1 and tracks[0].text == "テスト"
    output = tmp_path / "out.mp4"
    stats = pipeline.stats
    with FrameReader("ffmpeg", video_path, meta, checkpoint=checkpoint) as reader, \
            FrameWriter("ffmpeg", output, meta, checkpoint=checkpoint, timing=reader) as writer:
        pipeline.render_pass(reader, writer, tracks, {tracks[0].translation_key: "测试"},
                             shorten=lambda _track, _text: "", on_progress=lambda _done: None)
    assert output.exists() and output.stat().st_size > 0
    assert stats.text_frames > 0 and stats.recognized >= 1
    # 产物帧数守恒(本机无 ffprobe, 用真 ffmpeg 解码数帧验证)。
    with FrameReader("ffmpeg", output, meta, checkpoint=checkpoint) as reader:
        output_frames = sum(1 for _frame in reader.frames())
    assert output_frames == meta.frame_count


# -------------------------------------------------------------------- service


class _FakeConfiguration:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def private_payload(self) -> dict[str, Any]:
        return self._payload


class _FakePlaybackSources:
    def __init__(self, video_path: Path, duration: float = 24.0) -> None:
        self._video_path = video_path
        self._duration = duration

    def video_payload(self, bangumi_id: int, episode: float, file_index: int, episode_kind: str = "tv") -> dict[str, Any]:
        return {
            "file": {"path": str(self._video_path), "name": self._video_path.name, "index": 0},
            "item": {"title": "测试番剧"},
            "episode": episode,
        }

    def ensure_media_file_path(self, target: Path) -> Path:
        return target


class _FakeResearch:
    def __init__(self, model: Any) -> None:
        self._model = model

    @property
    def model(self) -> Any:
        return lambda: self._model


class _RecordingGuard:
    """probe 命令回罐头 JSON(本机无 ffprobe); 其余命令真跑并记录调用。"""

    def __init__(self, meta: VideoMeta | None = None) -> None:
        self.commands: list[list[str]] = []
        self._meta = meta

    def run_probe(self, command: list[str], path: Any, timeout: float | None = None):
        self.commands.append(list(command))
        if self._meta is not None and command[0] == "ffprobe":
            payload = json.dumps({
                "streams": [{"width": self._meta.width, "height": self._meta.height,
                             "avg_frame_rate": f"{round(self._meta.fps * 1001)}/1001"}],
                "format": {"duration": str(self._meta.duration)},
            }).encode()
            return subprocess.CompletedProcess(command, 0, payload, b"")
        return subprocess.run(command, capture_output=True, timeout=timeout or 600, check=True)


class _FakeModel:
    available = True

    def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
        user = messages[-1]["content"]
        if "整集" in messages[0]["content"] or "术语" in user:
            return {"names": [], "terms": [], "style": ""}
        lines = json.loads(user)["lines"]
        return {"lines": [{"id": row["id"], "zh": f"译{row['text']}"} for row in lines]}


def _make_hardsub_service(tmp_path: Path, video_path: Path, *, aisubs_extra: dict[str, Any] | None = None,
                          hardsub_extra: dict[str, Any] | None = None,
                          engine_factory: Any = None):
    from ab_monitor.jobs import BackgroundJobService
    from ab_monitor.jobs.store import SqliteJobStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs_service = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))

    class _Runtime:
        pass

    runtime = _Runtime()
    settings_payload: dict[str, Any] = {"aisubs": {"enabled": False}, "hardsub": {"enabled": True}}
    if hardsub_extra:
        settings_payload["hardsub"].update(hardsub_extra)
    runtime.configuration = _FakeConfiguration(settings_payload)
    runtime.playback_sources = _FakePlaybackSources(video_path)
    runtime.research = _FakeResearch(_FakeModel())
    runtime.web_auth = None
    runtime.jobs = jobs_service.capabilities()
    guard = _RecordingGuard()
    service = HardsubService(
        runtime,
        ffmpeg_path=lambda: "ffmpeg",
        ffprobe_path=lambda: "ffprobe",
        artifacts_dir=lambda: tmp_path / "transcode-cache",
        model_dir=lambda: tmp_path / "hardsub-models",
        fonts_dir=lambda: Path(__file__).resolve().parents[1] / "static/fonts",
        sleep=lambda _s: None,
        engine_factory=engine_factory or (lambda config, mode, model_dir: _FakeDet(
            TextBox(points=np.array([[80, 70], [240, 70], [240, 110], [80, 110]], dtype=float),
                    score=0.9)) if mode == "det" else _FakeRec()),
    )
    return service, jobs_service, guard


def test_hardsub_submit_requires_enabled_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.jobs.contracts import JobActor

    video_path, _meta = _make_video(tmp_path)
    service, _jobs, _guard = _make_hardsub_service(tmp_path, video_path, hardsub_extra={"enabled": False})
    actor = JobActor(user_id="u1", display_name="用户")
    with pytest.raises(SubmissionRejected) as excinfo:
        service.submit_payload(actor, {"bangumi_id": 7, "episode": 1, "file": 0})
    assert excinfo.value.code == "not_configured"
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", _RecordingGuard())


def test_hardsub_submit_and_e2e_pipeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.jobs.contracts import JobActor

    video_path, meta = _make_video(tmp_path, seconds=2.0)
    service, jobs_service, guard = _make_hardsub_service(tmp_path, video_path)
    guard._meta = meta
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    actor = JobActor(user_id="u1", display_name="用户")
    result = service.submit_payload(actor, {"bangumi_id": 7, "episode": 1, "file": 0})
    assert result["created"] is True
    job_id = result["job"]["id"]
    service.run_job(job_id)
    job = jobs_service.get(job_id)
    assert job is not None and job["status"] == "succeeded", job.get("error")
    stages = {stage["key"]: stage["status"] for stage in job["hardsub"]["stages"]}
    assert stages["scan"] == "success" and stages["merge"] == "success" and stages["save"] == "success"
    # 设计变更 (2026-11-21): 不再产出第二个视频文件, 画面译文统合进外挂字幕。
    expected_video = video_path.parent / output_name(video_path.name)
    assert not expected_video.exists()
    external_ass = video_path.parent / external_ass_name(video_path.name)
    assert external_ass.exists() and external_ass.stat().st_size > 0
    ass_text = external_ass.read_text(encoding="utf-8")
    assert "aniplayer-hardsub" in ass_text and "HSBox" in ass_text and "Dialogue:" in ass_text
    # 重复提交被拒(外挂中已有同源硬翻块)。
    with pytest.raises(SubmissionRejected) as excinfo:
        service.submit_payload(actor, {"bangumi_id": 7, "episode": 1, "file": 0})
    assert excinfo.value.code == "output_exists"


@pytest.mark.parametrize("recognition", [None, ("禁止", 0.48), ("□□□□", 0.96)])
def test_hardsub_no_text_completes_without_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recognition: tuple[str, float] | None,
) -> None:
    from ab_monitor.jobs.contracts import JobActor

    video_path, meta = _make_video(tmp_path)
    service, jobs_service, guard = _make_hardsub_service(tmp_path, video_path)
    guard._meta = meta

    class _NoTextDet(_FakeDet):
        def detect(self, image: np.ndarray) -> list[TextBox]:
            return []

    if recognition is None:
        service._engine_factory = lambda config, mode, model_dir: (
            _NoTextDet(TextBox(points=np.zeros((4, 2)), score=0.0)) if mode == "det" else _FakeRec())
    else:
        monkeypatch.setattr(_FakeRec, "recognize", lambda self, image, box: recognition)
    monkeypatch.setattr(service, "_translation_model", lambda: pytest.fail("No readable text to translate"))
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    actor = JobActor(user_id="u1", display_name="用户")
    result = service.submit_payload(actor, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    assert not (video_path.parent / output_name(video_path.name)).exists()
    stages = {stage["key"]: stage["status"] for stage in job["hardsub"]["stages"]}
    assert stages["save"] == "success"


# ------------------------------------------------------------------- settings


def test_ai_subtitle_completion_chains_hardsub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AI 字幕成功完成后, hardsub 设置开启即自动派生画面翻译任务(用户指定流程)。"""
    from ab_monitor.jobs.contracts import JobActor

    # 复用 aisubs e2e harness(假 ASR/假小寻/假 ffprobe)。
    from tests.test_ai_subtitle_domain import _make_pipeline

    video_path, _meta = _make_video(tmp_path, seconds=2.0)
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=60.0)
    # 给 runtime 挂 hardsub 服务(共享同一 jobs/jobs store)。
    from ab_monitor.jobs.contracts import JobActor as _Actor  # noqa: F401

    hardsub_service, _hard_jobs, _hard_guard = _make_hardsub_service(tmp_path, video_path)
    hardsub_service._runtime = service._runtime  # 与 aisubs 同一 runtime/jobs 端口
    service._runtime.hardsub = hardsub_service
    from types import SimpleNamespace
    service._runtime.web_auth = SimpleNamespace(
        user_by_id=lambda user_id: {"id": user_id, "username": "用户"},
        has_permission=lambda _user, permission: permission == "subtitle.hardsub_generate",
        is_admin=lambda _user: False,
    )
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", _RecordingGuard())
    monkeypatch.setattr("tests.test_ai_subtitle_domain.service_module.MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(JobActor(user_id="u1", display_name="用户"),
                                    {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    subtitle_job = jobs_service.get(result["job"]["id"])
    assert subtitle_job is not None and subtitle_job["status"] == "succeeded", subtitle_job.get("error")
    assert subtitle_job["result"]["steps"][-1]["detail"] == "画面文字翻译已提交"
    # 链式派生: hardsub 任务已创建并归属同一用户。
    hardsub_jobs = jobs_service.find(lambda _job: True, statuses=None)
    hardsub_jobs = [job for job in hardsub_jobs if str(job.get("type") or "") == "hardsub"]
    assert len(hardsub_jobs) == 1, f"expected chained hardsub job, got {len(hardsub_jobs)}"
    assert str(hardsub_jobs[0].get("owner_id") or "") == "u1"
    assert hardsub_jobs[0].get("payload", {}).get("chained") is True
    # 链式提交的标题必须来自真实目录载荷, 不得回落「未知番剧」(生产 ep8/ep9 实证)。
    assert hardsub_jobs[0].get("title") == "画面文字翻译 · 测试番剧 第 1 集"


def test_hardsub_settings_roundtrip_and_validation(tmp_path: Path) -> None:
    store = AppSettingsStore(tmp_path / "settings.json")
    payload = store.update_from_payload({
        "hardsub": {"enabled": False, "scan_stride": 48, "use_gpu": "off", "text_score": 0.7},
    })
    assert payload["hardsub"]["enabled"] is False
    assert payload["hardsub"]["scan_stride"] == 48
    assert payload["hardsub"]["use_gpu"] == "off"
    assert payload["hardsub"]["text_score"] == 0.7
    with pytest.raises(ValueError):
        store.update_from_payload({"hardsub": {"use_gpu": "maybe"}})
    with pytest.raises(ValueError):
        store.update_from_payload({"hardsub": {"scan_stride": 3}})


def test_hardsub_settings_merge_drops_unknown_keys(tmp_path: Path) -> None:
    store = AppSettingsStore(tmp_path / "settings.json")
    payload = store.update_from_payload({"hardsub": {"enabled": False, "bogus_key": 1}})
    assert "bogus_key" not in payload["hardsub"]
