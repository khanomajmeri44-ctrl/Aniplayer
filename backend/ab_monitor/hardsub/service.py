"""Prepare, run and publish OCR-based video translations.

The result is merged into the generated ASS sidecar. Existing translated
videos remain readable but are never replaced by an overlay job.
The optional OCR engine and the existing translation client remain separate.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import math
import os
import re
import stat
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ..aisubs.artifacts import ArtifactStore
from ..aisubs.service import SubmissionRejected
from ..aisubs.translation import ModelClient, TranslationUnavailable
from ..capabilities.external import external_execution
from ..jobs.contracts import ACTIVE_STATUSES, TERMINAL_STATUSES, DedupePolicy, JobActor, JobSubmission
from ..jobs.execution import ExecutionCanceled, ExecutionLost, JobExecutionContext
from ..jobs.ports import DomainJobCapabilities
from ..jobs.presentation import public_text
from ..media_storage import MEDIA_STORAGE_GUARD
from ..playback.files import GuardedMediaFiles
from ..playback.rules import media_cache_key
from ..playback.subtitle_mutations import SubtitleWrites
from ..playback.subtitle_source import SubtitleVideoBinding
from ..rules.folder_identity import HARDSUB_VIDEO_MARKER, is_hardsub_video
from .ass_merge import OverlayEvent, has_overlay, merged_ass_text, overlay_events
from .config import HardsubConfig, engine_available, resolve_config
from .errors import HardsubError
from .sidecar import overlay_path, read_sidecar

if TYPE_CHECKING:
    from .frames import VideoMeta
    from .ocr import OcrEngine

LOG = logging.getLogger("uvicorn.error.hardsub.service")

JOB_TYPE = "hardsub"
PERMISSION_KEY = "subtitle.hardsub_generate"
SOURCE_TAG = "hardsub"

STAGES: tuple[tuple[str, str, int, int], ...] = (
    ("probe", "读取视频信息", 2, 6),
    ("scan", "画面文字初筛", 6, 26),
    ("translate", "翻译画面文本", 26, 34),
    ("merge", "统合进外挂字幕", 34, 96),
    ("save", "安全落盘", 96, 100),
)

_TERMINAL_STAGE_STATUS = ("success", "failed", "skipped", "canceled")


def _now_iso() -> str:
    import datetime as dt

    return dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")


def _minutes(seconds: float) -> str:
    total = max(0, round(float(seconds)))
    return f"{total // 60}分{total % 60:02d}秒"


def _stage_percent(key: str) -> tuple[int, int]:
    for name, _label, start, end in STAGES:
        if name == key:
            return start, end
    return 0, 100


def output_name(original_filename: str) -> str:
    """翻译版视频文件名: 带 [aniplayer硬翻] 标记前缀, 容器统一 mkv(重编码 h264)。"""
    return f"{HARDSUB_VIDEO_MARKER}{Path(original_filename).stem}.mkv"


class HardsubService:
    def __init__(self, runtime: Any, *, ffmpeg_path: Callable[[], str],
                 ffprobe_path: Callable[[], str], artifacts_dir: Callable[[], Path],
                 model_dir: Callable[[], Path], fonts_dir: Callable[[], Path],
                 sleep: Callable[[float], None] = time.sleep,
                 subtitle_writes: SubtitleWrites | None = None,
                 require_stable_source: Callable[[Path, Path], None] | None = None,
                 engine_factory: Callable[[HardsubConfig, str, Path], OcrEngine] | None = None) -> None:
        self._runtime = runtime
        self._subtitle_writes = subtitle_writes
        self._require_stable_source = require_stable_source
        self._ffmpeg_path = ffmpeg_path
        self._ffprobe_path = ffprobe_path
        self._artifacts = ArtifactStore(artifacts_dir, namespace="ai-subs-hardsub")
        self._model_dir = model_dir
        self._fonts_dir = fonts_dir
        self._sleep = sleep
        self._engine_factory = engine_factory or self._default_engine_factory
        import threading

        self._active_lock = threading.Lock()
        self._active_count = 0

    # ------------------------------------------------------------------ ports

    def _config(self) -> HardsubConfig:
        payload = self._runtime.configuration.private_payload()
        raw = payload.get("hardsub") if isinstance(payload, Mapping) else None
        return resolve_config(raw if isinstance(raw, Mapping) else None)

    def _jobs(self) -> DomainJobCapabilities:
        jobs = self._runtime.jobs.hardsub
        assert isinstance(jobs, DomainJobCapabilities)
        return jobs

    # --------------------------------------------------------------- video info

    def _video(self, bangumi_id: int, episode: float, file_index: int, episode_kind: str = "tv") -> dict[str, Any]:
        payload = self._runtime.playback_sources.video_payload(int(bangumi_id), float(episode), int(file_index), episode_kind)
        if not isinstance(payload, dict) or not isinstance(payload.get("file"), dict):
            raise ValueError("找不到对应的视频文件，请刷新后重试")
        return payload

    def _video_path(self, payload: Mapping[str, Any]) -> Path:
        selected = payload["file"]
        path = self._safe_path(Path(selected["path"]))
        if self._require_stable_source is not None:
            self._require_stable_source(Path(selected.get("_catalog_path") or selected["path"]), path)
        return path

    def _safe_path(self, target: Path) -> Path:
        return cast(Path, self._runtime.playback_sources.ensure_media_file_path(target))

    def _original_path(self, payload: Mapping[str, Any], episode_kind: str) -> Path:
        selected = self._video_path(payload)
        if not is_hardsub_video(selected.name):
            return selected
        sources = self._runtime.playback_sources
        candidates = sources.video_candidates_for_item(payload["item"], payload["episode"], episode_kind)
        originals = {Path(row["path"]): row for row in candidates
                     if not is_hardsub_video(Path(row["path"]).name)
                     and Path(row["path"]).with_name(output_name(Path(row["path"]).name)) == selected}
        if len(originals) != 1:
            raise SubmissionRejected("无法唯一确认翻译版的原片，请在播放器中选择原片后再试",
                                     code="source_ambiguous")
        return self._video_path({"file": next(iter(originals.values()))})

    def _fingerprint(self, path: Path) -> dict[str, Any]:
        stat = GuardedMediaFiles().stat(path)
        return {"path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                "version": media_cache_key(path, stat)}

    @staticmethod
    def _has_overlay(path: Path, fingerprint: Mapping[str, Any]) -> bool:
        # Existing v1 files were marked with the earlier path/size/mtime key.
        old = f"{path}\0{fingerprint['size']}\0{fingerprint['mtime_ns']}"
        legacy = hashlib.sha256(old.encode("utf-8", "surrogateescape")).hexdigest()
        return has_overlay(read_sidecar(overlay_path(path)).text, fingerprint["version"], legacy)

    def _bound_source(self, payload: Mapping[str, Any]) -> Path:
        stored = payload.get("video")
        if not isinstance(stored, Mapping) or not stored.get("path"):
            raise HardsubError("任务缺少原片信息，请重新提交", kind="source")
        try:
            path = self._safe_path(Path(stored["path"]))
            current = self._fingerprint(path)
        except (ValueError, OSError) as error:
            raise HardsubError("提交时的原片已不可用，请重新选择", kind="source") from error
        if is_hardsub_video(path.name) or not self._same_source(stored, current):
            raise HardsubError("原片已变化，请重新选择后提交", kind="source")
        return path

    @staticmethod
    def _same_source(stored: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
        # Older queued jobs predate file generation IDs.
        if "version" not in stored:
            current = {key: value for key, value in current.items() if key != "version"}
        return stored == current

    @staticmethod
    def _job_output(job: Mapping[str, Any]) -> str:
        payload = job.get("payload")
        if not isinstance(payload, Mapping):
            return ""
        stored = payload.get("video")
        if not isinstance(stored, Mapping) or not stored.get("path"):
            return ""
        return str(stored["path"])

    def _media_labels(self, payload: Mapping[str, Any]) -> tuple[str, str]:
        raw_item = payload.get("item")
        item = raw_item if isinstance(raw_item, dict) else {}
        file_info = payload.get("file")
        file_name = file_info.get("name") if isinstance(file_info, Mapping) else ""
        title = str(item.get("title") or payload.get("item_title") or file_name or "未知番剧")
        # 文件名回落时剥掉发布组外壳, 至少给出可读的作品名而非「未知番剧」。
        if title == file_name and title:
            cleaned = re.sub(r"^\[[^\]]*\]\s*", "", title)
            cleaned = re.sub(r"(?:\s*\[[^\]]*\])+\s*(?:\.[a-zA-Z0-9]{2,4})?\s*$", "", cleaned)
            # 全括号文件名(作品名也在括号里)剥完为空, 保留原名总好过空白。
            if cleaned.strip():
                title = cleaned.strip()
        try:
            episode_number = float(payload.get("episode") or 0)
        except (TypeError, ValueError):
            episode_number = 0.0
        episode_text = str(int(episode_number)) if episode_number == int(episode_number) else str(episode_number)
        episode_label = f"第 {episode_text} 集" if episode_number > 0 else ""
        return title, episode_label

    def _video_meta(self, path: Path) -> VideoMeta:
        from .frames import build_probe_command, parse_probe_output

        result = MEDIA_STORAGE_GUARD.run_probe(
            build_probe_command(self._ffprobe_path(), path), path, timeout=60.0)
        if result.returncode:
            raise HardsubError("FFprobe 无法读取视频信息", kind="probe")
        return parse_probe_output(result.stdout, filename=path.name)

    @staticmethod
    def _output_fingerprint(observe: Callable[[], os.stat_result]) -> list[int] | None:
        try:
            value = observe()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(value.st_mode):
            raise HardsubError("翻译文件目标不是普通文件", kind="source")
        return [value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns]

    # ----------------------------------------------------------------- submit

    def submit_payload(self, actor: JobActor, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._submit(actor, body, chained=False)

    def _submit(self, actor: JobActor, body: Mapping[str, Any], *, chained: bool,
                expected_source: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if not self._config().enabled:
            raise SubmissionRejected("画面文字翻译功能未启用", code="not_configured")
        if not engine_available():
            raise SubmissionRejected("OCR 推理栈不可用，请联系管理员", code="engine_missing")

        bangumi_id = int(body.get("bangumi_id") or 0)
        episode = float(body.get("episode") or 0)
        file_index = int(body.get("file") or 0)
        if bangumi_id <= 0 or not math.isfinite(episode) or episode <= 0 or file_index < 0:
            raise SubmissionRejected("番剧、集数或片源参数无效", code="invalid")
        mode = str(body.get("mode") or "generate")
        if mode not in {"generate", "regenerate"}:
            raise SubmissionRejected("不支持的画面翻译模式", code="invalid")
        # SP 特典与正片共用集号(sync85 kind 穿透): kind 决定候选文件组, 缺省 tv。
        episode_kind = str(body.get("episode_kind") or "tv")
        if episode_kind not in {"tv", "sp"}:
            raise SubmissionRejected("episode_kind 只支持 tv 或 sp", code="invalid")
        media: Mapping[str, Any]
        if expected_source is None:
            media = self._video(bangumi_id, episode, file_index, episode_kind)
            path = self._original_path(media, episode_kind)
        else:
            try:
                path = self._bound_source({"video": expected_source})
            except HardsubError as error:
                raise SubmissionRejected(str(error), code="source_changed") from None
            media = body
            # 链式提交的 body 只有番剧/集数/文件号, 直接 _media_labels 会回落
            # 「未知番剧」(生产 ep8/ep9 实证)。取真实目录载荷补标题。
            with contextlib.suppress(ValueError, FileNotFoundError):
                media = self._video(bangumi_id, episode, file_index, episode_kind)
        title, episode_label = self._media_labels(media)
        try:
            fingerprint = self._fingerprint(path)
        except (OSError, ValueError) as error:
            raise SubmissionRejected("原片不可用，请重新选择后提交", code="source_changed") from error
        # A catalog lookup may race an upload. Never persist a newly observed
        # version under a submission that was authorized for a different one.
        if expected_source is not None and not self._same_source(expected_source, fingerprint):
            raise SubmissionRejected("原片已变化，请重新选择后提交", code="source_changed")
        output = path.with_name(output_name(path.name))
        try:
            previous_output = self._output_fingerprint(
                lambda: GuardedMediaFiles().guard.stat_path(output, follow_symlinks=False))
        except HardsubError as error:
            raise SubmissionRejected(str(error), code="output_invalid") from None


        cache_key = fingerprint["version"]
        output_key = hashlib.sha256(os.fsencode(path)).hexdigest()
        try:
            has_ass_block = self._has_overlay(path, fingerprint)
        except (OSError, ValueError) as exc:
            raise SubmissionRejected("无法安全读取当前外挂字幕", code="output_invalid") from exc
        if (previous_output is not None or has_ass_block) and mode != "regenerate":
            raise SubmissionRejected("该视频已有画面翻译版本", code="output_exists")

        submission = JobSubmission(
            job_type=JOB_TYPE,
            title=f"画面文字翻译 · {title} {episode_label}".strip(),
            actor=actor,
            message="已提交，等待后台处理…",
            payload={
                "bangumi_id": bangumi_id, "episode": episode, "file": file_index,
                "episode_kind": episode_kind,
                "cache_key": cache_key, "chained": chained, "mode": mode,
                "previous_output": previous_output, "video": fingerprint, "item_title": title, "episode_label": episode_label,
            },
            idempotency_key=f"hardsub:{output_key}",
            percent=2,
            extra={"queued_at": _now_iso(), "hardsub": self._initial_state(title, episode_label)},
        )
        result = self._jobs().submission.submit(submission, dedupe=DedupePolicy(
            match=lambda job: self._job_output(job) == str(path),
            active_statuses=ACTIVE_STATUSES, persist_on_existing=False))
        if not result.created:
            owner = str(result.job.get("owner_id") or "")
            existing = self._project(result.job, actor) if owner == actor.user_id else None
            raise SubmissionRejected("该片源的画面翻译任务正在进行中", code="active_exists", job=existing)
        projected = self._jobs().queries.public_projection(result.job, actor=actor)
        return {"ok": True, "created": True, "reused": False, "job": projected,
                "estimate": self._submit_estimate()}

    def chain_after_subtitle(self, actor: JobActor, bangumi_id: int, episode: float,
                             file_index: int, *, video: Mapping[str, Any], episode_kind: str = "tv") -> str:
        """Submit for the current owner permission and return a safe status for the parent task."""
        if not self._config().enabled:
            return "画面文字翻译已关闭，已跳过"
        auth = self._runtime.web_auth
        user = auth.user_by_id(actor.user_id) if auth is not None else None
        if user is None or not auth.has_permission(user, PERMISSION_KEY):
            return "当前账号无画面翻译权限，已跳过"
        if is_hardsub_video(str(video.get("path") or "")):
            return "当前片源为翻译版，已跳过"
        try:
            self._submit(JobActor.from_user(user, auth=auth),
                         {"bangumi_id": bangumi_id, "episode": episode, "file": file_index, "episode_kind": episode_kind},
                         chained=True, expected_source=video)
        except SubmissionRejected as error:
            reasons = {
                "active_exists": "该原片已有画面翻译任务，已跳过",
                "output_exists": "该原片已有画面翻译版本，已跳过",
                "engine_missing": "OCR 推理不可用，已跳过",
                "source_changed": "原片已变化，已跳过",
                "not_configured": "画面文字翻译已关闭，已跳过",
            }
            return reasons.get(error.code, "画面文字翻译未能入队")
        return "画面文字翻译已提交"

    def retry_payload(self, actor: JobActor, job_id: str) -> dict[str, Any]:
        job = self._jobs().queries.get(str(job_id or ""))
        if not isinstance(job, dict):
            raise SubmissionRejected("任务不存在", code="missing")
        if str(job.get("owner_id") or "") != actor.user_id and not actor.is_admin:
            raise SubmissionRejected("只能重试自己的任务", code="forbidden")
        if str(job.get("status") or "") not in {"failed", "canceled"}:
            raise SubmissionRejected("仅可重试失败或取消的任务", code="invalid")
        payload = job.get("payload") or {}
        video = payload.get("video") if isinstance(payload, Mapping) else None
        if str(job.get("type") or "") != JOB_TYPE or not isinstance(video, Mapping):
            raise SubmissionRejected("任务缺少原片信息，请重新选择后提交", code="invalid")
        try:
            return self._submit(actor, payload, chained=False, expected_source=video)
        except SubmissionRejected as exc:
            if exc.code == "active_exists" and exc.job is not None:
                return {"ok": True, "created": False, "reused": True, "job": exc.job}
            raise

    def status_payload(self, actor: JobActor, bangumi_id: int, episode: float, file_index: int,
                       episode_kind: str = "tv") -> dict[str, Any]:
        existing = False
        path: Path | None = None
        try:
            path = self._original_path(self._video(bangumi_id, episode, file_index, episode_kind), episode_kind)
            existing = (GuardedMediaFiles().exists(path.with_name(output_name(path.name)))
                        or self._has_overlay(path, self._fingerprint(path)))
        except (SubmissionRejected, ValueError, OSError):
            pass
        jobs = self._find_jobs(actor, bangumi_id, episode, file_index, source=path,
                               statuses=ACTIVE_STATUSES | TERMINAL_STATUSES, episode_kind=episode_kind)
        active = next((job for job in jobs if job.get("status") in ACTIVE_STATUSES), None)
        return {
            "ok": True,
            "enabled": self._config().enabled,
            "engine_available": engine_available(),
            "active_job": self._project(active, actor),
            "last_job": self._project(jobs[0] if jobs else None, actor),
            "existing_output": existing,
        }

    # ----------------------------------------------------------------- helpers

    def _find_jobs(self, actor: JobActor, bangumi_id: int, episode: float, file_index: int,
                   *, source: Path | None, statuses: frozenset[str],
                   episode_kind: str = "tv") -> list[dict[str, Any]]:
        def match(job: Mapping[str, Any]) -> bool:
            raw_payload = job.get("payload")
            payload = raw_payload if isinstance(raw_payload, dict) else {}
            owner_ok = str(job.get("owner_id") or "") == actor.user_id
            if source is not None:
                stored = payload.get("video")
                return owner_ok and isinstance(stored, Mapping) and stored.get("path") == str(source)
            # SP 与正片共用集号: 任务身份必须含 episode_kind(sync85 kind 穿透)。
            kind_ok = str(payload.get("episode_kind") or "tv") == episode_kind
            return owner_ok and kind_ok and (
                int(payload.get("bangumi_id") or 0) == bangumi_id
                and float(payload.get("episode") or 0) == episode
                and int(payload.get("file") or 0) == file_index
            )

        return self._jobs().queries.find(match, statuses=statuses)

    def _project(self, job: Mapping[str, Any] | None, actor: JobActor) -> dict[str, Any] | None:
        if not isinstance(job, Mapping):
            return None
        return self._jobs().queries.public_projection(job, actor=actor)

    def _initial_state(self, title: str, episode_label: str) -> dict[str, Any]:
        stages = [{"key": "queue", "label": "等待处理", "status": "running", "detail": ""}]
        stages.extend({"key": key, "label": label, "status": "pending", "detail": ""}
                      for key, label, _from, _to in STAGES)
        return {
            "media": {"title": title, "episode_label": episode_label},
            "stage": {"key": "queue", "label": "等待处理"},
            "stages": stages,
            "eta": "耗时取决于片源、文字密度和硬件",
        }

    def _submit_estimate(self) -> str:
        return "耗时取决于片源、文字密度和硬件"

    # --------------------------------------------------------------- execution

    def run_job(self, job_id: str) -> None:
        execution = self._jobs().execution
        claim = execution.claim(job_id, JOB_TYPE)
        if not claim.ok:
            LOG.info("hardsub job claim skipped id=%s reason=%s", job_id, claim.reason)
            return
        assert claim.job is not None and claim.token
        job = claim.job
        context = execution.execution_context(job_id, claim.token)
        state = dict(job.get("hardsub") or {})
        acquired = False
        try:
            self._await_slot(context)
            acquired = True
            self._execute(job_id, claim.token, job, state, context)
        except ExecutionCanceled:
            self._finish_stage(state, "canceled")
            execution.progress(job_id, token=claim.token, extra={"hardsub": state})
            execution.finish_canceled(job_id, "画面翻译已取消。", token=claim.token)
        except ExecutionLost:
            return
        except HardsubError as error:
            self._fail(execution, job_id, claim.token, state, error, error.kind)
        except TranslationUnavailable as error:
            self._fail(execution, job_id, claim.token, state, error, "translate_unavailable")
        except Exception as error:
            LOG.exception("hardsub job crashed id=%s", job_id)
            self._fail(execution, job_id, claim.token, state, error, "internal")
        finally:
            if acquired:
                with self._active_lock:
                    self._active_count = max(0, self._active_count - 1)

    def _fail(self, execution: Any, job_id: str, token: str, state: dict[str, Any],
              error: BaseException, kind: str) -> None:
        message = _friendly_error(error, kind)
        self._finish_stage(state, "failed", detail=message)
        execution.fail(job_id, token=token, error=message, message=message, extra={"hardsub": state})

    def _await_slot(self, context: JobExecutionContext) -> None:
        # OCR+逐帧处理内存/CPU 占用大, 进程内同时只跑一个(跨进程单例由
        # worker 的 hardsub 自线程槽与批次调度保证)。
        while True:
            context.checkpoint()
            with self._active_lock:
                if self._active_count < 1:
                    self._active_count += 1
                    return
            self._sleep(2.0)

    # ----------------------------------------------------------------- stages

    def _advance(self, job_id: str, token: str, state: dict[str, Any], key: str, *,
                 status: str = "running", detail: str = "", percent: int | None = None) -> None:
        stages = state.setdefault("stages", [])
        label = key
        if key != "queue":
            for stage in stages:
                if stage.get("key") == "queue" and stage.get("status") == "running":
                    stage["status"] = "success"
                    stage["finished_at"] = _now_iso()
        for stage in stages:
            if stage.get("key") == key:
                stage["status"] = status
                if detail:
                    stage["detail"] = str(detail)[:300]
                if status == "running" and not stage.get("started_at"):
                    stage["started_at"] = _now_iso()
                if status in _TERMINAL_STAGE_STATUS:
                    stage["finished_at"] = _now_iso()
                label = str(stage.get("label") or key)
                break
        else:
            stages.append({"key": key, "label": key, "status": status, "detail": str(detail)[:300],
                           "started_at": _now_iso()})
        state["stage"] = {"key": key, "label": label, "status": status}
        if percent is None:
            start, _end = _stage_percent(key)
            percent = start
        message: str | None = None
        if detail and status == "running":
            message = f"{label}：{detail}"[:200]
        elif status == "running":
            message = f"正在{label}…"
        self._jobs().execution.progress(job_id, token=token, percent=int(percent),
                                        message=message, extra={"hardsub": state})

    def _finish_stage(self, state: dict[str, Any], status: str, *, detail: str = "") -> None:
        for stage in state.get("stages") or []:
            if stage.get("status") == "running":
                stage["status"] = status
                if detail:
                    stage["detail"] = str(detail)[:300]
                stage["finished_at"] = _now_iso()
        current = state.get("stage")
        if isinstance(current, Mapping) and current.get("status") == "running":
            state["stage"]["status"] = status

    def _skip_remaining(self, state: dict[str, Any], *, before: str) -> None:
        reached = False
        for stage in state.get("stages") or []:
            if stage.get("key") == before:
                reached = True
                continue
            if reached and stage.get("status") == "pending":
                stage["status"] = "skipped"

    # ------------------------------------------------------------------ pipeline

    def _execute(self, job_id: str, token: str, job: Mapping[str, Any], state: dict[str, Any],
                 context: JobExecutionContext) -> None:
        from .frames import FrameReader
        from .pipeline import HardsubPipeline
        from .render import TextRenderer
        from .translation import translate_tracks

        payload = job.get("payload") or {}
        config = self._config()
        cache_key = str(payload.get("cache_key") or "")
        if not config.enabled:
            raise HardsubError("画面文字翻译功能已停用", kind="configuration")
        video_path = self._bound_source(payload)

        self._advance(job_id, token, state, "probe")
        meta = self._video_meta(video_path)
        state["video_seconds"] = round(meta.duration, 1) if meta.duration else None
        self._advance(job_id, token, state, "probe", status="success",
                      detail=f"{meta.width}x{meta.height} · {_minutes(meta.duration)}", percent=6)
        if meta.frame_count <= 0:
            raise HardsubError("无法确定视频帧数", kind="probe")

        # 引擎只建一次(模型加载/显存初始化是重开销); GPU 探测失败已在其内部回退。
        det_engine = self._engine_factory(config, "det", self._model_dir())
        rec_engine = self._engine_factory(config, "rec", self._model_dir())
        renderer = TextRenderer(fonts_dir=self._fonts_dir(),
                                family=config.font_for_translation)
        state["ocr_gpu"] = bool(det_engine.using_gpu and rec_engine.using_gpu)
        LOG.info("hardsub OCR ready job=%s det_gpu=%s rec_gpu=%s", job_id[:12],
                 det_engine.using_gpu, rec_engine.using_gpu)

        next_frame_check = 0.0

        def frame_checkpoint() -> None:
            nonlocal next_frame_check
            now = time.monotonic()
            if now >= next_frame_check:
                context.checkpoint()
                next_frame_check = now + 0.2

        self._advance(job_id, token, state, "scan")
        pipeline = HardsubPipeline(config, det_engine, rec_engine, renderer,
                                   checkpoint=frame_checkpoint)
        stride = config.scan_stride
        with FrameReader(self._ffmpeg_path(), video_path, meta, checkpoint=frame_checkpoint,
                         sample_stride=stride) as reader:
            spans = pipeline.scan_pass(reader, stride=stride)
        stats = pipeline.stats
        report_every = max(1, meta.frame_count // 32)
        last_update = time.monotonic()

        def progress(stage: str, start: int, width: int, frame: int) -> None:
            nonlocal last_update
            now = time.monotonic()
            if frame % report_every == 0 or now - last_update >= 15:
                self._advance(job_id, token, state, stage,
                              detail=f"已处理 {frame}/{meta.frame_count} 帧",
                              percent=start + int(width * min(1, frame / meta.frame_count)))
                last_update = now

        with FrameReader(self._ffmpeg_path(), video_path, meta, checkpoint=frame_checkpoint) as reader:
            tracks = pipeline.analyze_pass(reader, spans, on_progress=lambda frame: progress("scan", 11, 15, frame))
        self._advance(job_id, token, state, "scan", status="success",
                      detail=f"{len(tracks)} 段连续文字 · {stats.scanned_frames + stats.detection_frames} 帧 OCR 检测",
                      percent=26)
        state["coverage"] = {"observed": len(tracks), "translated": 0, "replaced": 0, "frames": 0}
        if not tracks:
            self._complete_without_output(job_id, token, state, context, "未识别到可替换的画面文字")
            return

        self._advance(job_id, token, state, "translate")
        model = self._translation_model()
        title = str(payload.get("item_title") or "")
        signature = f"{config.detect_language}:{getattr(model, 'model', '')}:{title}"
        translation_stage = "translation.json"
        stored = self._artifacts.read_stage(cache_key, translation_stage)

        def persist(value: dict[str, Any]) -> None:
            context.checkpoint()
            self._artifacts.write_stage(cache_key, translation_stage, value)

        def cancellable_sleep(seconds: float) -> None:
            context.checkpoint()
            self._sleep(seconds)

        translations = translate_tracks(
            model, tracks, stored, title=title, signature=signature, sleep=cancellable_sleep,
            checkpoint=context.checkpoint, persist=persist)
        state["coverage"]["translated"] = sum(bool(translations.get(track.translation_key)) for track in tracks)
        self._advance(job_id, token, state, "translate", status="success",
                      detail=f"{state['coverage']['translated']}/{len(tracks)} 段有译文", percent=34)
        if not translations or not state["coverage"]["translated"]:
            self._complete_without_output(job_id, token, state, context, "未取得有效译文")
            return

        # 设计变更 (用户指令 2026-11-21): 画面译文统合进自动翻译的外挂字幕文件,
        # 不再逐帧替换与编码产出第二个视频文件——原片永不复制, 播放时由字幕
        # 渲染器在画面上盖底块显示中文。
        self._advance(job_id, token, state, "merge")
        events = overlay_events(tracks, translations, fps=meta.fps,
                                play_width=meta.width, play_height=meta.height,
                                video_width=meta.width, video_height=meta.height)
        if not events:
            self._complete_without_output(job_id, token, state, context, "没有可显示的画面译文")
            return
        state["coverage"].update(replaced=len(events), frames=stats.text_frames)
        self._advance(job_id, token, state, "merge", status="success",
                      detail=f"已排版 {len(events)} 段画面译文 · 外挂字幕 {_minutes(meta.duration)}",
                      percent=96)
        self._save(job_id, token, state, video_path, meta, context, payload, events=events)

    def _save(self, job_id: str, token: str, state: dict[str, Any], video_path: Path,
              source_meta: VideoMeta, context: JobExecutionContext, payload: Mapping[str, Any], *,
              events: list[OverlayEvent]) -> None:
        self._advance(job_id, token, state, "save")
        execution = self._jobs().execution
        # The writer validates the captured source and destination under the
        # same per-file lock as ordinary AI subtitles. No NAS I/O under SQLite.
        with external_execution(context.checkpoint):
            binding = SubtitleVideoBinding.capture(video_path, GuardedMediaFiles())
            if self._bound_source(payload) != binding.path:
                raise HardsubError("提交时的原片已变化", kind="source")
            current = read_sidecar(overlay_path(binding.path))
            document = merged_ass_text(current.text, cache_key=binding.version, events=events,
                                       fallback_width=source_meta.width, fallback_height=source_meta.height)

            def authorize() -> None:
                context.checkpoint()
                if overlay_path(binding.path) != current.path:
                    raise HardsubError("同名片源已变化，请重新提交", kind="source")
                if not execution.enter_uncancelable_phase(
                    job_id, token=token, reason="正在安全写入画面翻译字幕",
                ).ok:
                    context.checkpoint()
                    raise ExecutionLost("画面翻译发布失去执行权")

            current.publish(document, binding=binding, writer=self._subtitle_writes, authorize=authorize)
        self._finish_stage(state, "success", detail=f"已统合 {current.path.name}")
        outcome = execution.complete(
            job_id, token=token, message=f"画面文字翻译完成：已并入外挂字幕 {current.path.name}",
            result={"message": "画面译文已并入外挂字幕", "steps": []}, extra={"hardsub": state},
        )
        if not outcome.ok:
            context.checkpoint()
            raise ExecutionLost("画面翻译发布失去执行权")

    # ------------------------------------------------------------------ pieces

    def _default_engine_factory(self, config: HardsubConfig, mode: str, model_dir: Path) -> OcrEngine:
        from .ocr import RapidOcrEngine

        return RapidOcrEngine(config, model_root_dir=model_dir, mode=mode)  # type: ignore[arg-type]

    def _translation_model(self) -> ModelClient:
        try:
            model = self._runtime.research.model()
        except Exception as error:
            raise TranslationUnavailable(f"小寻模型暂不可用：{error}") from error
        if model is None or not getattr(model, "available", True):
            raise TranslationUnavailable("小寻 AI 未配置，请管理员先在「智能追番」设置中配置模型")
        return cast(ModelClient, model)

    def _complete_without_output(self, job_id: str, token: str, state: dict[str, Any],
                                 context: JobExecutionContext, reason: str) -> None:
        context.checkpoint()
        self._skip_remaining(state, before="scan")
        self._advance(job_id, token, state, "save", status="success", detail=reason, percent=100)
        outcome = self._jobs().execution.complete(
            job_id, token=token, message=f"{reason}，未写入画面译文。",
            result={"message": reason, "steps": []}, extra={"hardsub": state})
        if not outcome.ok:
            context.checkpoint()
            raise ExecutionLost("画面文字翻译任务的执行权已失效")


def _friendly_error(error: BaseException, kind: str) -> str:
    message = str(public_text(str(error)))[:400]
    if kind == "probe":
        return f"读取视频信息失败：{message}"
    if kind == "storage":
        return f"存储访问异常：{message}"
    return message or "画面文字翻译失败"
