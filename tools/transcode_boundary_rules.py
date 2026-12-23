"""Fixed transcode facades and sole lifecycle assembly ownership checks."""

from __future__ import annotations

import runpy
from pathlib import Path

_AST = runpy.run_path(str(Path(__file__).with_name("legacy_facade_checks.py")))
Facade = _AST["Facade"]
check = _AST["check"]


RULES = Facade(
    "transcode rule",
    {"_transcode_rules"},
    """
def transcode_profile_ladder(source_height: int | None = None) -> list[dict[str, Any]]:
    return _transcode_rules.transcode_profile_ladder(source_height)


def resolve_transcode_profile(
    profile_value: Any, source_height: int | None = None
) -> tuple[dict[str, Any] | None, str]:
    return _transcode_rules.resolve_transcode_profile(profile_value, source_height)


def profile_for_height(height: int | None) -> dict[str, Any] | None:
    return _transcode_rules.profile_for_height(height)


def transcode_multi_variant_tiers(source_height: int | None) -> list[dict[str, Any]]:
    return _transcode_rules.transcode_multi_variant_tiers(source_height)


def transcode_variant_prefix(
    target_height: int,
    profile: dict[str, Any] | None,
    profile_kind: str,
    multi_variant_tiers: list[dict[str, Any]],
) -> list[str]:
    return _transcode_rules.transcode_variant_prefix(
        target_height, profile, profile_kind, multi_variant_tiers
    )


def video_requires_compat_transcode(
    codec_name: Any, pixel_format: Any, audio_codec: Any = None
) -> bool:
    return _transcode_rules.video_requires_compat_transcode(codec_name, pixel_format, audio_codec)


def normalize_transcode_height(value: Any, source_height: int | None = None) -> int:
    return _transcode_rules.normalize_transcode_height(value, source_height)


def normalize_transcode_start(value: Any, duration: float | None = None) -> float:
    return _transcode_rules.normalize_transcode_start(value, duration)


def quantize_transcode_start(start_time: float, segment_seconds: int) -> float:
    return _transcode_rules.quantize_transcode_start(start_time, segment_seconds)


def safe_hls_name(name: str) -> str:
    return _transcode_rules.safe_hls_name(name)


TRANSCODE_PROFILES = _transcode_rules.TRANSCODE_PROFILES

TRANSCODE_PROFILE_ORDER = _transcode_rules.TRANSCODE_PROFILE_ORDER

TRANSCODE_ENCODE_POLICY_VERSION = _transcode_rules.TRANSCODE_ENCODE_POLICY_VERSION

INCOMPATIBLE_AUDIO_CODECS = _transcode_rules.INCOMPATIBLE_AUDIO_CODECS
""",
)


STORE = Facade(
    "transcode read",
    {"_transcode_store"},
    """
def read_transcode_playlist_state(playlist: Path, directory: Path) -> dict[str, Any]:
    return _transcode_store.read_transcode_playlist_state(playlist, directory)


TRANSCODE_REUSE_CATCHUP_LIMIT_SECONDS = _transcode_store.TRANSCODE_REUSE_CATCHUP_LIMIT_SECONDS

TRANSCODE_REUSE_COVER_MARGIN_SECONDS = _transcode_store.TRANSCODE_REUSE_COVER_MARGIN_SECONDS


def find_covering_transcode_session(
    transcode_dir: Path,
    *,
    path: Path,
    variant_for: Callable[[float], str],
    position: float,
    read_status: Callable[[str], dict[str, Any]],
    limit: int = 5000,
) -> dict[str, Any] | None:
    return _transcode_store.find_covering_transcode_session(
        transcode_dir,
        path=path,
        variant_for=variant_for,
        position=position,
        read_status=read_status,
        limit=limit,
    )


def transcode_paths(self, key: str) -> tuple[Path, Path, Path, Path]:
    return self.transcode_service.transcode_paths(key)


def transcode_pid_running(self, key: str, status: dict[str, Any]) -> bool:
    return self.transcode_service.transcode_pid_running(key, status)


def collect_active_transcode_keys_locked(self) -> set[str]:
    return self.transcode_service.active_keys()


def read_transcode_status(self, key: str) -> dict[str, Any]:
    return self.transcode_service.read_transcode_status(key)


def transcode_status_payload(self, key: str, client_id: Any = None) -> dict[str, Any]:
    return self.transcode_playback.transcode_status_payload(key, client_id)


def transcode_heartbeat_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
    return self.transcode_playback.transcode_heartbeat_payload(payload)
""",
)


WRITE = Facade(
    "transcode status write",
    {"_transcode_store"},
    """
def write_transcode_status(self, key, value):
    self.transcode_service.write_transcode_status(key, value)
""",
)


LIFECYCLE = Facade(
    "transcode lifecycle",
    {"_TranscodeService"},
    """
def _transcode_configuration(self) -> _TranscodeConfiguration:
    return _TranscodeConfiguration(
        transcode_dir=Path(self.settings.transcode_dir),
        static_dir=Path(self.settings.static_dir),
        ffmpeg_path=self.settings.ffmpeg_path,
        transcode_max_active=self.settings.transcode_max_active,
        transcode_segment_seconds=self.settings.transcode_segment_seconds,
        transcode_preset=self.settings.transcode_preset,
        transcode_threads=self.settings.transcode_threads,
        transcode_readrate=self.settings.transcode_readrate,
        transcode_multi_variant=self.settings.transcode_multi_variant,
    )


def _transcode_coordination_path(self) -> Path:
    return Path(self.settings.static_dir).parent / "transcode-lifecycle.lock"


def _build_transcode_service(self) -> None:
    execution = _RssFacadeExecution()
    self.transcode_service = _TranscodeService(
        configuration=self._transcode_configuration,
        inputs=_TranscodeInputs(
            video=self.playback_sources.video_payload,
            metadata=self.media_probe.video_metadata,
            duration=self.media_probe.video_duration_seconds,
            resolve_subtitle=self.subtitles.resolve_subtitle_for_transcode,
            subtitle_streams=self.embedded_media.embedded_subtitle_streams,
            font_bundle=self.embedded_media.ensure_subtitle_font_bundle,
            versioned_video=self.playback_sources.video_payload_for_version,
            selected_video_subtitle=self.subtitles.resolve_subtitle_for_selected_video,
        ),
        execution=execution,
        coordination_path=self._transcode_coordination_path,
    )
    self.transcode_playback = _TranscodePlaybackService(self.transcode_service, execution=execution)
    self.transcode_sessions = self.transcode_service.sessions


def touch_transcode_activity(self, key: str) -> None:
    self.transcode_playback.touch_transcode_activity(key)


def stop_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
    return self.transcode_playback.stop_transcode_payload(payload)


def start_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
    return self.transcode_playback.start_transcode_payload(payload)
""",
)

FACADES = (RULES, STORE, WRITE, LIFECYCLE)
TRANSCODE_READ_METHODS = STORE.methods
TRANSCODE_READ_EXPORTS = STORE.exports


def transcode_rules_ownership_violations(root: Path) -> list[str]:
    return check(root, RULES)


def transcode_store_ownership_violations(root: Path) -> list[str]:
    return check(root, STORE)


def transcode_write_ownership_violations(root: Path) -> list[str]:
    return check(root, WRITE)


def transcode_lifecycle_ownership_violations(root: Path) -> list[str]:
    return check(root, LIFECYCLE)
