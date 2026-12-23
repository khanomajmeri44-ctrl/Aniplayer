"""分层工件存储: 原始 ASR / 标准化字幕 / 译文 / 最终字幕 / 清单。

目录: <transcode-cache>/ai-subs/<cache_key 前 24 位>/。每个阶段原子落盘
(tmp+replace), manifest 记录签名与完成状态——单阶段失败重试时跳过已完成
的付费阶段(ASR 结果按 模型+语言+音轨+媒体指纹 幂等复用)。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

MANIFEST_NAME = "manifest.json"
ASR_RAW_NAME = "asr_raw.json"
CUES_NAME = "cues.json"
TRANSLATION_NAME = "translation.json"
MANIFEST_VERSION = 1


def asr_signature(model: str, language: str, track_index: int = -1, *, provider: str = "openrouter") -> str:
    # 音轨参与签名: 多音轨视频换轨重生成时不得复用另一条音轨的识别结果。
    # provider 参与: elevenlabs 与 openrouter 的词级结构/说话人能力不同。
    # openrouter 沿用 "asr-v2" 原串, 存量缓存不动; 其他 provider 用独立前缀。
    prefix = "asr-v2" if provider == "openrouter" else f"asr-v2-{provider}"
    return hashlib.sha256(f"{prefix}\0{model}\0{language}\0{int(track_index)}".encode()).hexdigest()[:16]


class ArtifactStore:
    def __init__(self, base_dir: Callable[[], Path], *, namespace: str = "ai-subs") -> None:
        self._base_dir = base_dir
        # namespace: hardsub 等相邻域复用同一存储布局但隔离目录(同名工件
        # 文件如 translation.json 不得与 aisubs 互相覆盖)。
        self._namespace = str(namespace or "ai-subs").strip("/") or "ai-subs"

    # ------------------------------------------------------------------ paths

    def base(self) -> Path:
        return self._base_dir()

    def directory(self, cache_key: str) -> Path:
        return self.base() / self._namespace / cache_key[:24]

    def manifest_path(self, cache_key: str) -> Path:
        return self.directory(cache_key) / MANIFEST_NAME

    def temp_dir(self, cache_key: str) -> Path:
        return self.directory(cache_key) / "tmp"

    # --------------------------------------------------------------- manifest

    def load_manifest(self, cache_key: str) -> dict[str, Any]:
        return self._read_json(self.manifest_path(cache_key)) or {}

    def save_manifest(self, cache_key: str, manifest: Mapping[str, Any]) -> None:
        directory = self.directory(cache_key)
        directory.mkdir(parents=True, exist_ok=True)
        self._write_json(self.manifest_path(cache_key), dict(manifest, version=MANIFEST_VERSION))

    def update_manifest(self, cache_key: str, **sections: Any) -> dict[str, Any]:
        manifest = self.load_manifest(cache_key)
        for key, value in sections.items():
            if isinstance(value, Mapping) and isinstance(manifest.get(key), dict):
                manifest[key] = {**manifest[key], **value}
            else:
                manifest[key] = value
        manifest["updated_at"] = _now_iso()
        self.save_manifest(cache_key, manifest)
        return manifest

    # ---------------------------------------------------------------- stages

    def read_stage(self, cache_key: str, name: str) -> Any:
        return self._read_json(self.directory(cache_key) / name)

    def write_stage(self, cache_key: str, name: str, value: Any) -> None:
        directory = self.directory(cache_key)
        directory.mkdir(parents=True, exist_ok=True)
        self._write_json(directory / name, value)

    def wipe(self, cache_key: str) -> None:
        directory = self.directory(cache_key)
        if directory.exists():
            shutil.rmtree(directory, ignore_errors=True)

    def cleanup_temp(self, cache_key: str) -> None:
        temp = self.temp_dir(cache_key)
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)

    def new_temp_audio(self, cache_key: str, index: int) -> Path:
        temp = self.temp_dir(cache_key)
        temp.mkdir(parents=True, exist_ok=True)
        return temp / f"chunk-{index:03d}.flac"

    # ------------------------------------------------------------------ utils

    def _read_json(self, path: Path) -> Any:
        try:
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, UnicodeError, ValueError):
            return None

    def _write_json(self, path: Path, value: Any) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        directory = path.parent
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except BaseException:
            with suppress(OSError):
                os.unlink(tmp_name)
            raise


def _now_iso() -> str:
    import datetime as dt

    return dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")
