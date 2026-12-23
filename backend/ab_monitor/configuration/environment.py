from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, overload


class EnvironmentRead(Protocol):
    @overload
    def get(self, name: str, default: str) -> str: ...
    @overload
    def get(self, name: str, default: None = None) -> str | None: ...


class SystemEnvironment:
    @overload
    def get(self, name: str, default: str) -> str: ...
    @overload
    def get(self, name: str, default: None = None) -> str | None: ...
    def get(self, name: str, default: str | None = None) -> str | None:
        return os.getenv(name, default)


def env_int(
    name: str,
    default: int,
    min_value: int | None = None,
    max_value: int | None = None,
    *,
    environment: EnvironmentRead | None = None,
) -> int:
    environment = environment if environment is not None else SystemEnvironment()
    raw = environment.get(name)
    try:
        value = int(str(raw).strip()) if raw not in (None, "") else int(default)
    except (TypeError, ValueError):
        value = int(default)
    if min_value is not None:
        value = max(min_value, value)
    if max_value is not None:
        value = min(max_value, value)
    return value


def env_float(
    name: str,
    default: float,
    min_value: float | None = None,
    max_value: float | None = None,
    *,
    environment: EnvironmentRead | None = None,
) -> float:
    environment = environment if environment is not None else SystemEnvironment()
    raw = environment.get(name)
    try:
        value = float(str(raw).strip()) if raw not in (None, "") else float(default)
    except (TypeError, ValueError):
        value = float(default)
    if min_value is not None:
        value = max(min_value, value)
    if max_value is not None:
        value = min(max_value, value)
    return value


@dataclass
class Settings:
    host: str
    port: int
    downloads_host: Path
    cache_path: Path
    status_cache_path: Path
    overrides_path: Path
    auth_path: Path
    app_settings_path: Path
    static_dir: Path
    transcode_dir: Path
    ffmpeg_path: str
    ffprobe_path: str
    transcode_segment_seconds: int
    transcode_threads: int
    transcode_max_active: int
    transcode_readrate: float
    transcode_preset: str
    transcode_multi_variant: bool
    qb_url: str
    qb_username: str
    qb_password: str
    downloader_path: str
    bgm_api: str
    outbound_proxy: str | None
    ai_proxy: str | None
    path_aliases: dict[str, str]
    cache_ttl_seconds: int
    refresh_interval_seconds: int
    bgm_timeout_seconds: int
    bgm_retries: int
    bgm_retry_delay_seconds: float
    fetch_subject_detail: bool
    fetch_episode_detail: bool
    upload_max_bytes: int

    @classmethod
    def from_env(cls, *, environment: EnvironmentRead | None = None) -> Settings:
        environment = environment if environment is not None else SystemEnvironment()
        default_aliases: dict[str, str] = {}
        try:
            env_aliases = json.loads(environment.get("AB_MONITOR_PATH_ALIASES", "{}") or "{}")
            if isinstance(env_aliases, dict):
                default_aliases.update({str(k): str(v) for k, v in env_aliases.items()})
        except Exception:
            pass
        return cls(
            host=environment.get("AB_MONITOR_HOST", "0.0.0.0"),
            port=env_int("AB_MONITOR_PORT", 7894, 1, 65535, environment=environment),
            downloads_host=Path(environment.get("AB_MONITOR_DOWNLOADS_HOST", "/media")),
            cache_path=Path(environment.get("AB_MONITOR_CACHE", "/opt/ab-bangumi-monitor/cache.json")),
            status_cache_path=Path(
                environment.get("AB_MONITOR_STATUS_CACHE", "/opt/ab-bangumi-monitor/status-cache.json")
            ),
            overrides_path=Path(environment.get("AB_MONITOR_OVERRIDES", "/opt/ab-bangumi-monitor/overrides.json")),
            auth_path=Path(environment.get("AB_MONITOR_AUTH", "/opt/ab-bangumi-monitor/auth.json")),
            app_settings_path=Path(
                environment.get("AB_MONITOR_APP_SETTINGS", "/opt/ab-bangumi-monitor/app-settings.json")
            ),
            static_dir=Path(environment.get("AB_MONITOR_STATIC", "/opt/ab-bangumi-monitor/static")),
            transcode_dir=Path(environment.get("AB_MONITOR_TRANSCODE_DIR", "/opt/ab-bangumi-monitor/transcode-cache")),
            ffmpeg_path=environment.get("AB_MONITOR_FFMPEG", "ffmpeg"),
            ffprobe_path=environment.get("AB_MONITOR_FFPROBE", "ffprobe"),
            transcode_segment_seconds=env_int(
                "AB_MONITOR_TRANSCODE_SEGMENT_SECONDS", 2, 2, 12, environment=environment
            ),
            transcode_threads=env_int("AB_MONITOR_TRANSCODE_THREADS", 2, 1, 4, environment=environment),
            transcode_max_active=env_int("AB_MONITOR_TRANSCODE_MAX_ACTIVE", 2, 1, 6, environment=environment),
            transcode_readrate=env_float("AB_MONITOR_TRANSCODE_READRATE", 0.0, 0.0, 8.0, environment=environment),
            transcode_multi_variant=environment.get("AB_MONITOR_TRANSCODE_MULTI_VARIANT", "0").lower()
            in {"1", "true", "yes", "on"},
            transcode_preset=str(environment.get("AB_MONITOR_TRANSCODE_PRESET", "superfast")).strip().lower()
            if str(environment.get("AB_MONITOR_TRANSCODE_PRESET", "superfast")).strip().lower()
            in {"ultrafast", "superfast", "veryfast", "faster", "fast", "medium"}
            else "superfast",
            qb_url=environment.get("AB_MONITOR_QB_URL", "http://127.0.0.1:8080").rstrip("/"),
            qb_username=environment.get("AB_MONITOR_QB_USERNAME", ""),
            qb_password=environment.get("AB_MONITOR_QB_PASSWORD", ""),
            downloader_path=environment.get("AB_MONITOR_DOWNLOADER_PATH", ""),
            bgm_api=environment.get("AB_MONITOR_BGM_API", "https://api.bgm.tv").rstrip("/"),
            outbound_proxy=None,
            ai_proxy=None,
            path_aliases=default_aliases,
            cache_ttl_seconds=env_int("AB_MONITOR_CACHE_TTL", 21600, 30, 7 * 24 * 60 * 60, environment=environment),
            refresh_interval_seconds=env_int("AB_MONITOR_REFRESH_INTERVAL", 120, 10, 3600, environment=environment),
            bgm_timeout_seconds=env_int("AB_MONITOR_BGM_TIMEOUT", 12, 3, 120, environment=environment),
            bgm_retries=env_int("AB_MONITOR_BGM_RETRIES", 3, 1, 8, environment=environment),
            bgm_retry_delay_seconds=env_float("AB_MONITOR_BGM_RETRY_DELAY", 1.2, 0.1, 10.0, environment=environment),
            fetch_subject_detail=environment.get("AB_MONITOR_FETCH_SUBJECT_DETAIL", "0") in {"1", "true", "yes"},
            # Episode details drive air dates, season display numbering and
            # missing-episode detection; deployments that need to suppress
            # external Bangumi calls can still set this to 0 explicitly.
            fetch_episode_detail=environment.get("AB_MONITOR_FETCH_EPISODE_DETAIL", "1") in {"1", "true", "yes"},
            upload_max_bytes=env_int(
                "AB_MONITOR_UPLOAD_MAX_BYTES",
                32 * 1024 * 1024 * 1024,
                1024 * 1024,
                256 * 1024 * 1024 * 1024,
                environment=environment,
            ),
        )
