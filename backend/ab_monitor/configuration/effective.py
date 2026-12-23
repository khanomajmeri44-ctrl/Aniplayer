from __future__ import annotations

import datetime
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from ..domain.pikpak_failures import safe_summary
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageBusy, MediaStorageHang
from ..outbound_proxy import effective_config_from_services, invalidate_proxy_config_cache
from .effective_ports import (
    ConfigurationFileFacts,
    EffectiveRuntimeSettings,
    EffectiveSettingsStore,
    StatusCacheRead,
)
from .probes import AIConfigurationProbe


def limited_settings_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """非管理员的 /api/settings 脱敏视图。

    遗留页 startApp 对所有登录用户拉取设置(关注面板的默认排除词、播放器
    字幕字体回退), 因此该 GET 不能整只 403; 但 qB 地址、NAS 落盘路径等
    服务内部只应暴露给 settings.manage, 普通用户只拿到个人界面实际消费的键。
    """
    follow = cast(dict[str, Any], payload.get("follow")) if isinstance(payload.get("follow"), dict) else {}
    subtitles = cast(dict[str, Any], payload.get("subtitles")) if isinstance(payload.get("subtitles"), dict) else {}
    services = cast(dict[str, Any], payload.get("services")) if isinstance(payload.get("services"), dict) else {}
    fonts = subtitles.get("fonts")
    danmaku = cast(dict[str, Any], payload.get("danmaku")) if isinstance(payload.get("danmaku"), dict) else {}
    return {
        "ok": True,
        "auto_refresh_download": bool(services.get("auto_refresh_download", True)),
        "follow": {"requirements_default": follow.get("requirements_default")},
        "subtitles": {
            "font_family": subtitles.get("font_family"),
            "fonts": fonts if isinstance(fonts, list) else [],
        },
        # 弹弹play 发送登录态只暴露 _set 标志(token 本体永不回读)。
        "danmaku": {"user_token_set": bool(danmaku.get("user_token_set"))},
    }

@dataclass(frozen=True)
class DownloaderSettings:
    downloads_host: Path
    downloader_path: str
    qb_url: str
    qb_username: str
    qb_password: str = field(repr=False)

    @classmethod
    def capture(cls, settings: EffectiveRuntimeSettings) -> DownloaderSettings:
        return cls(settings.downloads_host, settings.downloader_path,
                   settings.qb_url, settings.qb_username, settings.qb_password)


class EffectiveConfigurationService:
    def __init__(self, settings: EffectiveRuntimeSettings, store: EffectiveSettingsStore,
                 cache: StatusCacheRead, files: ConfigurationFileFacts,
                 fonts: Callable[[], list[dict[str, Any]]], rebuild_clients: Callable[[], None], *,
                 qb_default_configured: bool = True) -> None:
        self.settings = settings
        self.store = store
        self.cache = cache
        self.files = files
        self.fonts = fonts
        self.rebuild_clients = rebuild_clients
        self.downloader_defaults = DownloaderSettings.capture(settings)
        self._qb_default_configured = qb_default_configured
        self._unconfigured_qb_endpoint: str | None = None
        self.client_signature: tuple[tuple[Any, ...], DownloaderSettings] | None = None
        self.ai_probe: AIConfigurationProbe | None = None


    def test_ai_settings_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.ai_probe is None:
            raise RuntimeError("AI configuration probe is not configured")
        return self.ai_probe.test(payload)

    def _proxy_config_value(self) -> dict[str, Any]:
        """Effective egress configuration, composing the managed proxy core.

        When the core takes over application egress, every purpose route and
        the per-domain AI toggles (ai_domains) ride the core loopback listener;
        the separately configured upstream stays untouched for other uses.
        """
        return effective_config_from_services(self.store.private_payload().get("services") or {})

    def apply_service_settings(self) -> None:
        services = self.store.private_payload().get("services") or {}
        invalidate_proxy_config_cache(self.settings)
        self.settings.proxy_config_provider = self._proxy_config_value
        self.settings.outbound_proxy = None
        self.settings.ai_proxy = None
        defaults = self.downloader_defaults
        self.settings.downloads_host = Path(str(services.get("downloads_host") or defaults.downloads_host))
        self.settings.downloader_path = str(services.get("downloader_path") or defaults.downloader_path).rstrip("/")
        saved_qb_url = services.get("qb_url")
        self.settings.qb_url = str(saved_qb_url or defaults.qb_url).rstrip("/")
        self.settings.qb_username = str(services.get("qb_username") or defaults.qb_username)
        self.settings.qb_password = str(services.get("qb_password") or defaults.qb_password)
        configured = self._qb_default_configured or saved_qb_url or self.settings.qb_username or self.settings.qb_password
        self._unconfigured_qb_endpoint = None if configured else self.settings.qb_url

    def qb_inventory_url(self) -> str:
        """The suggested setup URL alone does not authorize gating the local library."""
        url = self.settings.qb_url
        return "" if url == self._unconfigured_qb_endpoint else url

    def service_settings_payload(self) -> dict[str, Any]:
        services = self.store.public_payload().get("services") or {}
        optimizer_status = self.cache.get_any("post_seed_transcode", "last")
        stalled_download_status = self.cache.get_any("stalled_download_scheduler", "last")
        pikpak_offload_status = self.cache.get_any("pikpak_offload", "last")
        upload_journals, optimizer_journals = self.files.journal_counts()
        return {
            **services,
            "stalled_download_scheduler_enabled": False,
            "effective_qb_url": self.settings.qb_url,
            "effective_qb_username": self.settings.qb_username,
            "effective_qb_password_set": bool(self.settings.qb_password),
            "effective_downloads_host": str(self.settings.downloads_host),
            "effective_downloader_path": self.default_downloader_path(),
            "post_seed_transcode_status": optimizer_status if isinstance(optimizer_status, dict) else {},
            "stalled_download_scheduler_status": (
                stalled_download_status if isinstance(stalled_download_status, dict) else {}
            ),
            "pikpak_offload_status": safe_summary(
                pikpak_offload_status, self.cache.get_any("pikpak_offload", "state"), datetime.date.today().isoformat(),
            ),
            "media_recovery_journals": {
                "uploads": upload_journals,
                "optimizer": optimizer_journals,
            },
        }

    def _client_signature(self) -> tuple[tuple[Any, ...], DownloaderSettings]:
        cfg = self.settings.proxy_config_provider()
        route = (cfg.get("version", 0), cfg.get("enabled"), cfg.get("protocol"), cfg.get("host"), cfg.get("port"))
        return route, DownloaderSettings.capture(self.settings)

    def refresh_proxy_configuration(self) -> None:
        """Refresh persisted routes and downloader settings before background operations."""
        self.apply_service_settings()
        signature = self._client_signature()
        if signature != self.client_signature:
            self.rebuild_clients()
            self.client_signature = signature

    def refresh_runtime_clients(self) -> None:
        self.apply_service_settings()
        self.rebuild_clients()
        self.client_signature = self._client_signature()

    def runtime_payload(self) -> dict[str, Any]:
        return {
            "downloads_host": str(self.settings.downloads_host),
            "qb_url": self.settings.qb_url,
            "bgm_api": self.settings.bgm_api,
            "outbound_proxy": re.sub(r"(?<=//)[^/@]+@", "***@", self.settings.outbound_proxy or "") or None,
            "static_dir": str(self.settings.static_dir),
            "transcode_dir": str(self.settings.transcode_dir),
            "path_aliases": self.settings.path_aliases,
        }

    def app_settings_payload(self) -> dict[str, Any]:
        self.apply_service_settings()
        payload = self.store.public_payload()
        payload.setdefault("subtitles", {})["fonts"] = self.fonts()
        payload["services"] = self.service_settings_payload()
        return payload

    def update_app_settings_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.store.update_from_payload(payload)
        self.refresh_runtime_clients()
        result.setdefault("subtitles", {})["fonts"] = self.fonts()
        result["services"] = self.service_settings_payload()
        return result

    def default_downloader_path(self) -> str:
        if self.settings.downloader_path:
            return self.settings.downloader_path.rstrip("/") or "/downloads"
        return "/downloads"

    def sync_target_ready(self) -> bool:
        services = self.store.private_payload().get("services") or {}
        downloader = str(services.get("downloader_path") or self.default_downloader_path()).rstrip("/")
        if not downloader.startswith("/") or "\x00" in downloader:
            return False
        host = str(services.get("downloads_host") or "")
        if not host:
            return True
        try:
            return stat.S_ISDIR(MEDIA_STORAGE_GUARD.stat_path(host).st_mode)
        except (OSError, MediaStorageBusy, MediaStorageHang):
            return False
