from __future__ import annotations

OPENSUBTITLES_API_BASE = "https://api.opensubtitles.com/api/v1"

DEFAULT_FOLLOW_REQUIREMENTS = (
    "1080p 及以上；优先简体中文字幕；繁体中文字幕可接受；"
    "避免生肉、低清 720p/480p、合集或总集篇资源；优先选择同时发布 SP/特别篇的 RSS。"
)

PREVIOUS_DEFAULT_FOLLOW_REQUIREMENTS = (
    "1080p 及以上；优先简体中文字幕；繁体中文字幕可接受；"
    "避免生肉、低清 720p/480p、合集或总集篇资源。"
)

LEGACY_DEFAULT_FOLLOW_REQUIREMENTS = (
    "1080p or higher; Simplified Chinese subtitles preferred; "
    "Traditional Chinese subtitles acceptable; avoid raw, 720p/480p, and batch releases."
)

DEFAULT_RESOURCE_SITES_LEGACY = [
    "https://bangumi.moe/",
    "https://acg.rip/",
    "https://share.dmhy.org/",
]
