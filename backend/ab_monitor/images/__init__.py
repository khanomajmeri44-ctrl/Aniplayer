"""Independent image asset domain (covers, generic image cache, bgm proxy).

新域不反向导入旧核心; 旧 MikanClient 经兼容门面借用本服务。规则与行为
基线见 service.py 模块注释与 tests/test_images_domain.py。
"""
from __future__ import annotations

from .gate import MIKAN_MIN_REQUEST_INTERVAL, MikanRequestGate
from .ports import (
    BgmImageClient,
    BgmImageClientFactory,
    Clock,
    ContextImageExecution,
    ImageConfiguration,
    ImageExecution,
    MikanImageTransport,
    PublicImageFetcher,
    SystemClock,
)
from .service import (
    BGM_IMAGE_CACHE_CONTROL,
    BGM_IMAGE_HOSTS,
    BGM_IMAGE_USER_AGENT,
    PUBLIC_CACHE_CONTROL,
    PUBLIC_NOSNIFF,
    BgmImage,
    FeatureImage,
    ImageAssetService,
    ImageFetchError,
    ImageParamError,
    cache_ext_for,
)

__all__ = [
    "BGM_IMAGE_CACHE_CONTROL",
    "BGM_IMAGE_HOSTS",
    "BGM_IMAGE_USER_AGENT",
    "MIKAN_MIN_REQUEST_INTERVAL",
    "PUBLIC_CACHE_CONTROL",
    "PUBLIC_NOSNIFF",
    "BgmImage",
    "BgmImageClient",
    "BgmImageClientFactory",
    "Clock",
    "ContextImageExecution",
    "FeatureImage",
    "ImageAssetService",
    "ImageConfiguration",
    "ImageExecution",
    "ImageFetchError",
    "ImageParamError",
    "MikanImageTransport",
    "MikanRequestGate",
    "PublicImageFetcher",
    "SystemClock",
    "cache_ext_for",
]
