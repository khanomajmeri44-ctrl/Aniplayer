from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _int_env(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _float_env(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


@dataclass(slots=True)
class AppConfig:
    root_dir: Path
    legacy_module: Path
    state_db: Path
    frontend_dist: Path
    upload_dir: Path
    app_releases_dir: Path
    host: str
    port: int
    worker_poll_seconds: float
    worker_concurrency: int
    public_https: bool
    require_worker: bool = False
    max_body_bytes: int = 64 * 1024 * 1024
    transcode_idle_seconds: float = 45.0
    transcode_reaper_seconds: float = 5.0
    transcode_startup_grace_seconds: float = 45.0
    transcode_multi_variant: bool = False
    transcode_cache_max_bytes: int = 20 * 1024**3
    transcode_cache_max_age_seconds: float = 14 * 24 * 60 * 60
    transcode_cache_cleanup_seconds: float = 10 * 60
    transcode_failed_cache_grace_seconds: float = 60 * 60

    @classmethod
    def from_env(cls) -> AppConfig:
        root = Path(os.getenv("AB_MONITOR_ROOT", "/opt/ab-bangumi-monitor")).resolve()
        return cls(
            root_dir=root,
            legacy_module=Path(os.getenv("AB_MONITOR_LEGACY_MODULE", str(root / "ab_bangumi_monitor.py"))).resolve(),
            state_db=Path(os.getenv("AB_MONITOR_STATE_DB", str(root / "state.db"))).resolve(),
            frontend_dist=Path(os.getenv("AB_MONITOR_FRONTEND", str(root / "frontend-dist"))).resolve(),
            upload_dir=Path(os.getenv("AB_MONITOR_UPLOAD_DIR", str(root / "uploads"))).resolve(),
            app_releases_dir=Path(os.getenv("AB_MONITOR_APP_RELEASES", str(root / "app-releases"))).resolve(),
            host=os.getenv("AB_MONITOR_HOST", "0.0.0.0"),
            port=_int_env("AB_MONITOR_PORT", 7894, 1, 65535),
            worker_poll_seconds=_float_env("AB_MONITOR_WORKER_POLL", 1.0, 0.25, 10.0),
            worker_concurrency=_int_env("AB_MONITOR_WORKER_CONCURRENCY", 2, 1, 8),
            public_https=os.getenv("AB_MONITOR_PUBLIC_HTTPS", "0").lower() in {"1", "true", "yes", "on"},
            require_worker=os.getenv("AB_MONITOR_REQUIRE_WORKER", "1").lower() in {"1", "true", "yes", "on"},
            # 本地换源一次性上传整集视频: 端点流式落盘内存安全, 需放宽到剧集尺寸;
            # 默认仍 64MB, 上限允许显式调到 8GB。
            max_body_bytes=_int_env("AB_MONITOR_MAX_BODY_MB", 64, 1, 8192) * 1024 * 1024,
            transcode_idle_seconds=_float_env("AB_MONITOR_TRANSCODE_IDLE_SECONDS", 45.0, 15.0, 600.0),
            transcode_reaper_seconds=_float_env("AB_MONITOR_TRANSCODE_REAPER_SECONDS", 5.0, 1.0, 60.0),
            transcode_startup_grace_seconds=_float_env(
                "AB_MONITOR_TRANSCODE_STARTUP_GRACE_SECONDS",
                45.0,
                0.0,
                120.0,
            ),
            transcode_multi_variant=os.getenv("AB_MONITOR_TRANSCODE_MULTI_VARIANT", "0").lower()
            in {"1", "true", "yes", "on"},
            transcode_cache_max_bytes=_int_env(
                "AB_MONITOR_TRANSCODE_CACHE_MAX_GIB",
                20,
                2,
                200,
            )
            * 1024**3,
            transcode_cache_max_age_seconds=_float_env(
                "AB_MONITOR_TRANSCODE_CACHE_MAX_AGE_HOURS",
                14 * 24,
                1,
                24 * 365,
            )
            * 60
            * 60,
            transcode_cache_cleanup_seconds=_float_env(
                "AB_MONITOR_TRANSCODE_CACHE_CLEANUP_SECONDS",
                10 * 60,
                60,
                24 * 60 * 60,
            ),
            transcode_failed_cache_grace_seconds=_float_env(
                "AB_MONITOR_TRANSCODE_FAILED_CACHE_GRACE_SECONDS",
                60 * 60,
                60,
                7 * 24 * 60 * 60,
            ),
        )

    def ensure_directories(self) -> None:
        self.state_db.parent.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
