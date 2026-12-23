"""AI 字幕编排服务: 提交/状态/执行/重试/用量, 挂接现有后台任务系统。

执行链(全部在 worker 线程内, checkpoint 响应取消):
probe -> extract(分段 flac) -> asr(逐段上传, 计费) -> merge -> timeline
-> context(小寻整集分析) -> translate(分批) -> validate -> render(ASS/SRT)
-> save(store_generated_subtitle 落到视频旁)。

阶段产物分层落盘(ArtifactStore), manifest 签名幂等: 重试/重翻不再重复
调用已完成的付费阶段。进度/阶段/ETA 经 progress(extra={"aisubs": ...})
写入任务记录, 由任务域 public_projection 白名单透出。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

from ..jobs.contracts import ACTIVE_STATUSES, TERMINAL_STATUSES, DedupePolicy, JobActor, JobSubmission
from ..jobs.execution import ExecutionCanceled, ExecutionLost
from ..jobs.ports import DomainJobCapabilities
from ..media_storage import MEDIA_STORAGE_GUARD
from ..playback.rules import media_cache_key
from ..playback.subtitle_rules import GENERATED_SUBTITLE_MARKER, generated_subtitle_names
from ..rules.asr_providers import asr_provider_values
from .artifacts import ASR_RAW_NAME, CUES_NAME, TRANSLATION_NAME, ArtifactStore, asr_signature
from .asr import (
    AsrChunkResult,
    SegmentTiming,
    TranscriptionClient,
    TranscriptionError,
    WordTiming,
    chunk_plan,
    merge_chunk_results,
    unmask_asr_token,
)
from .config import (
    AiSubsConfig,
    AsrModelCard,
    configured,
    resolve_config_cards,
    resolve_config_chain,
)
from .lrc_align import inject_aligned_song_lyrics, interval_has_aligned_lrc
from .oped import (
    ROLE_VALUES,
    find_acoustic_song_asr_gaps,
    find_oped_asr_gaps,
    find_quiet_speech_gaps,
    resolve_cue_roles,
)
from .series_memory import (
    SeriesEpisodeRef,
    SeriesMemoryStore,
    resolve_series_ref,
    select_prior_summaries,
    summarize_episode_and_glossary,
)
from .subtitle_output import (
    LAYOUT_VALUES,
    build_bilingual_ass,
    parse_ass_duration_seconds,
)
from .timeline import build_cues
from .timing_quality import chunk_timing_problem, repair_chunk_timing
from .translation import (
    BatchOutcome,
    TranslationUnavailable,
    build_glossary,
    build_translation_batches,
    format_context_line,
    needs_glossary_refresh,
    translate_batch,
)

LOG = logging.getLogger("uvicorn.error.aisubs.service")

JOB_TYPE = "ai_subtitle"
PERMISSION_KEY = "subtitle.ai_generate"
SOURCE_TAG = "ai_subtitle"


STAGES: tuple[tuple[str, str, int, int], ...] = (
    # (key, label, percent_from, percent_to)
    ("probe", "读取媒体与检查音轨", 2, 4),
    ("extract", "提取与预处理音频", 4, 12),
    ("asr", "语音识别", 12, 52),
    ("merge", "合并识别结果", 52, 55),
    ("timeline", "字幕切分与时间轴校正", 55, 60),
    ("context", "小寻上下文分析", 60, 64),
    ("translate", "小寻分批翻译", 64, 88),
    ("validate", "翻译结果校验", 88, 90),
    ("render", "生成 ASS/SRT 字幕", 90, 96),
    ("save", "保存并注册字幕", 96, 100),
)
_STAGE_KEYS = [key for key, _label, _from, _to in STAGES]

MAX_ASSUMED_AUDIO_MINUTES = 240  # 超长音轨直接拒绝(疑似选错文件)
# 主 ASR 分段并发上限: 首段先串行探针(验证鉴权/配额/分段大小不触发 too_large),
# 探针通过后再按最多 3 路波次并发提取与识别, 并在落盘时按 offset 严格保序。
_ASR_CHUNK_CONCURRENCY = 3
# 偶发的空 200 响应(未计费)不能当作"无对白"; 重试后仍为空则中止,
# 避免把部分缺失的分段静默写进最终字幕。
EMPTY_CHUNK_RETRIES = 2
EMPTY_CHUNK_RETRY_DELAY_SECONDS = 2.0
# provider 偶发返回压缩/超长时间戳; 重试后仍异常则中止, 不保存重叠闪烁字幕。
TIMING_CHUNK_RETRIES = 2
TIMING_CHUNK_RETRY_DELAY_SECONDS = 2.0
# OP/ED 空窗补捞的静音阈值(dB): 低于该值视为真静音(如纯黑幕), 跳过补捞不浪费 ASR 费用。
_SONG_GAP_SILENCE_DB = -42.0
# 主 ASR 音轨动态响度均衡: 轻度抬升轻声/电视采访/耳语(-35dB 左右)到可识别响度, 同时不失真不改时间戳。
_MAIN_ASR_AUDIO_FILTER = "highpass=f=80,dynaudnorm=f=250:g=15:p=0.92:m=12:r=0.5:b=1"
# 中段轻声对白补捞响度窗口(dB): 仅针对可听轻声(-48..-20 dB), 跳过真静音与正常大声无词段。
_QUIET_GAP_MIN_DB = -48.0
_QUIET_GAP_MAX_DB = -20.0
_VOLUMEDETECT_MEAN_RE = re.compile(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB")


class SubmissionRejected(RuntimeError):
    """用户可理解的提交拒绝(重复提交/超限/未配置)。"""

    def __init__(self, message: str, *, code: str = "rejected", job: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.job = job


class AiSubtitleService:
    def __init__(
        self,
        runtime: Any,
        *,
        ffmpeg_path: Callable[[], str],
        ffprobe_path: Callable[[], str],
        artifacts_dir: Callable[[], Path],
        opener_factory: Callable[[], Any] | None = None,
        characters_fetcher: Callable[[int], list[dict[str, Any]]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._runtime = runtime
        self._ffmpeg_path = ffmpeg_path
        self._ffprobe_path = ffprobe_path
        self._artifacts = ArtifactStore(artifacts_dir)
        self._opener_factory = opener_factory
        self._characters_fetcher = characters_fetcher
        self._clock = clock
        self._sleep = sleep
        self._active_lock = threading.Lock()
        self._active_count = 0
        # Usage is a read-modify-write on a cache entry; concurrent jobs would
        # otherwise lose each other's totals.
        self._usage_lock = threading.Lock()
        self._series_memory = SeriesMemoryStore(self._cache_get, self._cache_set)

    # ------------------------------------------------------------------ inputs

    @property
    def artifacts(self) -> ArtifactStore:
        return self._artifacts

    def _config(self) -> AiSubsConfig:
        return self._config_chain()[0]

    def _config_chain(self) -> list[AiSubsConfig]:
        """有序语音识别模型链(主模型在前); 顶层单模型旧配置退化为单元素链。"""
        payload = self._runtime.configuration.private_payload()
        return resolve_config_chain((payload or {}).get("aisubs"))

    def _jobs(self) -> DomainJobCapabilities:
        jobs = getattr(self._runtime, "jobs", None)
        ports = getattr(jobs, "aisubs", None)
        if ports is None:
            raise RuntimeError("job capabilities unavailable")
        return cast(DomainJobCapabilities, ports)

    def _video(self, bangumi_id: int, episode: float, file_index: int, episode_kind: str = "tv") -> dict[str, Any]:
        payload = self._runtime.playback_sources.video_payload(int(bangumi_id), float(episode), int(file_index), episode_kind)
        if not isinstance(payload, dict) or not isinstance(payload.get("file"), dict):
            raise ValueError("找不到对应的视频文件，请刷新后重试")
        return payload

    def _video_path(self, payload: Mapping[str, Any]) -> Path:
        return cast(Path, self._runtime.playback_sources.ensure_media_file_path(Path(payload["file"]["path"])))

    @staticmethod
    def _check_submitted_source(path: Path, payload: Mapping[str, Any]) -> None:
        fingerprint = payload.get("video")
        if not isinstance(fingerprint, Mapping):
            return  # Historical tasks submitted before the fingerprint was added.
        stat = path.stat()
        version = fingerprint.get("version")
        if (str(path) != fingerprint.get("path") or stat.st_size != fingerprint.get("size")
                or stat.st_mtime_ns != fingerprint.get("mtime_ns")
                or (version is not None and media_cache_key(path, stat) != version)):
            raise ValueError("字幕任务的原始片源已变化，请重新选择后提交")

    def _media_labels(self, payload: Mapping[str, Any]) -> tuple[str, str]:
        raw_item = payload.get("item")
        item = raw_item if isinstance(raw_item, dict) else {}
        title = str(item.get("title") or payload.get("file", {}).get("name") or "未知番剧")
        raw_episode = payload.get("episode")
        try:
            episode_number = float(raw_episode or 0)
        except (TypeError, ValueError):
            episode_number = 0.0
        # 整数集数显示为「第 1 集」而不是「第 1.0 集」; 保留小数集数(如 11.5)。
        episode_text = str(int(episode_number)) if episode_number == int(episode_number) else str(episode_number)
        episode_label = f"第 {episode_text} 集" if episode_number > 0 else ""
        return title, episode_label

    # ------------------------------------------------------------------ probe

    def _probe_audio(self, path: Path) -> dict[str, Any]:
        command = [
            self._ffprobe_path(), "-v", "error",
            "-show_entries",
            "format=duration:stream=index,codec_type,codec_name,channels"
            ":stream_tags=language,title:stream_disposition=default",
            "-of", "json", str(path),
        ]
        result = MEDIA_STORAGE_GUARD.run_probe(command, path, timeout=120)
        if result.returncode != 0 or not result.stdout:
            detail = (result.stderr or b"").decode("utf-8", "replace").strip()[:200]
            raise ValueError(f"无法读取媒体音轨信息：{detail or 'ffprobe 失败'}")
        document = json.loads(result.stdout.decode("utf-8", "replace"))
        tracks: list[dict[str, Any]] = []
        for stream in document.get("streams") or []:
            if str(stream.get("codec_type") or "") != "audio":
                continue
            tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
            tracks.append({
                "index": int(stream.get("index") or 0),
                "codec": str(stream.get("codec_name") or ""),
                "channels": int(stream.get("channels") or 0),
                "language": str(tags.get("language") or "").lower(),
                "title": str(tags.get("title") or ""),
                "default": bool((stream.get("disposition") or {}).get("default")),
            })
        if not tracks:
            raise ValueError("该视频没有可用的音轨")
        try:
            duration = float((document.get("format") or {}).get("duration") or 0.0)
        except (TypeError, ValueError):
            duration = 0.0
        return {"duration": duration, "tracks": tracks}

    @staticmethod
    def _pick_track(tracks: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, bool]:
        """优先日语原声; 完全无语言标记且多轨时视为有歧义, 交给用户选。"""
        if not tracks:
            return None, False
        japanese = [track for track in tracks if track.get("language") in ("jpn", "ja")]
        if len(japanese) == 1:
            return japanese[0], False
        if len(japanese) > 1:
            titled = [track for track in japanese
                      if "主" in str(track.get("title") or "") or track.get("default")]
            return (titled or japanese)[0], len(titled) != 1
        if len(tracks) == 1:
            return tracks[0], False
        if all(not track.get("language") for track in tracks):
            titled = [track for track in tracks if track.get("default")]
            if len(titled) == 1:
                return titled[0], False
            return None, True
        return tracks[0], False

    @staticmethod
    def _track_label(track: Mapping[str, Any]) -> str:
        language = str(track.get("language") or "")
        name = {"jpn": "日语", "ja": "日语", "chi": "中文", "zho": "中文", "eng": "英语", "kor": "韩语"}.get(language, language or "音轨")
        title = str(track.get("title") or "").strip()
        channels = int(track.get("channels") or 0)
        suffix = f" · {channels}.1 声道".replace(" .", ".") if channels else ""
        return f"{name}{f'（{title}）' if title else ''}{suffix}"

    # ------------------------------------------------------------------ status

    def status_payload(self, actor: JobActor, bangumi_id: int, episode: float, file_index: int,
                       episode_kind: str = "tv") -> dict[str, Any]:
        config = self._config()
        payload = self._video(bangumi_id, episode, file_index, episode_kind)
        path = self._video_path(payload)
        audio = self._probe_audio(path)
        default_track, ambiguous = self._pick_track(audio["tracks"])
        media_key = self._media_key(bangumi_id, episode, file_index, episode_kind)
        active = self._find_jobs(actor, media_key, statuses=ACTIVE_STATUSES)
        terminal = self._find_jobs(actor, media_key, statuses=TERMINAL_STATUSES)
        existing: list[dict[str, Any]] = []
        try:
            listing = self._runtime.subtitles.subtitle_payload(int(bangumi_id), float(episode), int(file_index), episode_kind)
            existing = [
                {"id": item["id"], "name": item["name"]}
                for item in listing.get("subtitles") or []
                if isinstance(item, dict) and (
                    str(item.get("name") or "").startswith(GENERATED_SUBTITLE_MARKER)
                    or item.get("name") in {f"{path.stem}.AI.chs&jpn.ass", f"{path.stem}.AI.chs&jpn.srt"})
            ]
        except Exception:
            LOG.debug("aisubs status subtitle listing failed", exc_info=True)
        series_ref = resolve_series_ref(
            payload, bangumi_id=bangumi_id, episode=episode, episode_kind=episode_kind,
        )
        memory = self._series_memory.load(series_ref.series_key)
        episode_summary = ""
        for entry in memory.get("episodes") or []:
            if isinstance(entry, Mapping) and str(entry.get("episode_key") or "") == series_ref.episode_key:
                episode_summary = str(entry.get("summary") or "")
                break
        raw_mem_glossary = memory.get("glossary")
        memory_glossary: Mapping[str, Any] = raw_mem_glossary if isinstance(raw_mem_glossary, Mapping) else {}
        return {
            "ok": True,
            "enabled": bool(config.enabled),
            "configured": bool(config.usable),
            "duration": round(audio["duration"], 3),
            "tracks": [dict(track, label=self._track_label(track)) for track in audio["tracks"]],
            "default_track_index": default_track.get("index") if default_track else None,
            "ambiguous_track": bool(ambiguous),
            "active_job": self._project(active[0], actor) if active else None,
            "recent_job": self._project(terminal[0], actor) if terminal else None,
            "existing": existing,
            "estimate": self._submit_eta_hint(audio["duration"]),
            "series_memory": {
                "series_key": series_ref.series_key,
                "series_title": series_ref.series_title,
                "episode_summary": episode_summary,
                "glossary_names": len(memory_glossary.get("names") or []),
                "glossary_terms": len(memory_glossary.get("terms") or []),
                "prior_episodes": len(select_prior_summaries(memory, series_ref)),
            },
        }

    def _media_key(self, bangumi_id: int, episode: float, file_index: int, episode_kind: str) -> tuple[int, float, int, str]:
        return (int(bangumi_id), float(episode), int(file_index), episode_kind)

    def _find_jobs(self, actor: JobActor, media_key: tuple[int, float, int, str], *, statuses: frozenset[str]) -> list[dict[str, Any]]:
        bangumi_id, episode, file_index, episode_kind = media_key

        def match(job: Mapping[str, Any]) -> bool:
            raw_payload = job.get("payload")
            payload = raw_payload if isinstance(raw_payload, dict) else {}
            owner_ok = str(job.get("owner_id") or "") == actor.user_id or actor.is_admin
            return owner_ok and (
                int(payload.get("bangumi_id") or 0) == bangumi_id
                and float(payload.get("episode") or 0) == episode
                and int(payload.get("file") or 0) == file_index
                and str(payload.get("episode_kind") or "tv") == episode_kind
            )

        return self._jobs().queries.find(match, statuses=statuses)

    def _project(self, job: Mapping[str, Any], actor: JobActor) -> dict[str, Any]:
        return self._jobs().queries.public_projection(job, actor=actor)

    # ------------------------------------------------------------------ submit

    def submit_payload(self, actor: JobActor, body: Mapping[str, Any], *,
                       agent_callback: Mapping[str, Any] | None = None,
                       enforce_user_limit: bool = True) -> dict[str, Any]:
        config = self._config()
        if not configured(config):
            raise SubmissionRejected(
                "AI 字幕功能未启用或语音识别未配置，请联系管理员在设置中完成配置", code="not_configured")
        bangumi_id = int(body.get("bangumi_id") or 0)
        episode = float(body.get("episode") or 0)
        file_index = int(body.get("file") or 0)
        episode_kind = str(body.get("episode_kind") or "tv")
        if episode_kind not in {"tv", "sp"}:
            raise SubmissionRejected("episode_kind 只支持 tv 或 sp", code="invalid")
        if not bangumi_id or episode <= 0:
            raise SubmissionRejected("缺少番剧或集数参数", code="invalid")
        payload = self._video(bangumi_id, episode, file_index, episode_kind)
        path = self._video_path(payload)
        # 截断源预检(与播放转码链同一守卫): 网盘取回中途的 .part 换名/半下载文件
        # 音轨时长会假性偏短, 曾静默产出只覆盖前几分钟的字幕——提交即拒绝。
        try:
            MEDIA_STORAGE_GUARD.probe_readable(path, check_matroska=True)
        except ValueError as error:
            raise SubmissionRejected(str(error), code="truncated_source") from None
        audio = self._probe_audio(path)
        if audio["duration"] > MAX_ASSUMED_AUDIO_MINUTES * 60:
            raise SubmissionRejected(f"音轨时长超过 {MAX_ASSUMED_AUDIO_MINUTES} 分钟，疑似选择了错误的文件", code="too_long")
        requested_index = body.get("track_index")
        track = None
        if requested_index is not None:
            track = next((item for item in audio["tracks"] if item["index"] == int(requested_index)), None)
            if track is None:
                raise SubmissionRejected("所选音轨不存在，请刷新后重试", code="invalid_track")
        else:
            track, ambiguous = self._pick_track(audio["tracks"])
            if ambiguous or track is None:
                raise SubmissionRejected("该视频有多条音轨且无法自动判断，请先选择音轨", code="track_required")
        mode = str(body.get("mode") or "auto")
        if mode not in ("auto", "retranslate", "full"):
            mode = "auto"
        language = config.language if config.language != "auto" else (track.get("language") or "ja")
        media_key = self._media_key(bangumi_id, episode, file_index, episode_kind)
        active = self._find_jobs(actor, media_key, statuses=ACTIVE_STATUSES)
        if active:
            raise SubmissionRejected("该集字幕正在生成中", code="active_exists", job=self._project(active[0], actor))
        if enforce_user_limit:
            active_all = self._jobs().queries.find(
                lambda job: str(job.get("owner_id") or "") == actor.user_id, statuses=ACTIVE_STATUSES)
            if len(active_all) >= config.per_user_active_limit:
                raise SubmissionRejected(
                    f"你已有 {len(active_all)} 个生成中的 AI 字幕任务（上限 {config.per_user_active_limit}），请等待完成后再提交",
                    code="user_limit")
        title, episode_label = self._media_labels(payload)
        stat = path.stat()
        cache_key = media_cache_key(path, stat)
        if mode == "full":
            self._artifacts.wipe(cache_key)
        elif mode == "retranslate":
            manifest = self._artifacts.load_manifest(cache_key)
            if not (manifest.get("asr") or {}).get("done"):
                raise SubmissionRejected("没有可复用的语音识别结果，无法只重新翻译；请选择完整生成", code="no_asr_cache")
        submission = JobSubmission(
            job_type=JOB_TYPE,
            title=f"AI 字幕 · {title} {episode_label}".strip(),
            actor=actor,
            message="已提交，等待后台处理…",
            payload={
                "bangumi_id": bangumi_id, "episode": episode, "file": file_index,
                "episode_kind": episode_kind,
                "track_index": int(track["index"]), "language": language,
                "cache_key": cache_key, "mode": mode,
                "video": {
                    "path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "version": cache_key,
                },
                "item_title": title, "episode_label": episode_label,
                **({"agent_followup": dict(agent_callback)} if agent_callback else {}),
            },
            idempotency_key=f"ai-subs:{cache_key}:{track['index']}",
            percent=2,
            extra={"queued_at": _now_iso(), "aisubs": self._initial_state(title, episode_label, track, audio["duration"])},
        )
        # 服务端原子去重: check-then-act 的活动检查挡不住近同时双击/双端并发
        # (并发双任务会双倍计费并互踩 ASR 工件, 2026-11-30 审查 F-2/F-01)。
        # 与 hardsub 提交同形: 已有同媒体同轨的活跃任务即拒绝。
        result = self._jobs().submission.submit(submission, dedupe=DedupePolicy(
            match=lambda job: ((job.get("payload") or {}).get("cache_key") == cache_key
                               and int((job.get("payload") or {}).get("track_index") or -1) == int(track["index"])),
            active_statuses=ACTIVE_STATUSES, persist_on_existing=False))
        if not result.created:
            raise SubmissionRejected("该集字幕正在生成中", code="active_exists")
        projected = self._jobs().queries.public_projection(result.job, actor=actor)
        return {"ok": True, "created": result.created, "reused": result.reused, "job": projected,
                "estimate": self._submit_eta_hint(audio["duration"])}

    def submit_translation(self, actor: JobActor, body: Mapping[str, Any], *,
                           agent_callback: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Agent entry point: one episode or a serial batch of local playable episodes."""
        if body.get("episode") is not None and float(body.get("episode") or 0) > 0:
            return self.submit_payload(actor, body, agent_callback=agent_callback)
        from .batch import submit_batch

        return submit_batch(self, actor, body, agent_callback=agent_callback)

    def submit_batch_payload(self, actor: JobActor, body: Mapping[str, Any], *,
                             agent_callback: Mapping[str, Any] | None = None) -> dict[str, Any]:
        from .batch import submit_batch

        return submit_batch(self, actor, body, agent_callback=agent_callback)

    def run_batch_job(self, job_id: str) -> None:
        from .batch import run_batch

        run_batch(self, job_id)

    def retry_payload(self, actor: JobActor, job_id: str) -> dict[str, Any]:
        job = self._jobs().queries.get(str(job_id or ""))
        if not isinstance(job, dict):
            raise SubmissionRejected("任务不存在", code="missing")
        if str(job.get("owner_id") or "") != actor.user_id and not actor.is_admin:
            raise SubmissionRejected("只能重试自己的任务", code="forbidden")
        if str(job.get("status") or "") not in TERMINAL_STATUSES:
            raise SubmissionRejected("任务仍在进行中，无需重试", code="active_exists",
                                     job=self._project(job, actor))
        raw_payload = job.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        if str(job.get("type") or "") != JOB_TYPE or not payload.get("bangumi_id"):
            raise SubmissionRejected("不是可重试的 AI 字幕任务", code="invalid")
        try:
            return self.submit_payload(actor, {
                "bangumi_id": payload.get("bangumi_id"), "episode": payload.get("episode"),
                "file": payload.get("file"), "track_index": payload.get("track_index"),
                "mode": "auto",
            })
        except SubmissionRejected as exc:
            # 用户在上一次重试已入队/运行时再次点重试, 返回该活动任务而不是
            # 409; 任务页会直接显示进度, 不再出现裸 HTTP 409。
            if exc.code == "active_exists" and exc.job is not None:
                return {"ok": True, "created": False, "reused": True, "job": exc.job}
            raise

    def _initial_state(self, title: str, episode_label: str, track: Mapping[str, Any], duration: float) -> dict[str, Any]:
        stages = [{"key": "queue", "label": "等待处理", "status": "running", "detail": ""}]
        stages.extend({"key": key, "label": label, "status": "pending", "detail": ""} for key, label, _from, _to in STAGES)
        return {
            "media": {"title": title, "episode_label": episode_label},
            "track": {"index": int(track.get("index") or 0), "label": self._track_label(track)},
            "audio_seconds": round(duration, 1) if duration else None,
            "cue_count": None,
            "cost_usd": 0.0,
            "usage_seconds": 0.0,
            "stage": {"key": "queue", "label": "等待处理"},
            "stages": stages,
            "eta": self._submit_eta_hint(duration) or None,
        }

    # -------------------------------------------------------------------- test

    def _test_draft(self, draft: Mapping[str, Any] | None) -> dict[str, Any]:
        """把设置页草稿叠到已存配置上, 得到「测试连接」要验证的 aisubs 视图。"""
        import dataclasses

        saved = self._config()
        merged: dict[str, Any] = dataclasses.asdict(saved)
        if isinstance(draft, dict):
            provider_patch = {key: draft[key] for key in ("provider", "base_url", "model") if draft.get(key) is not None}
            provider, base_url, model = asr_provider_values(merged, provider_patch)
            merged.update(provider=provider, base_url=base_url, model=model)
            for key in ("enabled", "language", "request_timeout"):
                if key in draft and draft.get(key) is not None:
                    merged[key] = draft.get(key)
            key_text = str(draft.get("api_key") or "").strip()
            if key_text and key_text != "***":
                merged["api_key"] = key_text
            if draft.get("clear_aisubs_api_key"):
                merged["api_key"] = ""
            if "providers" in draft:
                # 草稿多模型清单: 每张卡片都是一个待验证的模型(含未启用)。
                # 密钥继承: 卡片留空=沿用同 id 已存密钥; 存量「顶层密钥+空清单」
                # 首次迁移时顶层密钥归入第一张卡片(与设置存储补丁路径同规则)。
                draft_models = draft.get("providers")
                stored_aisubs = (self._runtime.configuration.private_payload() or {}).get("aisubs") or {}
                stored_models = stored_aisubs.get("providers")
                known_keys: dict[str, str] = {}
                if isinstance(stored_models, list):
                    known_keys = {str(entry.get("id") or ""): str(entry.get("api_key") or "")
                                  for entry in stored_models if isinstance(entry, dict)}
                merged_models: list[Any] = []
                if isinstance(draft_models, list):
                    for entry in draft_models:
                        if not isinstance(entry, dict):
                            continue
                        if not str(entry.get("api_key") or "").strip():
                            pid = str(entry.get("id") or "")
                            inherited = known_keys.get(pid)
                            if inherited is None and not known_keys and entry is draft_models[0]:
                                inherited = str(merged.get("api_key") or "")
                            entry = {**entry, "api_key": inherited or ""}
                        merged_models.append(entry)
                merged["providers"] = merged_models
        return merged

    def _test_model(self, card: AsrModelCard, sample: bytes) -> dict[str, Any]:
        """验证单个模型; 任何失败都收敛为该模型的 ok=False 结果, 绝不向外抛。"""
        config = card.config
        outcome: dict[str, Any] = {
            "id": card.id, "enabled": card.enabled, "provider": config.provider,
            "base_url": config.base_url, "model": config.model,
        }
        if not config.usable:
            return {**outcome, "ok": False, "kind": "config", "message": _ASR_NOT_CONFIGURED_MESSAGE}
        started = time.perf_counter()
        try:
            client = TranscriptionClient(
                config, opener=self._opener_factory() if self._opener_factory else None)
            result = client.transcribe(sample, language=config.language if config.language != "auto" else "ja",
                                       filename="silence.wav")
        except TranscriptionError as error:
            return {**outcome, "ok": False, "message": str(error), "kind": error.kind,
                    "elapsed_ms": _elapsed_ms(started)}
        except Exception as error:
            # 单个模型的意外异常只回报该卡片, 不拖垮其余模型的测试; 原始异常
            # 文本可能带内部细节, 只进日志不进响应。
            LOG.warning("aisubs connection test crashed provider=%s model=%s",
                        config.provider, config.model, exc_info=True)
            return {**outcome, "ok": False, "kind": "server",
                    "message": f"语音识别测试发生内部错误（{type(error).__name__}）",
                    "elapsed_ms": _elapsed_ms(started)}
        return {**outcome, "ok": True, "message": "连接成功", "elapsed_ms": _elapsed_ms(started),
                "usage_seconds": result.usage_seconds, "cost_usd": result.cost_usd}

    def test_connection(self, draft: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """逐模型测试: 清单里每张卡片(含未启用)各发一段 1s 静音, 并行执行、逐卡回报。

        单个模型的超时/限流重试不应拖住其余模型的验证, 所以各模型并行。顶层字段
        保留单模型时代的含义(取 0 号主模型)以兼容旧消费方, 逐卡明细在 results;
        ok 仅在全部模型通过时为 True。
        """
        cards = resolve_config_cards(self._test_draft(draft))
        sample = _silence_wav()
        outcomes: list[dict[str, Any]] = [{} for _ in cards]
        started = time.perf_counter()

        def run(index: int, card: AsrModelCard) -> None:
            outcomes[index] = self._test_model(card, sample)

        if len(cards) == 1:
            run(0, cards[0])
        else:
            with ThreadPoolExecutor(max_workers=len(cards), thread_name_prefix="aisubs-test") as pool:
                futures = [pool.submit(run, index, card) for index, card in enumerate(cards)]
                for future in futures:
                    future.result()
        results = outcomes
        passed = [item for item in results if item.get("ok")]
        if not passed and all(item.get("kind") == "config" for item in results):
            # 没有任何可测的模型(均未填密钥): 沿用单模型时代的提示。
            return {"ok": False, "message": _ASR_NOT_CONFIGURED_MESSAGE, "results": results}
        elapsed = _elapsed_ms(started)
        total = len(results)
        head = results[0]
        if total == 1 and head["ok"]:
            message = f"语音识别连接成功（{head['model']}，{head['elapsed_ms']} ms）"
        elif total == 1:
            message = str(head["message"])
        elif len(passed) == total:
            message = f"语音识别连接成功（{total} 个模型全部可用，{elapsed} ms）"
        elif passed:
            message = f"语音识别测试完成：{len(passed)}/{total} 个模型可用，其余失败（详见各模型结果）"
        else:
            message = f"语音识别测试失败：{total} 个模型均不可用（详见各模型结果）"
        failed = next((item for item in results if not item.get("ok")), None)
        payload: dict[str, Any] = {
            "ok": failed is None,
            "message": message,
            "elapsed_ms": elapsed,
            "base_url": head["base_url"],
            "model": head["model"],
            "usage_seconds": round(sum(float(item.get("usage_seconds") or 0.0) for item in results), 3),
            "cost_usd": round(sum(float(item.get("cost_usd") or 0.0) for item in results), 6),
            "results": results,
            "ok_count": len(passed),
            "total": total,
        }
        if failed is not None and "kind" in failed:
            payload["kind"] = failed["kind"]
        return payload

    def usage_payload(self) -> dict[str, Any]:
        total = self._cache_get("aisubs_usage", "total") or {}
        jobs = self._cache_get("aisubs_usage", "jobs") or []
        return {"ok": True, "total": total, "jobs": jobs[-20:]}

    def _cache_get(self, namespace: str, key: str) -> Any:
        entry = self._runtime.repository.get_cache_entry(namespace, key)
        return (entry or {}).get("value")

    def _cache_set(self, namespace: str, key: str, value: Any) -> None:
        self._runtime.repository.set_cache(namespace, key, value)

    def _record_usage(self, job: Mapping[str, Any], *, seconds: float, cost: float) -> None:
        try:
            with self._usage_lock:
                total = self._cache_get("aisubs_usage", "total") or {}
                jobs = self._cache_get("aisubs_usage", "jobs") or []
                total = {
                    "jobs": int(total.get("jobs") or 0) + 1,
                    "audio_seconds": round(float(total.get("audio_seconds") or 0) + seconds, 1),
                    "cost_usd": round(float(total.get("cost_usd") or 0) + cost, 6),
                    "updated_at": _now_iso(),
                }
                jobs.append({
                    "job_id": str(job.get("id") or ""), "title": str(job.get("title") or ""),
                    "audio_seconds": round(seconds, 1), "cost_usd": round(cost, 6), "created_at": _now_iso(),
                })
                self._cache_set("aisubs_usage", "total", total)
                self._cache_set("aisubs_usage", "jobs", jobs[-50:])
        except Exception:
            LOG.debug("aisubs usage recording failed", exc_info=True)

    # --------------------------------------------------------------------- ETA

    def _rates(self) -> dict[str, float]:
        return self._cache_get("aisubs_stats", "rates") or {}

    def _update_rate(self, key: str, sample: float, *, weight: float = 0.35) -> None:
        if sample <= 0:
            return
        try:
            rates = self._rates()
            previous = float(rates.get(key) or 0.0)
            value = sample if previous <= 0 else previous * (1 - weight) + sample * weight
            rates[key] = round(value, 4)
            self._cache_set("aisubs_stats", "rates", rates)
        except Exception:
            LOG.debug("aisubs rate update failed", exc_info=True)

    def _submit_eta_hint(self, audio_seconds: float) -> dict[str, Any] | None:
        rates = self._rates()
        asr_rate = float(rates.get("asr_seconds_per_audio_second") or 0)
        job_average = float(rates.get("job_seconds") or 0)
        if audio_seconds <= 0 or (asr_rate <= 0 and job_average <= 0):
            return None
        estimate = audio_seconds * asr_rate if asr_rate > 0 else job_average
        return {"min_seconds": int(estimate * 0.8), "max_seconds": int(estimate * 1.5),
                "note": None, "basis": "history"}

    def _refresh_eta(self, state: dict[str, Any], *, remaining_audio_seconds: float | None,
                     remaining_cues: int | None) -> None:
        """按实测速率刷新剩余时间估计; 没有历史速率时不伪造数字。"""
        rates = self._rates()
        asr_rate = float(rates.get("asr_seconds_per_audio_second") or 0)
        translate_rate = float(rates.get("translate_seconds_per_cue") or 0)
        estimate = 0.0
        known = False
        if remaining_audio_seconds is not None and remaining_audio_seconds > 0:
            if asr_rate > 0:
                estimate += remaining_audio_seconds * asr_rate
                known = True
            else:
                known = False
        if remaining_cues is not None and remaining_cues > 0 and translate_rate > 0:
            estimate += remaining_cues * translate_rate
            known = known or remaining_cues > 0
        if not known:
            return
        estimate = max(estimate, 30.0)
        state["eta"] = {"min_seconds": int(estimate * 0.8), "max_seconds": int(estimate * 1.4),
                        "note": None, "basis": "live", "updated_at": _now_iso()}

    # ---------------------------------------------------------------- execution

    def run_job(self, job_id: str) -> None:
        execution = self._jobs().execution
        claim = execution.claim(job_id, JOB_TYPE)
        if not claim.ok:
            LOG.info("aisubs job claim skipped id=%s reason=%s", job_id, claim.reason)
            return
        assert claim.job is not None and claim.token
        job = claim.job
        context = execution.execution_context(job_id, claim.token)
        state = dict(job.get("aisubs") or {})
        billing = {"cost": 0.0, "seconds": 0.0}
        acquired = False
        try:
            self._await_slot(context)
            acquired = True
            self._execute(job_id, claim.token, job, state, context, billing)
        except ExecutionCanceled:
            # 取消发生在付费分段之后时, 已发生的识别费用必须入账。
            self._record_billed_usage(job, state, billing)
            self._finish_stage(state, "canceled")
            execution.progress(job_id, token=claim.token, extra={"aisubs": state})
            execution.finish_canceled(job_id, "已取消；已完成阶段的识别结果已保留，重试时不会重复计费。",
                                      token=claim.token)
        except ExecutionLost:
            return
        except TranscriptionError as error:
            self._record_billed_usage(job, state, billing)
            self._fail(execution, job_id, claim.token, state, error, error.kind)
        except TranslationUnavailable as error:
            self._record_billed_usage(job, state, billing)
            self._fail(execution, job_id, claim.token, state, error, "translate_unavailable")
        except Exception as error:
            LOG.exception("aisubs job crashed id=%s", job_id)
            self._record_billed_usage(job, state, billing)
            self._fail(execution, job_id, claim.token, state, error, "internal")
        finally:
            if acquired:
                # 未获得槽位就被取消/失租的任务不扣减, 否则会替正在运行的任务释放并发额度。
                with self._active_lock:
                    self._active_count = max(0, self._active_count - 1)
            cache_key = str((job.get("payload") or {}).get("cache_key") or "")
            if cache_key:
                self._artifacts.cleanup_temp(cache_key)

    def _record_billed_usage(self, job: Mapping[str, Any], state: dict[str, Any],
                             billing: Mapping[str, float]) -> None:
        """只记本次任务新产生的 ASR 费用: 复用缓存/失败/取消都不得重复或漏记。

        billing 保存任务开始时的历史累计费用(来自 artifact manifest); 本次执行
        的费用是 state 与基线之差。取消路径与成功路径共用同一算法。
        """
        cost = max(0.0, float(state.get("cost_usd") or 0.0) - float(billing.get("cost") or 0.0))
        seconds = max(0.0, float(state.get("usage_seconds") or 0.0) - float(billing.get("seconds") or 0.0))
        if cost > 0 or seconds > 0:
            self._record_usage(job, seconds=seconds, cost=cost)

    def _fail(self, execution: Any, job_id: str, token: str, state: dict[str, Any], error: BaseException, kind: str) -> None:
        message = _friendly_error(error, kind)
        self._finish_stage(state, "failed", detail=message)
        execution.fail(job_id, token=token, error=message, message=message, extra={"aisubs": state})

    def _await_slot(self, context: Any) -> None:
        limit = max(1, int(self._config().max_concurrent))
        while True:
            context.checkpoint()
            with self._active_lock:
                if self._active_count < limit:
                    self._active_count += 1
                    return
            time.sleep(2.0)

    # stage helpers --------------------------------------------------------

    def _stage_percent(self, key: str) -> tuple[int, int]:
        for stage_key, _label, start, end in STAGES:
            if stage_key == key:
                return start, end
        return 0, 100

    def _advance(self, job_id: str, token: str, state: dict[str, Any], key: str, *,
                 status: str = "running", detail: str = "", percent: int | None = None,
                 extra_updates: Mapping[str, Any] | None = None) -> None:
        stages = state.setdefault("stages", [])
        label = key
        if key != "queue":
            # queue 是提交时创建的前置阶段; 第一个真实阶段开始时它已结束,
            # 否则成功任务卡片会一直显示"等待处理"在转圈。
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
                if status in ("success", "failed", "skipped", "canceled"):
                    stage["finished_at"] = _now_iso()
                label = str(stage.get("label") or key)
                break
        else:
            stages.append({"key": key, "label": key, "status": status, "detail": str(detail)[:300],
                           "started_at": _now_iso()})
        state["stage"] = {"key": key, "label": label, "status": status}
        if percent is None:
            start, _end = self._stage_percent(key)
            percent = start
        message: str | None = None
        if detail and status == "running":
            message = f"{label}：{detail}"[:200]
        elif status == "running":
            message = f"正在{label}…"
        if extra_updates:
            state.update(extra_updates)
        self._jobs().execution.progress(job_id, token=token, percent=int(percent), message=message,
                                        extra={"aisubs": state})

    def _finish_stage(self, state: dict[str, Any], status: str, *, detail: str = "") -> None:
        for stage in state.get("stages") or []:
            if stage.get("status") == "running":
                stage["status"] = status
                if detail:
                    stage["detail"] = str(detail)[:300]
                stage["finished_at"] = _now_iso()

    def _skip_remaining(self, state: dict[str, Any]) -> None:
        for stage in state.get("stages") or []:
            if stage.get("status") == "pending":
                stage["status"] = "skipped"

    # main pipeline --------------------------------------------------------

    def _execute(self, job_id: str, token: str, job: Mapping[str, Any], state: dict[str, Any], context: Any,
                 billing: dict[str, float]) -> None:
        raw_payload = job.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        cache_key = str(payload.get("cache_key") or "")
        if not cache_key:
            raise ValueError("任务缺少媒体缓存键，请重新提交")
        config_chain = self._config_chain()
        config = config_chain[0]
        if not configured(config):
            raise TranscriptionError("AI 字幕功能已被管理员停用", kind="not_configured")

        # ---- probe ----
        self._advance(job_id, token, state, "probe")
        video_payload = self._video(int(payload["bangumi_id"]), float(payload["episode"]), int(payload["file"]),
                                    str(payload.get("episode_kind") or "tv"))
        path = self._video_path(video_payload)
        self._check_submitted_source(path, payload)
        source_version = media_cache_key(path, path.stat())
        audio = self._probe_audio(path)
        track = next((item for item in audio["tracks"] if item["index"] == int(payload.get("track_index") or -1)), None)
        if track is None:
            raise ValueError("音轨已变化，无法继续；请重新提交任务")
        duration = audio["duration"] or float((video_payload.get("file") or {}).get("duration") or 0)
        if duration <= 0:
            duration = 0.0
        state["audio_seconds"] = round(duration, 1)
        title = str(payload.get("item_title") or "")
        prompt_hint = " ".join(part for part in (title, str(payload.get("episode_label") or "")) if part)
        self._advance(job_id, token, state, "probe", status="success",
                      detail=f"音轨 {self._track_label(track)} · 时长 {_minutes(duration)}",
                      percent=4)

        # 提前只读查询声学扫描结果(Model v2 / 章节 / ASS): 用于精准指导歌曲空窗补捞(不盲捞省额度,
        # 且支持剧场版全尺寸 ED/插入曲), 并在翻译阶段复用同一份结果, 避免重复访问 SQLite。
        acoustic_svc = getattr(self._runtime, "acoustic", None)
        acoustic_authoritative = False
        acoustic_intervals: list[dict[str, Any]] = []
        if acoustic_svc is not None:
            if hasattr(acoustic_svc, "enrich_episode_song_details"):
                try:
                    acoustic_svc.enrich_episode_song_details(path)
                except Exception:
                    LOG.debug("aisubs acoustic song enrichment skipped", exc_info=True)
            if hasattr(acoustic_svc, "episode_scan_for_video"):
                acoustic_authoritative, acoustic_intervals = acoustic_svc.episode_scan_for_video(path)
            elif hasattr(acoustic_svc, "intervals_for_video"):
                acoustic_intervals = acoustic_svc.intervals_for_video(path)

        # ---- extract + asr (逐段: 提取 flac -> 上传; 断点续传按段复用) ----
        language = str(payload.get("language") or config.language)
        signature = asr_signature(config.model, language, int(payload.get("track_index") or -1),
                                  provider=config.provider)
        manifest = self._artifacts.load_manifest(cache_key)
        cached_asr = (manifest.get("asr") or {}) if isinstance(manifest.get("asr"), dict) else {}
        if str(cached_asr.get("signature") or "") == signature:
            # 历史累计费用只用于展示; 本任务新账单从该基线起算。
            billing["cost"] = float(cached_asr.get("cost_usd") or 0.0)
            billing["seconds"] = float(cached_asr.get("usage_seconds") or 0.0)
        chunks: list[AsrChunkResult] = []
        if cached_asr.get("done") and cached_asr.get("signature") == signature:
            raw = self._artifacts.read_stage(cache_key, ASR_RAW_NAME)
            if isinstance(raw, list) and raw:
                cached_chunks = [_chunk_from_stored(item) for item in raw if isinstance(item, dict)]
                cache_plan = chunk_plan(duration or 0.0, segment_seconds=config.segment_seconds,
                                        overlap_seconds=config.overlap_seconds)
                if _asr_cache_complete(cached_chunks, duration, plan=cache_plan):
                    chunks = cached_chunks
                else:
                    # 缓存可能含旧版本留下的空响应或压缩/超长时间戳; 重新进入
                    # ASR 只补缺失/异常的分段, 正常内容仍从工件恢复, 不重复计费。
                    LOG.warning("aisubs cached ASR incomplete key=%s; resuming missing/invalid chunks",
                                cache_key[:12])
        if chunks:
            cost_total = float(cached_asr.get("cost_usd") or 0.0)
            usage_total = float(cached_asr.get("usage_seconds") or 0.0)
            state["cost_usd"] = round(cost_total, 6)
            state["usage_seconds"] = round(usage_total, 1)
            rescued_cached = 0
            # 旧缓存(例如此前未关 tag_audio_events 导致 ED 被吞掉的集数)在非 retranslate 模式下
            # 做一次轻量 OP/ED 空窗检查: 无空窗零开销; 发现 55~145s 非静音空窗则只补捞该段歌曲。
            if (str(payload.get("mode") or "auto") != "retranslate"
                    and duration >= 300.0
                    and not cached_asr.get("song_gaps_checked")):
                cached_words, _ = merge_chunk_results(chunks, overlap_seconds=config.overlap_seconds)
                if acoustic_intervals:
                    unaligned = [
                        it for it in acoustic_intervals
                        if not interval_has_aligned_lrc(it, total_duration=duration)
                    ]
                    has_song_gaps = bool(find_acoustic_song_asr_gaps(cached_words, unaligned, duration)) if unaligned else False
                elif acoustic_authoritative:
                    has_song_gaps = False
                else:
                    has_song_gaps = bool(find_oped_asr_gaps(cached_words, duration))
                if has_song_gaps:
                    raw_stored = self._artifacts.read_stage(cache_key, ASR_RAW_NAME)
                    stored_chunks = _normalize_stored_chunks(
                        [item for item in raw_stored if isinstance(item, dict)]
                    ) if isinstance(raw_stored, list) else [_chunk_to_stored(item) for item in chunks]
                    raw_checked = cached_asr.get("rescued_gaps")
                    already_checked = {int(v) for v in raw_checked if isinstance(v, (int, float))} if isinstance(raw_checked, list) else set()
                    rescue_client = TranscriptionClient(
                        config,
                        opener=self._opener_factory() if self._opener_factory else None,
                        checkpoint=context.checkpoint,
                    )
                    chunks, stored_chunks, cost_total, usage_total, already_checked, rescued_cached = self._rescue_song_gaps(
                        job_id, token, state, context, config, rescue_client, path, track,
                        duration, prompt_hint, cache_key, language, chunks, stored_chunks,
                        already_checked_offsets=already_checked,
                        cost_total=cost_total,
                        usage_total=usage_total,
                        acoustic_intervals=acoustic_intervals,
                        acoustic_authoritative=acoustic_authoritative,
                    )
                    self._artifacts.write_stage(cache_key, ASR_RAW_NAME, stored_chunks)
                    self._artifacts.update_manifest(cache_key, asr={
                        "done": True,
                        "song_gaps_checked": True,
                        "rescued_gaps": sorted(already_checked),
                        "cost_usd": round(cost_total, 6),
                        "usage_seconds": round(usage_total, 1),
                    })
                else:
                    self._artifacts.update_manifest(cache_key, asr={"song_gaps_checked": True})
            if rescued_cached:
                self._advance(job_id, token, state, "extract", status="success",
                              detail=f"复用已有识别并补充提取 {rescued_cached} 段 OP/ED 音频", percent=12)
                self._advance(job_id, token, state, "asr", status="success",
                              detail=f"复用已有识别并补捞 {rescued_cached} 段 OP/ED 歌词", percent=52)
            else:
                self._advance(job_id, token, state, "extract", status="skipped", detail="复用已完成的识别结果", percent=52)
                self._advance(job_id, token, state, "asr", status="skipped", detail="复用已完成的识别结果", percent=52)
        else:
            # 多模型递补(仿小寻 AI 提供商): 当前模型识别失败(鉴权/配额/无时间
            # 戳/重试耗尽的服务端错误)时按优先级自动切换下一个启用模型, 在同
            # 一次执行内完成整段 ASR。音频提取失败(ffmpeg/存储)与任务取消/
            # 丢失不属于 provider 故障, 不递补, 原样抛出。
            for chain_index, attempt_config in enumerate(config_chain):
                try:
                    chunks, state = self._run_asr(
                        job_id, token, state, context, attempt_config, path, track,
                        duration, prompt_hint, cache_key, language,
                        acoustic_intervals=acoustic_intervals,
                        acoustic_authoritative=acoustic_authoritative,
                    )
                    break
                except TranscriptionError as error:
                    if chain_index >= len(config_chain) - 1:
                        raise
                    next_config = config_chain[chain_index + 1]
                    note = (f"识别模型 {attempt_config.provider}/{attempt_config.model} "
                            f"失败（{error}），自动切换到 {next_config.provider}/{next_config.model}")
                    LOG.warning("aisubs model fallback %s:%s -> %s:%s job=%s kind=%s",
                                attempt_config.provider, attempt_config.model,
                                next_config.provider, next_config.model, job_id, error.kind)
                    self._advance(job_id, token, state, "asr", detail=note)
                    fallbacks = state.setdefault("asr_fallbacks", [])
                    fallbacks.append({
                        "from": f"{attempt_config.provider}:{attempt_config.model}",
                        "to": f"{next_config.provider}:{next_config.model}",
                        "kind": error.kind, "message": str(error)[:200],
                    })
            self._advance(job_id, token, state, "extract", status="success",
                          detail=f"共 {len(chunks)} 段音频 · 全片 {_minutes(duration)}", percent=12)
            self._advance(job_id, token, state, "asr", status="success",
                          detail=f"{len(chunks)} 段识别完成"
                          + (f" · 费用 ${float(state.get('cost_usd') or 0):.4f}" if state.get("cost_usd") else ""),
                          percent=52)

        # ---- merge ----
        self._advance(job_id, token, state, "merge")
        words, segments = merge_chunk_results(chunks, overlap_seconds=config.overlap_seconds)
        self._advance(job_id, token, state, "merge", status="success",
                      detail=f"共 {len(words)} 个词 · {len(segments)} 个片段", percent=55)

        # ---- timeline ----
        self._advance(job_id, token, state, "timeline")
        cues = build_cues(words, segments=segments, total_duration=duration or None)
        cues = inject_aligned_song_lyrics(cues, acoustic_intervals, total_duration=duration or None)
        state["cue_count"] = len(cues)
        if not cues:
            self._skip_remaining(state)
            self._record_billed_usage(job, state, billing)
            finished = self._jobs().execution.complete(
                job_id, token=token, message="未识别到任何对白（可能是无台词或纯音乐音轨），未生成字幕。",
                result={"message": "未识别到对白，未生成字幕",
                        "steps": [{"title": "语音识别", "detail": f"音频 { _minutes(duration) }，无对白"}]},
                extra={"aisubs": state})
            if finished.ok:
                self._chain_hardsub(job_id, token, job, payload)
            return
        self._artifacts.write_stage(cache_key, CUES_NAME, {"duration": duration, "cues": cues})
        self._artifacts.update_manifest(cache_key, cues={"done": True, "count": len(cues)})
        self._advance(job_id, token, state, "timeline", status="success",
                      detail=f"切分出 {len(cues)} 条字幕", percent=60)

        # ---- context + translate + validate ----
        bangumi_id_value = int(payload["bangumi_id"])
        episode_value = float(payload["episode"])
        file_value = int(payload["file"])
        episode_kind = str(payload.get("episode_kind") or "tv")
        series_ref = resolve_series_ref(
            video_payload,
            bangumi_id=bangumi_id_value,
            episode=episode_value,
            episode_kind=episode_kind,
            fallback_title=title,
            episode_label=str(payload.get("episode_label") or ""),
        )
        series_memory = self._series_memory.load(series_ref.series_key)
        official_cast = self._load_official_cast(video_payload, bangumi_id_value)
        translations, layouts, roles, corrections, glossary, translated_fresh, state = self._run_translation(
            job_id, token, state, context, cues, cache_key, title,
            total_duration=duration or None,
            force_retranslate=str(payload.get("mode") or "auto") == "retranslate",
            series_ref=series_ref,
            series_memory=series_memory,
            official_cast=official_cast,
            acoustic_intervals=acoustic_intervals)

        # ---- render ----
        self._advance(job_id, token, state, "render")
        # layout / OP/ED role / ASR 上下文纠错原文合并进渲染副本; cues.json 保留纯原始 ASR 时间轴。
        render_cues = [
            dict(
                cue,
                text=str(corrections.get(str(cue.get("id") or "")) or cue.get("text") or ""),
                layout=str(layouts.get(str(cue.get("id") or "")) or ""),
                role=str(roles.get(str(cue.get("id") or "")) or ""),
            )
            for cue in cues
        ]
        # 落盘的 AI 双语 ASS 采用账号无关的中性语义轨道(v2 标记),
        # 播放渲染/转码烧录时再按当前观看账号的 subtitle_style 偏好动态渲染,
        # 确保同一份 AI 字幕在不同账号下各自呈现对应个性化样式。
        ass_text = build_bilingual_ass(
            render_cues, translations, title=title,
            font_family=config.font_for("zh"), source_font_family=config.font_for(language),
            style_prefs=None,
        )
        ass_events = len(_ASS_EVENT_LINE.findall(ass_text))
        ass_span = parse_ass_duration_seconds(ass_text)
        if ass_events == 0:
            raise ValueError("生成的 ASS 字幕为空，请重试")
        if duration and ass_span is not None and ass_span > duration + 5:
            raise ValueError("字幕时间轴超出媒体时长，已中止保存")
        self._artifacts.write_stage(cache_key, "final.ass", ass_text)
        self._advance(job_id, token, state, "render", status="success",
                      detail=f"ASS {ass_events} 行", percent=96)

        # ---- save ----
        self._advance(job_id, token, state, "save")
        ass_name, _legacy_srt_name = generated_subtitle_names(path)
        self._check_submitted_source(
            self._video_path(self._video(bangumi_id_value, episode_value, file_value, episode_kind)), payload)
        saved = self._runtime.subtitles.store_generated_subtitle(
            bangumi_id_value, episode_value, file_value, ass_name, ass_text.encode("utf-8"), episode_kind,
            expected_source_version=source_version)
        subtitle = (saved or {}).get("subtitle") or {}

        # ---- post-save: 输出简短本集总结 + 跨季度专有词汇表持久化 (best-effort) ----
        episode_summary, saved_glossary = self._finalize_episode_memory(
            cues=cues,
            translations=translations,
            corrections=corrections,
            roles=roles,
            glossary=glossary,
            series_ref=series_ref,
            series_memory=series_memory,
            cache_key=cache_key,
            translated_fresh=translated_fresh,
        )
        state["series_key"] = series_ref.series_key
        state["series_title"] = series_ref.series_title
        state["asr_corrections"] = len(corrections)
        if episode_summary:
            state["episode_summary"] = episode_summary
        state["glossary_counts"] = {
            "names": len(saved_glossary.get("names") or []),
            "terms": len(saved_glossary.get("terms") or []),
        }

        self._advance(job_id, token, state, "save", status="success",
                      detail=str(subtitle.get("name") or ass_name), percent=100)
        self._skip_remaining_stage(state)
        cost = float(state.get("cost_usd") or 0.0)
        self._record_billed_usage(job, state, billing)
        if float(state.get("usage_seconds") or 0.0) > 0:
            self._update_rate("job_seconds", max(1.0, time.time() - _parse_iso(job.get("created_at"))))
        translate_detail = (
            f"{len(translations)} 条中文"
            + (f" · 纠错 {len(corrections)} 处" if corrections else "")
            + (f" · {state.get('translate_failures')} 条保留原文" if state.get("translate_failures") else "")
        )
        result_steps = [
            {"title": "语音识别", "detail": f"音频 {_minutes(duration)} · {len(chunks)} 段"
                        + (f" · 费用 ${cost:.4f}" if cost else "")},
            {"title": "时间轴", "detail": f"{len(words)} 个词 -> {len(cues)} 条字幕"},
            {"title": "小寻翻译", "detail": translate_detail},
            {"title": "已保存", "detail": str(subtitle.get("name") or ass_name)},
        ]
        if episode_summary:
            result_steps.append({"title": "本集总结", "detail": episode_summary})
        result_payload: dict[str, Any] = {
            "message": "AI 双语字幕已生成并加入字幕列表",
            "steps": result_steps,
            "asr_corrections": len(corrections),
            "series_key": series_ref.series_key,
            "glossary": {
                "names": list(saved_glossary.get("names") or []),
                "terms": list(saved_glossary.get("terms") or []),
                "style": str(saved_glossary.get("style") or ""),
            },
        }
        if episode_summary:
            result_payload["summary"] = episode_summary
        finished = self._jobs().execution.complete(
            job_id, token=token,
            message=f"双语字幕已生成：{len(cues)} 条字幕 · 识别 {round(float(state.get('usage_seconds') or 0), 1)} 秒音频"
                    + (f" · 费用 ${cost:.4f}" if cost else ""),
            result=result_payload,
            extra={"aisubs": state})
        if finished.ok:
            self._chain_hardsub(job_id, token, job, payload)

    def _chain_hardsub(self, job_id: str, token: str, job: Mapping[str, Any],
                       payload: Mapping[str, Any]) -> None:
        service = getattr(self._runtime, "hardsub", None)
        if service is None:
            return
        actor = JobActor(user_id=str(job.get("owner_id") or ""))
        stored = payload.get("video")
        try:
            detail = service.chain_after_subtitle(
                actor, int(payload["bangumi_id"]), float(payload["episode"]), int(payload["file"]),
                video=stored if isinstance(stored, Mapping) else {}, episode_kind=str(payload.get("episode_kind") or "tv"),
            )
        except Exception:
            detail = "画面文字翻译未能入队，可从播放器另行提交"
            LOG.warning("hardsub chain dispatch failed after subtitle completion", exc_info=True)
        try:
            self._jobs().execution.record_post_completion_step(
                job_id, token=token, key="hardsub", title="画面文字翻译", detail=detail)
        except Exception:
            LOG.warning("hardsub chain outcome could not be saved", exc_info=True)

    def _skip_remaining_stage(self, state: dict[str, Any]) -> None:
        for stage in state.get("stages") or []:
            if stage.get("status") == "pending":
                stage["status"] = "skipped"

    # ASR sub-pipeline ------------------------------------------------------

    def _run_asr(
        self, job_id: str, token: str, state: dict[str, Any], context: Any, config: AiSubsConfig,
        path: Path, track: Mapping[str, Any], duration: float, prompt_hint: str,
        cache_key: str, language: str,
        *,
        acoustic_intervals: Sequence[Mapping[str, Any]] = (),
        acoustic_authoritative: bool = False,
    ) -> tuple[list[AsrChunkResult], dict[str, Any]]:
        # 签名按「本次尝试的模型」计算: 多模型递补时各模型的分段缓存互不串用。
        signature = asr_signature(config.model, language, int(track.get("index") or -1),
                                  provider=config.provider)
        client = TranscriptionClient(
            config,
            opener=self._opener_factory() if self._opener_factory else None,
            checkpoint=context.checkpoint,
        )
        segment_seconds = int(config.segment_seconds)
        manifest = self._artifacts.load_manifest(cache_key)
        raw_prior = manifest.get("asr")
        prior: dict[str, Any] = raw_prior if isinstance(raw_prior, dict) else {}
        stored_chunks: list[dict[str, Any]] = []
        results: list[AsrChunkResult] = []
        cost_total = 0.0
        usage_total = 0.0
        if prior.get("signature") == signature:
            # 断点续传: 只恢复同签名(同模型/语言/音轨)的已完成分段, 不重复计费。
            # done=True 的缓存也可能是旧版本把空响应误判成无对白留下的, 因此
            # 这里只要签名一致就恢复内容; 缺失/未计费分段由 done_offsets 排除。
            raw = self._artifacts.read_stage(cache_key, ASR_RAW_NAME)
            if isinstance(raw, list):
                stored_chunks = _normalize_stored_chunks(
                    [item for item in raw if isinstance(item, dict)])
                results = [_chunk_from_stored(item) for item in stored_chunks]
            cost_total = float(prior.get("cost_usd") or 0.0)
            usage_total = float(prior.get("usage_seconds") or 0.0)
            state["cost_usd"] = round(cost_total, 6)
            state["usage_seconds"] = round(usage_total, 1)
        empty_retries: dict[float, int] = {}
        timing_retries: dict[float, int] = {}
        exhausted_offsets: set[float] = set()
        # 首段串行探针: 本次执行至少有一段正常成功后才开启多路并发,
        # 避免鉴权失败/配额耗尽/413 too_large 时同波次多段重复提取与扣费。
        probed_ok = False

        def _extract_and_transcribe_one(
            offset: float, length: float, abort_event: threading.Event,
        ) -> tuple[float, float, float, float, AsrChunkResult | None, BaseException | None]:
            if abort_event.is_set():
                return offset, length, 0.0, 0.0, None, None
            audio_file = self._artifacts.new_temp_audio(cache_key, int(offset))
            command = [
                self._ffmpeg_path(), "-nostdin", "-v", "error",
                "-ss", f"{offset:.3f}", "-t", f"{length:.3f}", "-i", str(path),
                "-map", f"0:{int(track['index'])}",
                "-af", _MAIN_ASR_AUDIO_FILTER,
                "-ac", "1", "-ar", "16000",
                "-c:a", "flac", "-compression_level", "1", "-y", str(audio_file),
            ]
            extract_started = self._clock()
            try:
                result_proc = MEDIA_STORAGE_GUARD.run_probe(command, path, timeout=max(120.0, length * 3))
            except Exception as error:
                _silent_unlink(audio_file)
                return offset, length, 0.0, 0.0, None, ValueError(f"音频提取失败：{error}")
            if result_proc.returncode != 0 or not audio_file.exists():
                detail = (result_proc.stderr or b"").decode("utf-8", "replace").strip()[:200]
                _silent_unlink(audio_file)
                return offset, length, 0.0, 0.0, None, ValueError(f"音频提取失败：{detail or 'ffmpeg 返回错误'}")
            extract_dt = self._clock() - extract_started
            if abort_event.is_set():
                _silent_unlink(audio_file)
                return offset, length, extract_dt, 0.0, None, None
            call_started = self._clock()
            try:
                context.checkpoint()
                chunk_result = client.transcribe(
                    audio_file, language=language, prompt=prompt_hint, filename=audio_file.name, offset=offset,
                )
                return offset, length, extract_dt, self._clock() - call_started, chunk_result, None
            except BaseException as error:
                if isinstance(error, (ExecutionCanceled, ExecutionLost)) or (
                    isinstance(error, TranscriptionError)
                    and error.kind in {"auth", "quota", "config", "too_large"}
                ):
                    abort_event.set()
                return offset, length, extract_dt, self._clock() - call_started, None, error
            finally:
                _silent_unlink(audio_file)

        while True:
            context.checkpoint()
            plan = chunk_plan(duration or 0.0, segment_seconds=segment_seconds, overlap_seconds=config.overlap_seconds)
            plan_index = {round(off, 2): idx + 1 for idx, (off, _ln) in enumerate(plan)}
            done_offsets = {
                float(item.get("offset") or 0)
                for item in stored_chunks
                if not (_stored_chunk_unbilled_empty(item) or _stored_chunk_bad_timing(item))
                or any(abs(float(item.get("offset") or 0) - value) < 0.5
                       for value in exhausted_offsets)
            }
            pending = [(offset, length) for offset, length in plan if not any(abs(offset - done) < 1.0 for done in done_offsets)]
            total = len(plan)
            if not pending:
                break
            done_count = total - len(pending)
            wave_limit = 1 if not probed_ok else max(1, _ASR_CHUNK_CONCURRENCY)
            wave = pending[:wave_limit]
            wave_nums = [plan_index.get(round(off, 2), done_count + 1) for off, _ in wave]
            wave_label = (
                f"第 {wave_nums[0]} / {total} 段"
                if len(wave) == 1
                else f"第 {wave_nums[0]}~{wave_nums[-1]} / {total} 段（并发 {len(wave)} 路）"
            )
            self._advance(job_id, token, state, "extract",
                          detail=f"{wave_label}音频 · 全片 {_minutes(duration)}")
            self._advance(job_id, token, state, "asr",
                          detail=f"{wave_label} · 本段 {_minutes(wave[0][1])} / 全片 {_minutes(duration)}",
                          percent=12 + int(40 * done_count / max(1, total)))

            wave_abort = threading.Event()
            if len(wave) == 1:
                wave_outcomes = [_extract_and_transcribe_one(wave[0][0], wave[0][1], wave_abort)]
            else:
                with ThreadPoolExecutor(max_workers=len(wave), thread_name_prefix="aisubs-asr") as pool:
                    futs = [pool.submit(_extract_and_transcribe_one, off, ln, wave_abort) for off, ln in wave]
                    wave_outcomes = [fut.result() for fut in futs]

            shrink_requested = False
            fatal_error: BaseException | None = None
            retry_sleep = 0.0
            for offset, length, extract_dt, elapsed, chunk_result, err in wave_outcomes:
                if extract_dt > 0:
                    self._update_rate("extract_seconds_per_audio_second", extract_dt / max(1.0, length))
                if err is not None:
                    if isinstance(err, TranscriptionError) and err.kind == "too_large" and segment_seconds > 90:
                        shrink_requested = True
                        probed_ok = False
                        continue
                    if fatal_error is None or isinstance(err, (ExecutionCanceled, ExecutionLost)):
                        fatal_error = err
                    continue
                if chunk_result is None:
                    # 同波次其他分段触发致命错误/取消后被 wave_abort 跳过, 未发起请求。
                    continue
                chunk_num = plan_index.get(round(offset, 2), done_count + 1)
                chunk_result.planned_duration = length
                if chunk_result.usage_seconds > 0 and elapsed > 0:
                    self._update_rate("asr_seconds_per_audio_second", elapsed / chunk_result.usage_seconds)
                # 每次真实请求都可能已计费(含被丢弃的坏结果); 先累计再决定是否重试。
                cost_total += chunk_result.cost_usd
                usage_total += chunk_result.usage_seconds
                state["cost_usd"] = round(cost_total, 6)
                state["usage_seconds"] = round(usage_total, 1)
                if chunk_result.empty and chunk_result.usage_seconds <= 0:
                    attempts = empty_retries.get(offset, 0)
                    if attempts < EMPTY_CHUNK_RETRIES:
                        empty_retries[offset] = attempts + 1
                        LOG.warning("aisubs empty transcript offset=%.3f length=%.1f retry=%s",
                                    offset, length, attempts + 1)
                        self._advance(job_id, token, state, "asr",
                                      detail=f"第 {chunk_num} / {total} 段返回空结果，正在重试"
                                             f"（{attempts + 1}/{EMPTY_CHUNK_RETRIES}）",
                                      percent=12 + int(40 * done_count / max(1, total)))
                        retry_sleep = max(retry_sleep, EMPTY_CHUNK_RETRY_DELAY_SECONDS * (attempts + 1))
                        continue
                    exhausted_offsets.add(offset)
                timing_problem = chunk_timing_problem(chunk_result)
                if timing_problem and repair_chunk_timing(chunk_result):
                    LOG.warning("aisubs repaired isolated compressed timing offset=%.3f", offset)
                    timing_problem = None
                if timing_problem:
                    attempts = timing_retries.get(offset, 0)
                    if attempts < TIMING_CHUNK_RETRIES:
                        timing_retries[offset] = attempts + 1
                        LOG.warning("aisubs bad chunk timing offset=%.3f retry=%s problem=%s",
                                    offset, attempts + 1, timing_problem)
                        self._artifacts.update_manifest(cache_key, asr={
                            "signature": signature, "done": False, "segment_seconds": segment_seconds,
                            "cost_usd": round(cost_total, 6), "usage_seconds": round(usage_total, 1)})
                        self._advance(job_id, token, state, "asr",
                                      detail=f"第 {chunk_num} / {total} 段时间戳异常，正在重试"
                                             f"（{attempts + 1}/{TIMING_CHUNK_RETRIES}）",
                                      percent=12 + int(40 * done_count / max(1, total)))
                        retry_sleep = max(retry_sleep, TIMING_CHUNK_RETRY_DELAY_SECONDS * (attempts + 1))
                        continue
                    exhausted_offsets.add(offset)
                if not (chunk_result.empty and chunk_result.usage_seconds <= 0) and not timing_problem:
                    probed_ok = True
                results = [item for item in results if abs(item.offset - offset) >= 0.5]
                stored_chunks = [
                    item for item in stored_chunks
                    if abs(float(item.get("offset") or 0) - offset) >= 0.5
                ]
                results.append(chunk_result)
                stored_chunks.append(_chunk_to_stored(chunk_result))
                results.sort(key=lambda item: item.offset)
                stored_chunks.sort(key=lambda item: float(item.get("offset") or 0.0))
                done_offsets.add(offset)
                done_count += 1
                remaining_audio = sum(
                    ln for off, ln in plan
                    if not any(abs(off - done) < 1.0 for done in done_offsets)
                )
                self._refresh_eta(state, remaining_audio_seconds=remaining_audio, remaining_cues=None)
                self._advance(job_id, token, state, "asr",
                              detail=f"第 {done_count} / {total} 段完成" + (f" · 已计费 ${cost_total:.4f}" if cost_total else ""),
                              percent=12 + int(40 * done_count / max(1, total)))
                # 每段完成即落盘: 重试从未完成段继续, 不重复计费。
                self._artifacts.write_stage(cache_key, ASR_RAW_NAME, stored_chunks)
                self._artifacts.update_manifest(cache_key, asr={
                    "signature": signature, "done": False, "segment_seconds": segment_seconds,
                    "cost_usd": round(cost_total, 6), "usage_seconds": round(usage_total, 1)})

            if fatal_error is not None:
                raise fatal_error
            if shrink_requested and segment_seconds > 90:
                segment_seconds = max(90, segment_seconds // 2)
                probed_ok = False
                LOG.warning("aisubs chunk too large, shrinking segment_seconds=%s", segment_seconds)
                continue
            if retry_sleep > 0:
                self._sleep(retry_sleep)
        plan_offsets = [item[0] for item in plan]
        bad_timing: list[tuple[AsrChunkResult, str]] = []
        for chunk in results:
            if not any(abs(chunk.offset - value) < 1.0 for value in plan_offsets):
                continue
            problem = chunk_timing_problem(chunk)
            if problem:
                bad_timing.append((chunk, problem))
        if bad_timing:
            labels = _chunk_labels([chunk for chunk, _problem in bad_timing], plan_offsets)
            raise TranscriptionError(
                f"{'、'.join(labels)}语音识别时间戳异常（{bad_timing[0][1]}）；"
                "为避免生成重叠或快速闪烁的字幕，本次任务已停止。其余分段已保留，"
                "可稍后重试；若持续出现，请联系管理员检查语音识别模型或服务。",
                kind="bad_timing",
            )
        unbilled_empty = [
            chunk for chunk in results
            if chunk.empty and chunk.usage_seconds <= 0
            and any(abs(chunk.offset - value) < 1.0 for value in plan_offsets)
        ]
        if unbilled_empty:
            labels = _chunk_labels(unbilled_empty, plan_offsets)
            if any(not chunk.empty for chunk in results):
                raise TranscriptionError(
                    f"{'、'.join(labels)}语音识别返回空结果且未计费；"
                    "为避免生成缺少该段落的字幕，本次任务已停止。其余分段结果已保留，"
                    "可稍后重试（不会重复计费）。",
                    kind="empty_transcript",
                )
            if duration > 60:
                # 正常静音也会按音频秒数计费; 整集空结果且零计费说明
                # provider 根本没有完成识别, 不能当成"无对白"结束。
                raise TranscriptionError(
                    "语音识别服务对全部分段返回空结果且未计费，可能服务异常；"
                    "本次任务已停止，请稍后重试。",
                    kind="empty_transcript",
                )
        # 清掉不属于当前分段计划的旧空/坏时间戳条目, 避免历史缓存永久被判为不完整。
        stored_chunks = [
            item for item in stored_chunks
            if not (_stored_chunk_unbilled_empty(item) or _stored_chunk_bad_timing(item))
            or any(abs(float(item.get("offset") or 0) - value) < 1.0 for value in plan_offsets)
        ]
        raw_checked = prior.get("rescued_gaps") if prior.get("signature") == signature else None
        already_checked = {
            int(value) for value in raw_checked if isinstance(value, (int, float))
        } if isinstance(raw_checked, list) else set()
        results, stored_chunks, cost_total, usage_total, already_checked, _rescued_count = self._rescue_song_gaps(
            job_id, token, state, context, config, client, path, track,
            duration, prompt_hint, cache_key, language, results, stored_chunks,
            already_checked_offsets=already_checked,
            cost_total=cost_total,
            usage_total=usage_total,
            acoustic_intervals=acoustic_intervals,
            acoustic_authoritative=acoustic_authoritative,
        )
        results, stored_chunks, cost_total, usage_total, already_checked, _quiet_rescued = self._rescue_quiet_speech_gaps(
            job_id, token, state, context, config, client, path, track,
            duration, prompt_hint, cache_key, language, results, stored_chunks,
            already_checked_offsets=already_checked,
            cost_total=cost_total,
            usage_total=usage_total,
            acoustic_intervals=acoustic_intervals,
        )
        self._artifacts.write_stage(cache_key, ASR_RAW_NAME, stored_chunks)
        self._artifacts.update_manifest(cache_key, asr={
            "done": True,
            "song_gaps_checked": True,
            "rescued_gaps": sorted(already_checked),
            "cost_usd": round(cost_total, 6),
            "usage_seconds": round(usage_total, 1),
        })
        return results, state

    def _probe_slice_mean_volume_db(self, path: Path, track_index: int, offset: float, length: float) -> float | None:
        """检测指定音频切片平均响度(dB); 失败或被桩跳过时返回 None(不阻断补捞)。"""
        command = [
            self._ffmpeg_path(), "-nostdin", "-v", "info",
            "-ss", f"{offset:.3f}", "-t", f"{length:.3f}", "-i", str(path),
            "-map", f"0:{int(track_index)}", "-af", "volumedetect", "-f", "null", "-",
        ]
        try:
            proc = MEDIA_STORAGE_GUARD.run_probe(command, path, timeout=max(45.0, length))
        except Exception:
            LOG.debug("aisubs volumedetect probe failed offset=%.1f", offset, exc_info=True)
            return None
        stderr = (proc.stderr or b"").decode("utf-8", "replace")
        match = _VOLUMEDETECT_MEAN_RE.search(stderr)
        if not match:
            return None
        try:
            return float(match.group(1))
        except ValueError:
            return None

    def _rescue_song_gaps(
        self,
        job_id: str,
        token: str,
        state: dict[str, Any],
        context: Any,
        config: AiSubsConfig,
        client: TranscriptionClient,
        path: Path,
        track: Mapping[str, Any],
        duration: float,
        prompt_hint: str,
        cache_key: str,
        language: str,
        results: list[AsrChunkResult],
        stored_chunks: list[dict[str, Any]],
        *,
        already_checked_offsets: set[int],
        cost_total: float,
        usage_total: float,
        acoustic_intervals: Sequence[Mapping[str, Any]] = (),
        acoustic_authoritative: bool = False,
    ) -> tuple[list[AsrChunkResult], list[dict[str, Any]], float, float, set[int], int]:
        """当完整番剧在歌曲区间出现零词/极少词空窗时, 单独截取人声滤波切片补捞歌词。

        设计约束:
        - 优先使用 Model v2 / 章节 / ASS 声学扫描结果精准定位被吞歌曲(支持剧场版全尺寸 ED 与插入曲;
          已确认无歌的剧集直接跳过, 不再盲捞浪费付费 STT 额度); 未扫集保留 55~145s 空窗兜底;
        - 孤立切片使用轻度人声带通+响度均衡并关闭说话人分离(diarize=False), 避免伴奏压过唱词
          或 diarization 误把歌曲当成背景音乐事件折叠;
        - 补捞为 best-effort: 任一环节失败不导致主任务失败, 且按 gap 起点幂等记录防重试重复计费。
        """
        checked = set(already_checked_offsets)
        if duration < 300.0 or not any(not chunk.empty for chunk in results):
            return results, stored_chunks, cost_total, usage_total, checked, 0
        merged_words, _ = merge_chunk_results(results, overlap_seconds=config.overlap_seconds)
        if acoustic_intervals:
            unaligned_intervals = [
                it for it in acoustic_intervals
                if not interval_has_aligned_lrc(it, total_duration=duration)
            ]
            gaps = find_acoustic_song_asr_gaps(merged_words, unaligned_intervals, duration) if unaligned_intervals else []
        elif acoustic_authoritative:
            gaps = []
        else:
            gaps = find_oped_asr_gaps(merged_words, duration)
        if not gaps:
            return results, stored_chunks, cost_total, usage_total, checked, 0
        rescued_count = 0
        temp_dir = self._artifacts.temp_dir(cache_key)
        temp_dir.mkdir(parents=True, exist_ok=True)
        for kind, gap_start, gap_end in gaps:
            gap_key = round(gap_start)
            if any(abs(gap_key - prev) <= 5 for prev in checked):
                continue
            context.checkpoint()
            gap_len = round(gap_end - gap_start, 3)
            if gap_len < 30.0:
                continue
            mean_db = self._probe_slice_mean_volume_db(path, int(track["index"]), gap_start, gap_len)
            if mean_db is not None and mean_db < _SONG_GAP_SILENCE_DB:
                LOG.info("aisubs song gap %s %.1f..%.1fs is silent (%.1f dB), skip rescue",
                         kind, gap_start, gap_end, mean_db)
                checked.add(gap_key)
                continue
            audio_file = temp_dir / f"song-{kind}-{gap_key:04d}.flac"
            command = [
                self._ffmpeg_path(), "-nostdin", "-v", "error",
                "-ss", f"{gap_start:.3f}", "-t", f"{gap_len:.3f}", "-i", str(path),
                "-map", f"0:{int(track['index'])}",
                "-af", "highpass=f=150,lowpass=f=6500,dynaudnorm=f=150:g=15",
                "-ac", "1", "-ar", "16000",
                "-c:a", "flac", "-compression_level", "5", "-y", str(audio_file),
            ]
            try:
                proc = MEDIA_STORAGE_GUARD.run_probe(command, path, timeout=max(90.0, gap_len * 2))
            except Exception as error:
                LOG.warning("aisubs song gap extract failed kind=%s offset=%.1f: %s", kind, gap_start, error)
                checked.add(gap_key)
                _silent_unlink(audio_file)
                continue
            if proc.returncode != 0 or not audio_file.exists():
                LOG.warning("aisubs song gap extract returned rc=%s kind=%s offset=%.1f",
                            proc.returncode, kind, gap_start)
                checked.add(gap_key)
                _silent_unlink(audio_file)
                continue
            self._advance(job_id, token, state, "asr",
                          detail=f"检测到 {kind.upper()} 区间未识别到歌词，正在补充识别（{_minutes(gap_len)}）",
                          percent=50)
            try:
                rescued = client.transcribe(
                    audio_file, language=language, prompt=prompt_hint,
                    filename=audio_file.name, offset=gap_start, diarize=False,
                )
            except (ExecutionCanceled, ExecutionLost):
                raise
            except Exception as error:
                LOG.warning("aisubs song gap rescue transcribe failed kind=%s offset=%.1f: %s",
                            kind, gap_start, error)
                checked.add(gap_key)
                continue
            finally:
                _silent_unlink(audio_file)
            cost_total += rescued.cost_usd
            usage_total += rescued.usage_seconds
            state["cost_usd"] = round(cost_total, 6)
            state["usage_seconds"] = round(usage_total, 1)
            checked.add(gap_key)
            rescued.planned_duration = gap_len
            if rescued.empty or chunk_timing_problem(rescued):
                LOG.info("aisubs song gap rescue returned empty/invalid timing kind=%s offset=%.1f",
                         kind, gap_start)
                continue
            song_speaker = f"song_{kind}"
            for word in rescued.words:
                if not word.speaker:
                    word.speaker = song_speaker
            results = [item for item in results if abs(item.offset - gap_start) >= 0.5]
            stored_chunks = [
                item for item in stored_chunks
                if abs(float(item.get("offset") or 0) - gap_start) >= 0.5
            ]
            results.append(rescued)
            stored_chunks.append(_chunk_to_stored(rescued))
            rescued_count += 1
            LOG.info("aisubs rescued %s gap %.1f..%.1fs: %d words",
                     kind, gap_start, gap_end, len(rescued.words))
        return results, stored_chunks, cost_total, usage_total, checked, rescued_count

    def _rescue_quiet_speech_gaps(
        self,
        job_id: str,
        token: str,
        state: dict[str, Any],
        context: Any,
        config: AiSubsConfig,
        client: TranscriptionClient,
        path: Path,
        track: Mapping[str, Any],
        duration: float,
        prompt_hint: str,
        cache_key: str,
        language: str,
        results: list[AsrChunkResult],
        stored_chunks: list[dict[str, Any]],
        *,
        already_checked_offsets: set[int],
        cost_total: float,
        usage_total: float,
        acoustic_intervals: Sequence[Mapping[str, Any]] = (),
    ) -> tuple[list[AsrChunkResult], list[dict[str, Any]], float, float, set[int], int]:
        """对正片中段 18~55s 且平均响度落在轻声区间(-48..-20 dB)的零词空窗做强增益补捞。

        用于拯救电视采访/耳语/画外远景对话等被主 ASR VAD 吞掉的轻声对白; best-effort 且按起点幂等。
        """
        checked = set(already_checked_offsets)
        if duration < 300.0 or not any(not chunk.empty for chunk in results):
            return results, stored_chunks, cost_total, usage_total, checked, 0
        merged_words, _ = merge_chunk_results(results, overlap_seconds=config.overlap_seconds)
        oped_spans = [(s, e) for _k, s, e in find_oped_asr_gaps(merged_words, duration)]
        acoustic_spans = [
            (float(it.get("start") or 0.0), float(it.get("end") or 0.0))
            for it in acoustic_intervals
            if isinstance(it, Mapping) and float(it.get("end") or 0.0) > float(it.get("start") or 0.0)
        ]
        gaps = find_quiet_speech_gaps(merged_words, duration, exclude_spans=[*oped_spans, *acoustic_spans])
        if not gaps:
            return results, stored_chunks, cost_total, usage_total, checked, 0
        rescued_count = 0
        temp_dir = self._artifacts.temp_dir(cache_key)
        temp_dir.mkdir(parents=True, exist_ok=True)
        for gap_start, gap_end in gaps:
            gap_key = round(gap_start)
            if any(abs(gap_key - prev) <= 5 for prev in checked):
                continue
            context.checkpoint()
            gap_len = round(gap_end - gap_start, 3)
            if gap_len < 15.0:
                continue
            mean_db = self._probe_slice_mean_volume_db(path, int(track["index"]), gap_start, gap_len)
            # 必须明确测得处于轻声可听窗口(-48..-20 dB)才补捞; 跳过真静音、大声纯BGM或探测不可用场景。
            if mean_db is None or mean_db < _QUIET_GAP_MIN_DB or mean_db > _QUIET_GAP_MAX_DB:
                checked.add(gap_key)
                continue
            audio_file = temp_dir / f"quiet-{gap_key:04d}.flac"
            command = [
                self._ffmpeg_path(), "-nostdin", "-v", "error",
                "-ss", f"{gap_start:.3f}", "-t", f"{gap_len:.3f}", "-i", str(path),
                "-map", f"0:{int(track['index'])}",
                "-af", "highpass=f=150,lowpass=f=6500,dynaudnorm=f=150:g=11:m=25",
                "-ac", "1", "-ar", "16000",
                "-c:a", "flac", "-compression_level", "5", "-y", str(audio_file),
            ]
            try:
                proc = MEDIA_STORAGE_GUARD.run_probe(command, path, timeout=max(60.0, gap_len * 2))
            except Exception as error:
                LOG.warning("aisubs quiet gap extract failed offset=%.1f: %s", gap_start, error)
                checked.add(gap_key)
                _silent_unlink(audio_file)
                continue
            if proc.returncode != 0 or not audio_file.exists():
                checked.add(gap_key)
                _silent_unlink(audio_file)
                continue
            self._advance(job_id, token, state, "asr",
                          detail=f"检测到轻声对白空窗，正在增益补捞（{_minutes(gap_len)}）",
                          percent=51)
            try:
                rescued = client.transcribe(
                    audio_file, language=language, prompt=prompt_hint,
                    filename=audio_file.name, offset=gap_start, diarize=False,
                )
            except (ExecutionCanceled, ExecutionLost):
                raise
            except Exception as error:
                LOG.warning("aisubs quiet gap rescue transcribe failed offset=%.1f: %s", gap_start, error)
                checked.add(gap_key)
                continue
            finally:
                _silent_unlink(audio_file)
            cost_total += rescued.cost_usd
            usage_total += rescued.usage_seconds
            state["cost_usd"] = round(cost_total, 6)
            state["usage_seconds"] = round(usage_total, 1)
            checked.add(gap_key)
            rescued.planned_duration = gap_len
            if rescued.empty or chunk_timing_problem(rescued):
                continue
            results = [item for item in results if abs(item.offset - gap_start) >= 0.5]
            stored_chunks = [
                item for item in stored_chunks
                if abs(float(item.get("offset") or 0) - gap_start) >= 0.5
            ]
            results.append(rescued)
            stored_chunks.append(_chunk_to_stored(rescued))
            rescued_count += 1
            LOG.info("aisubs rescued quiet speech gap %.1f..%.1fs (%.1f dB): %d words",
                     gap_start, gap_end, mean_db, len(rescued.words))
        return results, stored_chunks, cost_total, usage_total, checked, rescued_count

    # translation sub-pipeline ----------------------------------------------

    def _resolve_subject_id(self, video_payload: Mapping[str, Any] | None, bangumi_id: int) -> int:
        raw_item = (video_payload or {}).get("item") if isinstance(video_payload, Mapping) else None
        candidates: list[Mapping[str, Any]] = []
        if isinstance(raw_item, Mapping):
            candidates.append(raw_item)
        repo = getattr(self._runtime, "repository", None)
        if not candidates and bangumi_id > 0 and repo is not None and hasattr(repo, "load_status"):
            try:
                status_payload, _ts = repo.load_status()
                for item in (status_payload or {}).get("items") or []:
                    if isinstance(item, Mapping) and int(item.get("id") or 0) == int(bangumi_id):
                        candidates.append(item)
                        break
            except Exception:
                LOG.debug("aisubs status lookup for subject_id skipped", exc_info=True)
        for item in candidates:
            bgm = item.get("bangumi_tv")
            subject = bgm.get("subject") if isinstance(bgm, Mapping) else None
            for raw_id in (
                subject.get("id") if isinstance(subject, Mapping) else None,
                item.get("bangumi_subject_id"),
                item.get("subject_id"),
            ):
                try:
                    val = int(raw_id or 0)
                except (TypeError, ValueError):
                    val = 0
                if val > 0:
                    return val
        return 0

    def _load_official_cast(
        self,
        video_payload: Mapping[str, Any] | None,
        bangumi_id: int,
    ) -> list[dict[str, str]]:
        """从 Bangumi 官方角色表提取标准中日人名对照(best-effort, 失败返回空列表)。"""
        subject_id = self._resolve_subject_id(video_payload, bangumi_id)
        if subject_id <= 0:
            return []
        raw_chars: list[dict[str, Any]] = []
        try:
            if self._characters_fetcher is not None:
                fetched = self._characters_fetcher(subject_id)
                if isinstance(fetched, list):
                    raw_chars = [row for row in fetched if isinstance(row, dict)]
            else:
                metadata_svc = getattr(self._runtime, "metadata", None)
                if metadata_svc is not None and hasattr(metadata_svc, "characters"):
                    fetched = metadata_svc.characters(subject_id)
                    if isinstance(fetched, list):
                        raw_chars = [row for row in fetched if isinstance(row, dict)]
                else:
                    repo = getattr(self._runtime, "repository", None)
                    if repo is not None and hasattr(repo, "get_cache_entry"):
                        entry = repo.get_cache_entry("bangumi_characters", str(subject_id))
                        val = entry.get("value") if isinstance(entry, Mapping) else None
                        if isinstance(val, list):
                            raw_chars = [row for row in val if isinstance(row, dict)]
        except Exception:
            LOG.debug("aisubs official cast lookup skipped subject_id=%s", subject_id, exc_info=True)
            return []
        if not raw_chars:
            return []
        # 主角优先, 配角次之, 保留最多 35 位角色。
        def _rank(row: Mapping[str, Any]) -> tuple[int, int]:
            rel = str(row.get("relation") or "").strip().lower()
            if rel in {"主角", "main"}:
                return (0, 0)
            if rel in {"配角", "supporting"}:
                return (1, 0)
            return (2, 0)

        ordered = sorted(raw_chars, key=_rank)
        cast_entries: list[dict[str, str]] = []
        seen: set[str] = set()
        for row in ordered:
            ja = str(row.get("name") or "").strip()[:60]
            zh = str(row.get("name_cn") or "").strip()[:60]
            if not ja or not zh:
                continue
            key = re.sub(r"\s+", "", ja).lower()
            if not key or key in seen:
                continue
            seen.add(key)
            rel = str(row.get("relation") or "").strip()[:20]
            actors = row.get("actors")
            cv_name = ""
            if isinstance(actors, list) and actors and isinstance(actors[0], Mapping):
                cv_name = str(actors[0].get("name_cn") or actors[0].get("name") or "").strip()[:24]
            note_parts = [part for part in (rel, f"CV:{cv_name}" if cv_name else "") if part]
            cast_entry: dict[str, str] = {"ja": ja, "zh": zh}
            if note_parts:
                cast_entry["note"] = " · ".join(note_parts)[:80]
            cast_entries.append(cast_entry)
            if len(cast_entries) >= 35:
                break
        return cast_entries

    def _run_translation(
        self, job_id: str, token: str, state: dict[str, Any], context: Any,
        cues: list[dict[str, Any]], cache_key: str, title: str, *,
        total_duration: float | None = None,
        force_retranslate: bool = False,
        series_ref: SeriesEpisodeRef | None = None,
        series_memory: Mapping[str, Any] | None = None,
        official_cast: Sequence[Mapping[str, Any]] = (),
        acoustic_intervals: Sequence[Mapping[str, Any]] | None = None,
    ) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str], dict[str, Any], bool, dict[str, Any]]:
        model = self._model()
        stored_stage = self._artifacts.read_stage(cache_key, TRANSLATION_NAME)
        # 译文必须绑定当次 ASR 的 cue 文本: 只比对 cue id 时, 换音轨/换模型重识别
        # 后同形状的 id 会把旧译文粘到新文本上。
        fingerprint = _cues_fingerprint(cues)
        translations: dict[str, str] = {}
        layouts: dict[str, str] = {}
        roles: dict[str, str] = {}
        corrections: dict[str, str] = {}
        glossary: dict[str, Any] = {}
        if (not force_retranslate and isinstance(stored_stage, dict)
                and stored_stage.get("text_fingerprint") == fingerprint
                and not needs_glossary_refresh(cues, stored_stage)):
            raw_glossary = stored_stage.get("glossary")
            glossary = raw_glossary if isinstance(raw_glossary, dict) else {}
            raw_lines = stored_stage.get("lines")
            lines = raw_lines if isinstance(raw_lines, dict) else {}
            translations = {str(key): str(value) for key, value in lines.items() if str(value).strip()}
            # layout / role / ASR 原文纠错与译文同生命周期; 旧工件无该键 -> 空。
            raw_layouts = stored_stage.get("layouts")
            if isinstance(raw_layouts, dict):
                layouts = {str(key): str(value) for key, value in raw_layouts.items()
                           if str(value) in LAYOUT_VALUES}
            raw_roles = stored_stage.get("roles")
            if isinstance(raw_roles, dict):
                roles = {str(key): str(value) for key, value in raw_roles.items()
                         if str(value) in ROLE_VALUES}
            raw_corrections = stored_stage.get("corrections")
            if isinstance(raw_corrections, dict):
                corrections = {
                    str(key): str(value).strip()
                    for key, value in raw_corrections.items()
                    if str(value).strip()
                }
        pending = [cue for cue in cues if str(cue["id"]) not in translations]
        translated_fresh = bool(pending)
        if pending:
            prior_glossary = (
                series_memory.get("glossary")
                if isinstance(series_memory, Mapping) and isinstance(series_memory.get("glossary"), Mapping)
                else None
            )
            prior_summaries = (
                select_prior_summaries(series_memory, series_ref)
                if series_ref is not None and isinstance(series_memory, Mapping)
                else []
            )
            memory_hint = ""
            if prior_glossary and (prior_glossary.get("names") or prior_glossary.get("terms")):
                memory_hint = (
                    "（已载入跨季词汇表"
                    + (f"与 {len(prior_summaries)} 集前情" if prior_summaries else "")
                    + "）"
                )
            elif prior_summaries:
                memory_hint = f"（已载入 {len(prior_summaries)} 集前情总结）"
            self._advance(job_id, token, state, "context", detail=f"通读整集台词，统一人名、术语与 OP/ED 区间{memory_hint}")
            glossary = build_glossary(
                model, cues, title, sleep=self._sleep,
                prior_glossary=prior_glossary, prior_summaries=prior_summaries,
                official_cast=official_cast,
            )
            pre_roles = resolve_cue_roles(
                cues, total_duration=total_duration, glossary=glossary, llm_roles=roles,
                acoustic_intervals=acoustic_intervals,
            )
            if glossary.get("names") or glossary.get("terms") or glossary.get("style") or pre_roles:
                op_count = sum(1 for r in pre_roles.values() if r == "op")
                ed_count = sum(1 for r in pre_roles.values() if r == "ed")
                oped_note = f" · OP {op_count} / ED {ed_count} 句" if (op_count or ed_count) else ""
                prior_note = f" · 前情 {len(prior_summaries)} 集" if prior_summaries else ""
                self._advance(job_id, token, state, "context", status="success",
                              detail=f"人名 {len(glossary.get('names') or [])} · 术语 {len(glossary.get('terms') or [])}{prior_note}{oped_note}",
                              percent=64)
            else:
                # 降级而非失败: ASR 已计费, 无术语表只影响译名一致性。
                self._advance(job_id, token, state, "context", status="skipped",
                              detail="模型未返回有效术语表，按批次上下文直接翻译", percent=64)
            batch_size = max(8, int(self._config().translate_batch_size))
            batches = build_translation_batches(pending, batch_size)
            failures: list[str] = []
            last_error = ""
            empty_streak = 0
            translate_started = self._clock()
            cue_positions = {str(cue["id"]): index for index, cue in enumerate(cues)}
            done_cues = 0
            for index, batch in enumerate(batches, start=1):
                context.checkpoint()
                self._advance(job_id, token, state, "translate",
                              detail=f"第 {index} / {len(batches)} 批（{len(batch)} 条）",
                              percent=64 + int(24 * (index - 1) / max(1, len(batches))))
                first_position = cue_positions.get(str(batch[0]["id"]), 0)
                last_position = cue_positions.get(str(batch[-1]["id"]), first_position)
                previous = [
                    format_context_line(
                        cues[position],
                        text=str(corrections.get(str(cues[position]["id"])) or cues[position]["text"]),
                        zh=str(translations.get(str(cues[position]["id"])) or ""),
                    )
                    for position in range(max(0, first_position - 4), first_position)
                ]
                upcoming = [
                    format_context_line(cues[position])
                    for position in range(last_position + 1, min(len(cues), last_position + 4))
                ]
                batch_song_refs: list[dict[str, str]] = []
                if acoustic_intervals:
                    seen_titles: set[str] = set()
                    for interval in acoustic_intervals:
                        if not isinstance(interval, Mapping):
                            continue
                        lyr_ref = str(interval.get("lyrics_ref") or "").strip()
                        if not lyr_ref:
                            continue
                        i_s = float(interval.get("start") or 0.0) - 1.0
                        i_e = float(interval.get("end") or 0.0) + 1.0
                        if any(
                            i_s <= (float(c.get("start") or 0.0) + float(c.get("end") or c.get("start") or 0.0)) * 0.5 <= i_e
                            for c in batch
                        ):
                            stitle = str(interval.get("song_title") or "").strip()
                            dedupe_k = stitle or lyr_ref[:40]
                            if dedupe_k not in seen_titles:
                                seen_titles.add(dedupe_k)
                                batch_song_refs.append({
                                    "kind": str(interval.get("kind") or "lyric"),
                                    "title": stitle,
                                    "lyrics": lyr_ref,
                                })
                outcome: BatchOutcome = translate_batch(
                    model, batch, title=title, glossary=glossary,
                    previous_lines=previous, next_lines=upcoming, sleep=self._sleep,
                    roles=pre_roles, prior_summaries=prior_summaries,
                    song_references=batch_song_refs,
                )
                translations.update(outcome.lines)
                layouts.update(outcome.layouts)
                roles.update(outcome.roles)
                corrections.update(outcome.corrections)
                failures.extend(outcome.failures)
                if outcome.last_error:
                    last_error = outcome.last_error
                empty_streak = 0 if outcome.lines else empty_streak + 1
                self._artifacts.write_stage(cache_key, TRANSLATION_NAME, {
                    "cue_ids": [cue.get("id") for cue in cues], "text_fingerprint": fingerprint,
                    "glossary": glossary, "lines": translations, "layouts": layouts, "roles": roles,
                    "corrections": corrections, "failures": failures, "last_error": last_error})
                elapsed = self._clock() - translate_started
                done_cues += len(batch)
                self._update_rate("translate_seconds_per_cue", elapsed / max(1, done_cues))
                self._refresh_eta(state, remaining_audio_seconds=0.0,
                                  remaining_cues=max(0, len(pending) - done_cues))
                self._advance(job_id, token, state, "translate",
                              detail=f"第 {index} / {len(batches)} 批完成（累计 {len(translations)} 条）",
                              percent=64 + int(24 * index / max(1, len(batches))))
                if empty_streak >= 2 and not translations:
                    # 整批连续零产出说明模型侧系统性异常, 继续跑完 21 批只会
                    # 浪费时间和额度; 保留 ASR 工件并立即给出真实原因。
                    raise TranslationUnavailable(
                        f"小寻翻译失败过多（连续 {empty_streak} 批没有有效译文："
                        f"{_translate_failure_hint(last_error)}）；已停止；语音识别结果已保留，可稍后重试")
            state["translate_failures"] = len(failures)
            state["asr_corrections"] = len(corrections)
            self._advance(job_id, token, state, "translate", status="success",
                          detail=f"{len(translations)} 条译文"
                          + (f" · 纠错 {len(corrections)} 处" if corrections else "")
                          + (f" · {len(failures)} 条保留原文" if failures else ""),
                          percent=88)
            self._advance(job_id, token, state, "validate")
            failure_ratio = len(failures) / max(1, len(cues))
            if failure_ratio > 0.2:
                hint = f"：{_translate_failure_hint(last_error)}" if last_error else ""
                raise TranslationUnavailable(
                    f"小寻翻译失败过多（{len(failures)}/{len(cues)} 行）{hint}，已停止；"
                    "可稍后重试，已完成部分不会重复计费")
            self._advance(job_id, token, state, "validate", status="success",
                          detail=f"ID 绑定校验通过 · {len(translations)} 条有效译文", percent=90)
        else:
            self._advance(job_id, token, state, "context", status="skipped", detail="复用已有译文", percent=88)
            self._advance(job_id, token, state, "translate", status="skipped", detail="复用已有译文", percent=88)
            self._advance(job_id, token, state, "validate", status="success", detail="译文缓存校验通过", percent=90)
        resolved_roles = resolve_cue_roles(
            cues, total_duration=total_duration, glossary=glossary, llm_roles=roles, layouts=layouts,
            acoustic_intervals=acoustic_intervals,
        )
        return translations, layouts, resolved_roles, corrections, glossary, translated_fresh, state

    def _finalize_episode_memory(
        self,
        *,
        cues: list[dict[str, Any]],
        translations: Mapping[str, str],
        corrections: Mapping[str, str],
        roles: Mapping[str, str],
        glossary: Mapping[str, Any],
        series_ref: SeriesEpisodeRef,
        series_memory: Mapping[str, Any],
        cache_key: str,
        translated_fresh: bool,
    ) -> tuple[str, dict[str, Any]]:
        """生成并持久化本集简短总结与跨季度专有词汇表(严格 best-effort, 不影响字幕完成)。"""
        stored_stage = self._artifacts.read_stage(cache_key, TRANSLATION_NAME)
        episode_summary = ""
        consolidated_glossary: dict[str, Any] = dict(glossary) if isinstance(glossary, Mapping) else {}
        if translated_fresh:
            try:
                model = self._model()
                outcome = summarize_episode_and_glossary(
                    model, cues, translations,
                    ref=series_ref, glossary=glossary, series_memory=series_memory,
                    roles=roles, corrections=corrections,
                )
                episode_summary = str(outcome.get("summary") or "").strip()
                if isinstance(outcome.get("glossary"), dict):
                    consolidated_glossary = outcome["glossary"]
            except Exception:
                LOG.warning("aisubs finalize episode summary degraded", exc_info=True)
            # 写回 translation.json 缓存, 后续复用译文时不再重复请求模型生成总结。
            if isinstance(stored_stage, dict):
                updated_stage = dict(stored_stage)
                updated_stage["episode_summary"] = episode_summary
                updated_stage["glossary"] = consolidated_glossary
                try:
                    self._artifacts.write_stage(cache_key, TRANSLATION_NAME, updated_stage)
                except Exception:
                    LOG.debug("aisubs summary cache write failed", exc_info=True)
        elif isinstance(stored_stage, dict):
            episode_summary = str(stored_stage.get("episode_summary") or "").strip()

        saved_doc = self._series_memory.save_episode(
            series_ref,
            summary=episode_summary,
            glossary=consolidated_glossary,
        )
        raw_saved_glossary = saved_doc.get("glossary")
        saved_glossary: dict[str, Any] = (
            raw_saved_glossary if isinstance(raw_saved_glossary, dict) else consolidated_glossary
        )
        return episode_summary, saved_glossary

    def _model(self) -> Any:
        try:
            model = self._runtime.research.model()
        except Exception as error:
            raise TranslationUnavailable(f"小寻模型暂不可用：{error}") from error
        if model is None or not getattr(model, "available", True):
            raise TranslationUnavailable("小寻 AI 未配置，请管理员先在「智能追番」设置中配置模型")
        return model


_ASS_EVENT_LINE = re.compile(r"^Dialogue:", re.MULTILINE)


def _index_of(cues: list[dict[str, Any]], cue: Mapping[str, Any]) -> int:
    for index, item in enumerate(cues):
        if item.get("id") == cue.get("id"):
            return index
    return 0


def _chunk_to_stored(chunk: AsrChunkResult) -> dict[str, Any]:
    return {
        "offset": chunk.offset, "duration": chunk.duration, "language": chunk.language,
        "text": chunk.text, "usage_seconds": chunk.usage_seconds, "cost_usd": chunk.cost_usd,
        "planned_duration": chunk.planned_duration, "empty": chunk.empty,
        "timing_invalid": bool(chunk_timing_problem(chunk)),
        # sp=speaker(diarization 标签); 旧工件无该键 -> 重建为空串。
        "words": [{"s": w.start, "e": w.end, "t": w.text, **({"sp": w.speaker} if w.speaker else {})}
                  for w in chunk.words],
        "segments": [{"s": s.start, "e": s.end, "t": s.text} for s in chunk.segments],
    }


def _chunk_from_stored(item: Mapping[str, Any]) -> AsrChunkResult:
    # 旧工件是在脱敏逻辑上线前落盘的, 星号遮罩会原样存活在缓存里;
    # 载入即脱敏(与 API 响应解析同一规则), 缓存区段不再向字幕泄漏 `**`。
    return AsrChunkResult(
        offset=float(item.get("offset") or 0), duration=float(item.get("duration") or 0),
        language=str(item.get("language") or ""), text=str(item.get("text") or ""),
        words=[WordTiming(float(w.get("s") or 0), float(w.get("e") or 0),
                          unmask_asr_token(str(w.get("t") or "")),
                          str(w.get("sp") or ""))
               for w in (item.get("words") or []) if isinstance(w, dict)],
        segments=[SegmentTiming(float(s.get("s") or 0), float(s.get("e") or 0),
                                unmask_asr_token(str(s.get("t") or "")))
                  for s in (item.get("segments") or []) if isinstance(s, dict)],
        usage_seconds=float(item.get("usage_seconds") or 0), cost_usd=float(item.get("cost_usd") or 0),
        planned_duration=float(item.get("planned_duration") or item.get("duration") or 0),
    )


def _stored_chunk_empty(item: Mapping[str, Any]) -> bool:
    return not item.get("words") and not item.get("segments") and not str(item.get("text") or "").strip()


def _normalize_stored_chunks(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一 offset 只保留一条记录, 有内容的记录优先于旧空记录。"""
    by_offset: dict[float, dict[str, Any]] = {}
    for item in items:
        offset = round(float(item.get("offset") or 0), 3)
        current = by_offset.get(offset)
        if current is None or (_stored_chunk_empty(current) and not _stored_chunk_empty(item)):
            by_offset[offset] = item
    return sorted(by_offset.values(), key=lambda item: float(item.get("offset") or 0))


_ASR_NOT_CONFIGURED_MESSAGE = "请先填写 Base URL、模型与 API Key"


def _silence_wav() -> bytes:
    """1 秒 16k 单声道静音 WAV: 连接测试样本(不含对白, 只验证鉴权与通路)。"""
    import io
    import struct
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(struct.pack("<h", 0) * 16000)
    return buffer.getvalue()


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _stored_chunk_unbilled_empty(item: Mapping[str, Any]) -> bool:
    """空结果且未计费: 多半是 provider 偶发失败, 不能当作"无对白"复用。"""
    return _stored_chunk_empty(item) and float(item.get("usage_seconds") or 0) <= 0


def _stored_chunk_bad_timing(item: Mapping[str, Any]) -> bool:
    """从工件内容重新判定时间戳质量; 旧缓存没有 timing_invalid 字段也能被识别。"""
    return not _stored_chunk_empty(item) and chunk_timing_problem(_chunk_from_stored(item)) is not None


def _chunk_labels(chunks: list[AsrChunkResult], plan_offsets: list[float]) -> list[str]:
    labels: list[str] = []
    for chunk in chunks:
        index = next((position for position, value in enumerate(plan_offsets)
                      if abs(value - chunk.offset) < 1.0), None)
        labels.append(f"第 {index + 1} 段" if index is not None else f"{_minutes(chunk.offset)} 处")
    return labels


def _asr_cache_complete(chunks: list[AsrChunkResult], duration: float,
                        *, plan: list[tuple[float, float]] | None = None) -> bool:
    """判断缓存是否覆盖整条音轨; 旧版本留下的空分段必须重新识别。

    空结果但已计费视为真实静音(可复用); 空结果且未计费视为缺失。
    时间戳明显异常(压缩/超长)的分段也必须重新识别, 不能因为"有内容"
    就复用坏数据。
    旧工件的 provider duration 可能缺失或只含识别内容, 因此优先使用当前
    分段计划中同 offset 的长度来验证覆盖。
    """
    if not chunks:
        return False
    content = [chunk for chunk in chunks if not chunk.empty]
    if not content:
        # 整集无对白: 全部段都必须是"已计费的空结果"才算完成。
        return all(chunk.usage_seconds > 0 for chunk in chunks)
    if any(chunk.empty and chunk.usage_seconds <= 0 for chunk in chunks):
        return False
    if any(chunk_timing_problem(chunk) for chunk in content):
        return False
    if duration > 0:
        plan_lengths = {round(offset, 3): length for offset, length in (plan or [])}
        spans = sorted(
            (chunk.offset,
             chunk.offset + (chunk.planned_duration
                             or plan_lengths.get(round(chunk.offset, 3))
                             or chunk.duration))
            for chunk in chunks
        )
        if spans[0][0] > 1.0 or spans[-1][1] < duration - 2.0:
            return False
        covered_until = spans[0][1]
        for start, end in spans[1:]:
            if start > covered_until + 1.0:
                return False
            covered_until = max(covered_until, end)
    return True


def _silent_unlink(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _minutes(seconds: float) -> str:
    seconds = max(0.0, float(seconds or 0))
    return f"{int(seconds // 60)} 分 {int(seconds % 60)} 秒"


def _cues_fingerprint(cues: list[dict[str, Any]]) -> str:
    digest = hashlib.sha256()
    for cue in cues:
        digest.update(f"{cue.get('id')}\0{cue.get('text')}\n".encode())
    return digest.hexdigest()[:16]


def _parse_iso(value: Any) -> float:
    import datetime as dt

    try:
        return dt.datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return time.time()


def _translate_failure_hint(text: str) -> str:
    """把模型层的原始失败转成用户可理解的一句话, 保留可诊断信息。"""
    detail = str(text or "").strip()
    lowered = detail.lower()
    if not detail:
        return "模型未返回有效译文"
    if "empty" in lowered or "返回空" in detail or "未返回 json" in lowered:
        return "模型没有返回正文（可能被思考过程占满输出额度）"
    if "ai http 402" in lowered:
        return "小寻模型账户余额不足"
    if "ai http 401" in lowered or "ai http 403" in lowered:
        return "小寻模型鉴权失败"
    if "ai http 429" in lowered or "rate limit" in lowered:
        return "小寻模型被限流"
    return detail[:180]


def _friendly_error(error: BaseException, kind: str) -> str:
    text = str(error)
    if kind in ("auth", "quota", "rate_limit", "timeout", "network", "server", "too_large", "no_timestamps",
                "not_configured"):
        return text
    lowered = text.lower()
    if "ai http 401" in lowered or "ai http 403" in lowered:
        return "小寻模型鉴权失败（AI HTTP 401/403），请管理员检查智能追番设置"
    if "ai http 402" in lowered:
        return "小寻模型账户余额不足（AI HTTP 402）"
    if "ai http 429" in lowered or "rate limit" in lowered:
        return "小寻模型被限流（429），任务已保留进度，可稍后重试"
    if "permission" in lowered or "权限" in text:
        return text
    return f"{text}" if text else "AI 字幕任务失败，可重试（已完成阶段不会重复计费）"


def _now_iso() -> str:
    import datetime as dt

    return dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")
