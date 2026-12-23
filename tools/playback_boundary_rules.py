"""Forwarding contracts for playback, fonts and subtitles. Parsed as data only."""

from __future__ import annotations

import runpy
from pathlib import Path

_AST = runpy.run_path(str(Path(__file__).with_name("legacy_facade_checks.py")))
Facade = _AST["Facade"]
check = _AST["check"]


PLAYBACK = Facade(
    "playback",
    {"_MediaProbeService", "_PlaybackSourcesService", "_playback_rules"},
    """
def video_candidates_for_item(self, item, episode, episode_kind="tv"):
    return self.playback_sources.video_candidates_for_item(item, episode, episode_kind)


def ensure_media_file_path(self, target):
    return self.playback_sources.ensure_media_file_path(target)


def video_payload(self, bangumi_id, episode, file_index=0, episode_kind="tv"):
    return self.playback_sources.video_payload(bangumi_id, episode, file_index, episode_kind)


def video_metadata(self, path):
    return self.media_probe.video_metadata(path)


def video_duration_seconds(self, path):
    return self.media_probe.video_duration_seconds(path)


def video_cache_key(path, variant=None):
    return _playback_rules.video_cache_key(path, variant)


def quality_label(height):
    return _playback_rules.quality_label(height)


def infer_video_height_from_name(name):
    return _playback_rules.infer_video_height_from_name(name)


def video_quality_options(source_height):
    return _playback_rules.video_quality_options(source_height)


def is_video(path):
    return _playback_rules.is_video(path)
""",
)


FONT = Facade(
    "font",
    {"_FontCatalogService", "_font_rules"},
    """
def subtitle_font_catalog_stamp(fonts_dir: Path) -> str:
    return _font_rules.subtitle_font_catalog_stamp(fonts_dir)


def safe_font_upload_name(filename: str) -> str:
    return _font_rules.safe_font_upload_name(filename)


def safe_font_archive_name(filename: str) -> str:
    return _font_rules.safe_font_archive_name(filename)


def unique_font_target(settings: Settings, filename: str) -> Path:
    return _font_rules.unique_font_target(settings, filename)


def font_target(settings: Settings, filename: str) -> Path:
    return _font_rules.font_target(settings, filename)


def subtitle_font_entries(self) -> list[dict[str, Any]]:
    return self.font_catalog.subtitle_font_entries()


def system_font_roots(self) -> list[Path]:
    return self.font_catalog.system_font_roots()


def system_subtitle_font_entries(self) -> list[dict[str, Any]]:
    return self.font_catalog.system_subtitle_font_entries()


def resolve_system_font_path(self, font_id: str) -> Path:
    return self.font_catalog.resolve_system_font_path(font_id)


def _read_font_upload(self, content_length: int, max_size: int, stream: Any) -> bytes:
    return self.font_catalog._read_font_upload(content_length, max_size, stream)


def _write_uploaded_font(
    self, filename: str, data: bytes, conflict: str, result: dict[str, Any]
) -> Path | None:
    return self.font_catalog._write_uploaded_font(filename, data, conflict, result)


def upload_subtitle_font_payload(
    self, filename: str, content_length: int, stream: Any, conflict: str = "error"
) -> dict[str, Any]:
    return self.font_catalog.upload_subtitle_font_payload(
        filename, content_length, stream, conflict
    )


FONT_EXTENSIONS = _font_rules.FONT_EXTENSIONS

FONT_ARCHIVE_EXTENSIONS = _font_rules.FONT_ARCHIVE_EXTENSIONS

SYSTEM_FONT_DIRS = _font_rules.SYSTEM_FONT_DIRS

FontConflictError = _font_rules.FontConflictError
""",
)


SUBTITLE_RULES = Facade(
    "subtitle rule",
    {"_subtitle_rules"},
    """
def ffmpeg_filter_path(value: Path) -> str:
    return _subtitle_rules.ffmpeg_filter_path(value)


def ffmpeg_text_subtitle_filter(
    subtitle_path: Path,
    fonts_dir: Path,
    codec: Any,
    source_width: int | None = None,
    source_height: int | None = None,
    stream_ordinal: int | None = None,
) -> str:
    return _subtitle_rules.ffmpeg_text_subtitle_filter(
        subtitle_path, fonts_dir, codec, source_width, source_height, stream_ordinal
    )


def ffmpeg_subtitle_timeline_chain(
    subtitle_filter: str, video_filter: str, source_start: float = 0.0
) -> str:
    return _subtitle_rules.ffmpeg_subtitle_timeline_chain(
        subtitle_filter, video_filter, source_start
    )


def subtitle_vtt_is_usable(value: Any) -> bool:
    return _subtitle_rules.subtitle_vtt_is_usable(value)


def safe_subtitle_upload_name(video_path: Path, filename: str) -> str:
    return _subtitle_rules.safe_subtitle_upload_name(video_path, filename)


def parse_subtitle_time(value: str) -> float | None:
    return _subtitle_rules.parse_subtitle_time(value)


def format_vtt_time(seconds: float) -> str:
    return _subtitle_rules.format_vtt_time(seconds)


def subtitle_vtt_settings(
    line: float | None = None,
    position: float | None = None,
    align: str | None = None,
    size: float | None = None,
    color: str | None = None,
    font: str | None = None,
    bold: bool | None = None,
    italic: bool | None = None,
    region: str | None = None,
    writing: str | None = None,
) -> str:
    return _subtitle_rules.subtitle_vtt_settings(
        line, position, align, size, color, font, bold, italic, region, writing
    )


def adjust_vtt_for_player(
    body: str, offset: float = 0, line: float | None = None, size: float | None = None
) -> str:
    return _subtitle_rules.adjust_vtt_for_player(body, offset, line, size)


def subtitle_player_timeline_offset(user_offset: float, source_start: float) -> float:
    return _subtitle_rules.subtitle_player_timeline_offset(user_offset, source_start)


def ass_alignment_settings(value: Any) -> dict[str, Any]:
    return _subtitle_rules.ass_alignment_settings(value)


def ass_inline_alignment(value: str) -> int | None:
    return _subtitle_rules.ass_inline_alignment(value)


def ass_font_is_vertical(value: Any) -> bool:
    return _subtitle_rules.ass_font_is_vertical(value)


def ass_inline_writing_mode(value: str) -> str | None:
    return _subtitle_rules.ass_inline_writing_mode(value)


def ass_color_to_css(value: Any) -> str | None:
    return _subtitle_rules.ass_color_to_css(value)


def ass_bool(value: Any) -> bool | None:
    return _subtitle_rules.ass_bool(value)


def ass_style_settings(style: dict[str, Any], play_res_y: float | None = None) -> dict[str, Any]:
    return _subtitle_rules.ass_style_settings(style, play_res_y)


def ass_inline_style_settings(
    value: str, play_res_x: float | None = None, play_res_y: float | None = None
) -> dict[str, Any]:
    return _subtitle_rules.ass_inline_style_settings(value, play_res_x, play_res_y)


def clean_ass_text(value: str) -> str:
    return _subtitle_rules.clean_ass_text(value)


def read_subtitle_text(path: Path) -> str:
    return _subtitle_rules.read_subtitle_text(path)


def srt_to_vtt(text: str) -> str:
    return _subtitle_rules.srt_to_vtt(text)


def sbv_to_vtt(text: str) -> str:
    return _subtitle_rules.sbv_to_vtt(text)


def microdvd_to_vtt(text: str, fps: float = 23.976) -> str:
    return _subtitle_rules.microdvd_to_vtt(text, fps)


def mpl2_to_vtt(text: str) -> str:
    return _subtitle_rules.mpl2_to_vtt(text)


def lrc_to_vtt(text: str) -> str:
    return _subtitle_rules.lrc_to_vtt(text)


def sami_to_vtt(text: str) -> str:
    return _subtitle_rules.sami_to_vtt(text)


def ttml_to_vtt(text: str) -> str:
    return _subtitle_rules.ttml_to_vtt(text)


def ass_to_vtt(text: str) -> str:
    return _subtitle_rules.ass_to_vtt(text)


def subtitle_file_to_vtt(path: Path) -> str:
    return _subtitle_rules.subtitle_file_to_vtt(path)


def extract_subtitle_archive(data: bytes, fallback_name: str) -> tuple[str, bytes]:
    return _subtitle_rules.extract_subtitle_archive(data, fallback_name)


def subtitle_public_id(path):
    return _subtitle_rules.subtitle_public_id(path)
""",
)


EMBEDDED = Facade(
    "embedded",
    {"_EmbeddedMediaService", "_embedded_rules"},
    """
def embedded_subtitle_assets(self, path):
    return self.embedded_media.embedded_subtitle_assets(path)


def embedded_subtitle_streams(self, path):
    return self.embedded_media.embedded_subtitle_streams(path)


def embedded_font_attachments(self, path):
    return self.embedded_media.embedded_font_attachments(path)


def ensure_subtitle_font_bundle(self, video_path):
    return self.embedded_media.ensure_subtitle_font_bundle(video_path)


def subtitle_extraction_lock(self, key):
    return self.embedded_media.subtitle_extraction_lock(key)


def subtitle_render_mode_for_codec(codec):
    return _embedded_rules.subtitle_render_mode_for_codec(codec)


def subtitle_stream_public_id(video_path, stream_index):
    return _embedded_rules.subtitle_stream_public_id(video_path, stream_index)


def subtitle_language_label(name):
    return _embedded_rules.subtitle_language_label(name)


def subtitle_track_role(value):
    return _embedded_rules.subtitle_track_role(value)


def is_image_subtitle_codec(codec):
    return _embedded_rules.is_image_subtitle_codec(codec)


FONT_ATTACHMENT_CODECS = _embedded_rules.FONT_ATTACHMENT_CODECS

HIGH_FIDELITY_TEXT_SUBTITLE_CODECS = _embedded_rules.HIGH_FIDELITY_TEXT_SUBTITLE_CODECS

IMAGE_SUBTITLE_CODECS = _embedded_rules.IMAGE_SUBTITLE_CODECS

INVALID_SUBTITLE_CODECS = _embedded_rules.INVALID_SUBTITLE_CODECS

MAX_EMBEDDED_FONT_BYTES = _embedded_rules.MAX_EMBEDDED_FONT_BYTES

MAX_EMBEDDED_FONT_COUNT = _embedded_rules.MAX_EMBEDDED_FONT_COUNT

MAX_EMBEDDED_FONT_TOTAL_BYTES = _embedded_rules.MAX_EMBEDDED_FONT_TOTAL_BYTES
""",
)


SUBTITLES = Facade(
    "subtitle service",
    {"_SubtitleService"},
    """
def embedded_subtitle_vtt(self, video_path, stream):
    return self.subtitles.embedded_subtitle_vtt(video_path, stream)


def subtitle_health_status(self, video_path, subtitle_id):
    return self.subtitles.subtitle_health_status(video_path, subtitle_id)


def record_subtitle_health(self, video_path, subtitle_id, status, detail=""):
    return self.subtitles.record_subtitle_health(video_path, subtitle_id, status, detail)


def subtitle_entries_for_video_payload(self, payload):
    return self.subtitles.subtitle_entries_for_video_payload(payload)


def resolve_subtitle_for_transcode(
    self, bangumi_id, episode, file_index, subtitle_id, episode_kind="tv"
):
    return self.subtitles.resolve_subtitle_for_transcode(
        bangumi_id, episode, file_index, subtitle_id, episode_kind
    )


def subtitle_payload(self, bangumi_id, episode, file_index=0):
    return self.subtitles.subtitle_payload(bangumi_id, episode, file_index)


def resolve_subtitle_path(self, bangumi_id, episode, file_index, subtitle_id):
    return self.subtitles.resolve_subtitle_path(bangumi_id, episode, file_index, subtitle_id)


def subtitle_vtt_payload(self, bangumi_id, episode, file_index, subtitle_id):
    return self.subtitles.subtitle_vtt_payload(bangumi_id, episode, file_index, subtitle_id)


def unique_media_subtitle_target(self, video_path, filename):
    return self.subtitles.unique_media_subtitle_target(video_path, filename)


def upload_subtitle_payload(
    self, bangumi_id, episode, file_index, filename, content_length, stream
):
    return self.subtitles.upload_subtitle_payload(
        bangumi_id, episode, file_index, filename, content_length, stream
    )


def delete_subtitle_payload(self, bangumi_id, episode, file_index, subtitle_id):
    return self.subtitles.delete_subtitle_payload(bangumi_id, episode, file_index, subtitle_id)
""",
)


OPENSUBTITLES = Facade(
    "opensubtitles service",
    {"_OpenSubtitlesService"},
    """
def test_opensubtitles_settings_payload(self, payload):
    return self.opensubtitles_service.test_opensubtitles_settings_payload(payload)


def opensubtitles_settings(self):
    return self.opensubtitles_service.opensubtitles_settings()


def curl_request_bytes(self, url, headers, *, data=None, timeout=20):
    return self.opensubtitles_service.provider.raw_request(url, headers, data=data, timeout=timeout)


def opensubtitles_request(self, path, *, data=None, query=None):
    return self.opensubtitles_service.opensubtitles_request(path, data=data, query=query)


def opensubtitles_download_bytes(self, url):
    return self.opensubtitles_service.opensubtitles_download_bytes(url)


def search_opensubtitles_payload(self, bangumi_id, episode, file_index):
    return self.opensubtitles_service.search_opensubtitles_payload(bangumi_id, episode, file_index)


def download_opensubtitles_payload(self, bangumi_id, episode, file_index):
    return self.opensubtitles_service.download_opensubtitles_payload(
        bangumi_id, episode, file_index
    )
""",
)

EMBEDDED_FACADES = (EMBEDDED, SUBTITLES, OPENSUBTITLES)
FACADES = (PLAYBACK, FONT, SUBTITLE_RULES, *EMBEDDED_FACADES)


def playback_ownership_violations(root: Path) -> list[str]:
    return check(root, PLAYBACK)


def font_ownership_violations(root: Path) -> list[str]:
    return check(root, FONT)


def subtitle_rules_ownership_violations(root: Path) -> list[str]:
    return check(root, SUBTITLE_RULES)


def embedded_ownership_violations(root: Path) -> list[str]:
    return check(root, *EMBEDDED_FACADES)
