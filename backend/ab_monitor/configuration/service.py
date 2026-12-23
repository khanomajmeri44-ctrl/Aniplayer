from __future__ import annotations

import contextlib
import copy
import ipaddress
import re
import secrets
import threading
import urllib.parse
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from ..integrations.model_client import DEFAULT_AI_BASE_URL, DEFAULT_AI_MODEL
from ..outbound_proxy import (
    CONFIG_KEY,
    default_config,
    effective_config_from_services,
    effective_proxy_available,
    normalize_host,
)
from ..playback.hardware_policy import HardwarePreferences
from ..rules.asr_providers import (
    ASR_PROVIDER_DEFAULTS,
    DEFAULT_ASR_PROVIDER,
    asr_provider_values,
    sanitize_asr_model_entries,
)
from ..rules.asr_providers import validate_asr_base_url as _validate_asr_base_url_rule
from ..rules.fonts import DEFAULT_FONT_FAMILY, sanitize_font_family, sanitize_fonts
from ..rules.sources import sanitize_requirements
from ..services.qb_queue_policy import DEPRECATED_FIELDS
from .defaults import (
    DEFAULT_FOLLOW_REQUIREMENTS,
    DEFAULT_RESOURCE_SITES_LEGACY,
    LEGACY_DEFAULT_FOLLOW_REQUIREMENTS,
    OPENSUBTITLES_API_BASE,
    PREVIOUS_DEFAULT_FOLLOW_REQUIREMENTS,
)
from .ports import ConfigurationSecrets, ConfigurationStorage
from .secrets import FileSecretStore
from .storage import FileConfigurationStorage


def rotate_pikpak_window(current: dict[str, Any], updates: dict[str, Any]) -> None:
    """Re-enabling either switch never enrolls tasks from a previous window."""
    for name, default in (("pikpak_enabled", False), ("pikpak_rolling_enabled", True)):
        if name not in updates:
            continue
        if type(updates[name]) is not bool:
            raise ValueError("pikpak switches must be booleans")
        if current.get(name, default) is not updates[name]:
            current["pikpak_rolling_epoch"] = secrets.token_hex(16)


class AppSettingsStore:
    def __init__(self, path: Path, *, storage: ConfigurationStorage | None = None,
                 secret_store: ConfigurationSecrets | None = None) -> None:
        self.path = path
        self.storage = storage if storage is not None else FileConfigurationStorage(path)
        self.secret_store = secret_store if secret_store is not None else FileSecretStore(path)
        self.lock = threading.Lock()
        self.data: dict[str, Any] = self.default_data()
        self.load()

    def default_data(self) -> dict[str, Any]:
        return {
            "version": 1,
            "push": {},
            "ai": {
                "enabled": False,
                "base_url": DEFAULT_AI_BASE_URL,
                "model": DEFAULT_AI_MODEL,
                "api_key": "",
                "fallback_enabled": False,
                "fallback_base_url": "",
                "fallback_model": "",
                "fallback_api_key": "",
                "providers": [],
                "follow_group_prompt": "",
                "follow_translate_prompt": "",
                "episode_mapping_enabled": True,
                "scrape_frame_identify": False,
                "ai_via_builtin_proxy": False,
                # 小寻网盘文件操作审批: manual=每次人工确认, ai=审批 AI 可自动放行。
                "agent_file_approval_mode": "manual",
                # qB 下载任务删除有独立审批策略, 不复用网盘文件审批。
                "agent_download_delete_approval_mode": "manual",
                "resource_sites": [
                    "https://bangumi.moe/",
                    "https://acg.rip/",
                    "https://share.dmhy.org/",
                    "https://animetosho.org/search?q={query}",
                    "https://nyaa.si/?f=0&c=0_0&q={query}",
                    "https://www.tokyotosho.se/search.php?terms={query}",
                ],
            },
            "follow": {
                "quick_auto_default": True,
                "requirements_default": DEFAULT_FOLLOW_REQUIREMENTS,
            },
            "subtitles": {
                "opensubtitles_enabled": False,
                "opensubtitles_base_url": OPENSUBTITLES_API_BASE,
                "opensubtitles_api_key": "",
                "font_family": "AutoBangumi CJK",
            },
            # AI 自动字幕(ASR): 与小寻 LLM 设置(ai.*)完全独立; api_key 只写不读。
            "aisubs": {
                "enabled": False,
                "provider": DEFAULT_ASR_PROVIDER,
                "base_url": ASR_PROVIDER_DEFAULTS[DEFAULT_ASR_PROVIDER].base_url,
                "model": ASR_PROVIDER_DEFAULTS[DEFAULT_ASR_PROVIDER].model,
                "api_key": "",
                "language": "ja",
                "segment_seconds": 600,
                "overlap_seconds": 1.5,
                "per_user_active_limit": 2,
                "max_concurrent": 1,
                "request_timeout": 420,
                "max_retries": 3,
                "translate_batch_size": 28,
                "font_family": DEFAULT_FONT_FAMILY,
                # 语言 -> 字体 family 覆盖; 空映射表示全部使用 font_family。
                "fonts": {},
                # 有序语音识别模型链(0 号=主模型, 其余按优先级递补), 仿小寻
                # AI 提供商: 每条含 id/provider/base_url/model/enabled,
                # api_key 缺省沿用同 id 已存密钥。必须在 default_data 声明:
                # merge() 只保留此处存在的 aisubs 键, 漏声明会让多模型清单
                # 落盘后读不回(mcp_servers/media_smb_credentials 同款前科)。
                "providers": [],
            },
            # 画面文字翻译(内嵌硬字幕替换): AI 字幕完成后自动接续; 默认开。
            "hardsub": {
                "enabled": True,
                "scan_stride": 36,
                "use_gpu": "auto",
                "detect_language": "japan",
                "text_score": 0.55,
                "min_box_height": 14,
                "font_family": DEFAULT_FONT_FAMILY,
                "fonts": {},
            },
            "danmaku": {
                "enabled": True,
                "app_id": "",
                "app_secret_1": "",
                "app_secret_2": "",
                "username": "",
                "version": "1.0",
                # 弹弹play 个人 API Token(App 内生成): 发送弹幕的用户凭据,
                # 只写不读(照 app_secret_* 先例), GET 只暴露 user_token_set。
                "user_token": "",
            },
            "services": {
                "outbound_proxy_config": default_config(),
                "builtin_proxy_enabled": False,
                "builtin_proxy_port": 7898,
                "builtin_proxy_allow_lan": False,
                "builtin_proxy_auth_user": "",
                "builtin_proxy_auth_password": "",
                "builtin_proxy_filtered_upstream_hosts": [],
                "builtin_proxy_use_for_app": False,
                "builtin_proxy_lan_host": "",
                "builtin_proxy_lan_port": 7899,
                "builtin_proxy_tls_certfile": "",
                "builtin_proxy_tls_keyfile": "",
                "qb_url": "",
                "qb_username": "",
                "qb_password": "",
                "email_smtp_host": "",
                "email_smtp_port": 0,
                "email_smtp_username": "",
                "email_smtp_password": "",
                "email_smtp_security": "ssl",
                "email_from_name": "AniPlayer",
                "downloads_host": "",
                "downloader_path": "",
                "rss_filter": [],
                "subscription_engine_enabled": False,
                "subscription_engine_dry_run": True,
                "rss_poll_interval_seconds": 600,
                "post_seed_transcode_enabled": True,
                "post_seed_transcode_ratio": 1.2,
                "stalled_download_scheduler_enabled": False,
                "stalled_download_timeout_hours": 6.0,
                "auto_backfill_enabled": False,
                "auto_refresh_download": True,
                # 低置信度/匹配失败的刮削确认项自动交给小寻(scrape_review_dispatch)
                # 的总开关。必须在 default_data 声明: merge() 只保留此处存在的
                # services 键, 漏声明会导致写 false 被静默丢弃、开关永远为 True
                # (2026-11-07 刮削审查实锤: 此键此前只有读路径没有写路径)。
                "agent_auto_scrape_review": True,
                "pikpak_enabled": False,
                "pikpak_rolling_enabled": True,
                "pikpak_username": "",
                "pikpak_password": "",
                "pikpak_refresh_token": "",
                "pikpak_device_id": "",
                "pikpak_stalled_hours": 360.0,
                "pikpak_daily_traffic_gb": 0.0,
                "quark_enabled": False,
                "quark_web_cookie": "",
                "quark_openlist_admin_password_set": False,
                "quark_openlist_admin_username": "admin",
                "quark_webdav_base": "http://127.0.0.1:5244/dav",
                "quark_webdav_user": "admin",
                "quark_webdav_password": "",
                "quark_skill_dir": "/opt/ab-bangumi-monitor/quark-skill",
                "quark_node_path": "/usr/bin/node",
                "quark_openlist_base": "http://127.0.0.1:5244",
                "quark_agent_access_token": "",
                "quark_agent_refresh_token": "",
                "quark_agent_device_id": "",
                "quark_tv_refresh_token": "",
                "quark_tv_device_id": "",
                "quark_tv_query_token": "",
                "quark_tv_auth_code": "",
                "quark_tv_login_status": "",
                # SMB media-root credentials index: {root_id: {username, domain}}.
                # Must be declared here — merge() only keeps services keys that
                # exist in default_data(), otherwise saved SMB credentials would
                # vanish from every read-back and mounts would fail with a
                # missing-credentials error. Passwords never live here.
                "media_smb_credentials": {},
                # Same merge-whitelist invariant for the other service-managed
                # keys: server_port (admin port persistence) and the built-in
                # proxy card. Undeclared keys persist to SQLite but read back
                # as if never saved.
                "server_port": "",
                # Managed proxy core (mihomo) card. Secrets (subscription URL,
                # controller secret) are masked in public_payload; the binary
                # fingerprint fields are written by the installer only.
                "proxy_core_enabled": False,
                "proxy_core_use_for_app": False,
                "proxy_core_port": 7896,
                "proxy_core_controller_port": 19090,
                "proxy_core_mode": "rule",
                "proxy_core_subscription_url": "",
                "proxy_core_subscription_update_hours": 24,
                "proxy_core_direct_domains": [],
                "proxy_core_controller_secret": "",
                "proxy_core_binary_version": "",
                "proxy_core_binary_sha256": "",
                "proxy_core_manual_config": "",
                # MCP servers (built-in GLM Coding Plan web search + admin
                # custom servers), written only via the admin MCP endpoints.
                # Same merge-whitelist invariant as media_smb_credentials:
                # undeclared keys persist to SQLite but vanish from every
                # read-back, so panel saves silently reverted (2026-12-12).
                "mcp_servers": {"builtin": {}, "servers": []},
            },
            "metadata": {
                "tmdb_enabled": False,
                "tmdb_base_url": "https://api.themoviedb.org/3",
                "tmdb_bearer_token": "",
                "default_source_priority": ["bangumi", "tmdb"],
            },
        }

    def load(self) -> None:
        try:
            value = self.storage.read()
            if isinstance(value, dict):
                self.secret_store.migrate(value)
                self.merge(value)
        except Exception:
            pass

    def merge(self, value: dict[str, Any]) -> None:
        ai = cast(dict[str, Any], value.get("ai")) if isinstance(value.get("ai"), dict) else {}
        follow = cast(dict[str, Any], value.get("follow")) if isinstance(value.get("follow"), dict) else {}
        subtitles = cast(dict[str, Any], value.get("subtitles")) if isinstance(value.get("subtitles"), dict) else {}
        aisubs = cast(dict[str, Any], value.get("aisubs")) if isinstance(value.get("aisubs"), dict) else {}
        danmaku = cast(dict[str, Any], value.get("danmaku")) if isinstance(value.get("danmaku"), dict) else {}
        services = cast(dict[str, Any], value.get("services")) if isinstance(value.get("services"), dict) else {}
        metadata = cast(dict[str, Any], value.get("metadata")) if isinstance(value.get("metadata"), dict) else {}
        self.data["ai"].update({k: v for k, v in ai.items() if k in self.data["ai"]})
        self.data["follow"].update({k: v for k, v in follow.items() if k in self.data["follow"]})
        self.data["subtitles"].update({k: v for k, v in subtitles.items() if k in self.data["subtitles"]})
        self.data["aisubs"].update({k: v for k, v in aisubs.items() if k in self.data["aisubs"]})
        asr_provider, asr_base_url, asr_model = asr_provider_values({}, self.data["aisubs"])
        self.data["aisubs"].update(provider=asr_provider, base_url=asr_base_url, model=asr_model)
        self.data["aisubs"]["fonts"] = sanitize_fonts(self.data["aisubs"].get("fonts"))
        hardsub = cast(dict[str, Any], value.get("hardsub")) if isinstance(value.get("hardsub"), dict) else {}
        self.data["hardsub"].update({k: v for k, v in hardsub.items() if k in self.data["hardsub"]})
        self.data["hardsub"]["fonts"] = sanitize_fonts(self.data["hardsub"].get("fonts"))
        self.data["danmaku"].update({k: v for k, v in danmaku.items() if k in self.data["danmaku"]})
        self.data["services"].update({k: v for k, v in services.items() if k in self.data["services"]})
        for key in ("pikpak_rolling_epoch", "pikpak_account_epoch"):
            if key in services:
                self.data["services"][key] = services[key]
        if 'hardware_decode' in services:
            self.data['services']['hardware_decode'] = asdict(HardwarePreferences.read(services['hardware_decode']))
        self.data["services"]["stalled_download_scheduler_enabled"] = False
        self.data["metadata"].update({k: v for k, v in metadata.items() if k in self.data["metadata"]})
        push = cast(dict[str, Any], value.get("push")) if isinstance(value.get("push"), dict) else {}
        self.data.setdefault("push", {}).update({k: v for k, v in push.items() if isinstance(v, dict)})
        try:
            self.data["subtitles"]["opensubtitles_base_url"] = self.validate_opensubtitles_base_url(
                str(self.data["subtitles"].get("opensubtitles_base_url") or OPENSUBTITLES_API_BASE)
            )
        except ValueError:
            self.data["subtitles"]["opensubtitles_base_url"] = OPENSUBTITLES_API_BASE
        requirements = sanitize_requirements(self.data["follow"].get("requirements_default"))
        if requirements in {LEGACY_DEFAULT_FOLLOW_REQUIREMENTS, PREVIOUS_DEFAULT_FOLLOW_REQUIREMENTS}:
            requirements = DEFAULT_FOLLOW_REQUIREMENTS
        self.data["follow"]["requirements_default"] = requirements or DEFAULT_FOLLOW_REQUIREMENTS
        try:
            self.data["ai"]["resource_sites"] = self.validate_resource_sites(
                self.data["ai"].get("resource_sites")
            )
        except ValueError:
            self.data["ai"]["resource_sites"] = self.default_data()["ai"]["resource_sites"]
        # 老默认三站的原样存量自动升级为新默认六站(追加上新站, 顺序保持);
        # 管理员自定义过的列表(与老默认不一致)保持不动。
        if self.data["ai"]["resource_sites"] == DEFAULT_RESOURCE_SITES_LEGACY:
            self.data["ai"]["resource_sites"] = list(self.default_data()["ai"]["resource_sites"])
        self.data["version"] = int(value.get("version") or 1)

    def save(self) -> None:
        with self.lock:
            self.storage.write(self.data)

    def select_subtitle_font_family(self, family: str) -> None:
        with self.lock:
            value = copy.deepcopy(self.data)
            value.setdefault("subtitles", {})["font_family"] = family
            self.storage.write(value)
            self.data = value

    def private_payload(self) -> dict[str, Any]:
        payload = copy.deepcopy(self.data)
        payload["services"]["stalled_download_scheduler_enabled"] = False
        return payload

    def public_payload(self) -> dict[str, Any]:
        payload = self.private_payload()
        ai = payload.setdefault("ai", {})
        private_ai = copy.deepcopy(ai)
        raw_services = payload.get("services")
        ai["proxy_available"] = effective_proxy_available(raw_services if isinstance(raw_services, dict) else {})
        ai["api_key_set"] = bool(ai.get("api_key"))
        ai.pop("api_key", None)
        ai["fallback_api_key_set"] = bool(ai.get("fallback_api_key"))
        ai.pop("fallback_api_key", None)
        # 有序提供商列表(0 号=主 AI)同步到 GET 视图, 逐条脱敏 api_key。
        # 未配置 providers 的旧数据从 主/备用 旧字段合成, id 固定便于前端
        # 回传后按 id 保留已存密钥。
        providers = cast(list[Any], ai.get("providers")) if isinstance(ai.get("providers"), list) else []
        if not providers:
            primary_key = str(private_ai.get("api_key") or "")
            providers = [{
                "id": "primary",
                "base_url": str(ai.get("base_url") or ""),
                "model": str(ai.get("model") or ""),
                "enabled": bool(primary_key),
                "api_key": primary_key,
            }]
            fallback_key = str(private_ai.get("fallback_api_key") or "")
            if ai.get("fallback_enabled") and fallback_key and str(ai.get("fallback_base_url") or "").strip():
                providers.append({
                    "id": "legacy-fallback",
                    "base_url": str(ai.get("fallback_base_url") or ""),
                    "model": str(ai.get("fallback_model") or ""),
                    "enabled": True,
                    "api_key": fallback_key,
                })
        masked_providers = []
        for provider in providers:
            if not isinstance(provider, dict):
                continue
            row = dict(provider)
            host = urllib.parse.urlsplit(str(row.get("base_url") or "")).hostname
            raw_services = payload.get("services")
            raw_domains = effective_config_from_services(raw_services if isinstance(raw_services, dict) else {}).get("ai_domains")
            domains = raw_domains if isinstance(raw_domains, dict) else {}
            normalized = ""
            if host:
                with contextlib.suppress(ValueError):
                    normalized = normalize_host(host)
            row.setdefault("use_proxy", bool(domains.get(normalized, False)) if normalized else False)
            row["api_key_set"] = bool(row.get("api_key"))
            row.pop("api_key", None)
            masked_providers.append(row)
        ai["providers"] = masked_providers
        subtitles = payload.setdefault("subtitles", {})
        subtitles["opensubtitles_api_key_set"] = bool(subtitles.get("opensubtitles_api_key"))
        subtitles.pop("opensubtitles_api_key", None)
        subtitles.setdefault("fonts", [])
        aisubs = payload.setdefault("aisubs", {})
        aisubs["api_key_set"] = bool(aisubs.get("api_key"))
        aisubs.pop("api_key", None)
        # 多模型清单: 每条只回 api_key_set 布尔掩码, 明文永不外泄(与顶层同规则)。
        raw_models = aisubs.get("providers")
        if isinstance(raw_models, list):
            masked_models: list[dict[str, Any]] = []
            for entry in raw_models:
                if not isinstance(entry, dict):
                    continue
                row = dict(entry)
                row["api_key_set"] = bool(row.get("api_key"))
                row.pop("api_key", None)
                masked_models.append(row)
            aisubs["providers"] = masked_models
        danmaku = payload.setdefault("danmaku", {})
        danmaku["app_secret_1_set"] = bool(danmaku.get("app_secret_1"))
        danmaku["app_secret_2_set"] = bool(danmaku.get("app_secret_2"))
        danmaku["user_token_set"] = bool(danmaku.get("user_token"))
        danmaku.pop("app_secret_1", None)
        danmaku.pop("app_secret_2", None)
        danmaku.pop("user_token", None)
        # 厂商推送密钥(xiaomi/oppo/vivo master secret)只回布尔掩码, 与
        # /api/v1/settings/push 专用端点同形; 全量 GET 回读此前漏了 push
        # 段(安全审查 2026-11-05 P2)。惰性导入避免 settings 装配期拉起
        # 推送模块。
        from ..services.vendor_push import redacted_push_config

        raw_push = payload.get("push")
        push_section = raw_push if isinstance(raw_push, dict) else {}
        payload["push"] = redacted_push_config(push_section)
        services = payload.setdefault("services", {})
        # Device controls have a separate administrator-only endpoint. General
        # settings.manage readers must not receive device inventory or policy.
        services.pop('hardware_decode', None)
        # Full server configuration belongs to the administrator-only endpoint.
        services.pop(CONFIG_KEY, None)
        services.pop("mcp_servers", None)
        services.pop("pikpak_rolling_epoch", None)
        services.pop("pikpak_account_epoch", None)
        services["qb_password_set"] = bool(services.get("qb_password"))
        services["email_smtp_password_set"] = bool(services.get("email_smtp_password"))
        services.pop("qb_password", None)
        services.pop("email_smtp_password", None)
        for key in ("builtin_proxy_auth_password", "quark_web_cookie", "quark_openlist_admin_password", "quark_webdav_password",
                    "quark_agent_access_token", "quark_agent_refresh_token", "quark_agent_device_id",
                    "quark_tv_refresh_token", "quark_tv_device_id", "quark_tv_query_token", "quark_tv_auth_code",
                    "pikpak_password", "pikpak_refresh_token"):
            services[key + "_set"] = bool(services.pop(key, None))
        # Managed proxy core: 订阅链接与控制器密钥只暴露 _set 标志和展示用主机名。
        services["proxy_core_subscription_url_set"] = bool(services.get("proxy_core_subscription_url"))
        services["proxy_core_subscription_host"] = (
            urllib.parse.urlsplit(str(services.get("proxy_core_subscription_url") or "")).hostname or ""
        )
        services.pop("proxy_core_subscription_url", None)
        services["proxy_core_controller_secret_set"] = bool(services.pop("proxy_core_controller_secret", None))
        # 手动粘贴的节点配置含节点密钥: 只暴露 _set 标志, 内容永不回读。
        services["proxy_core_manual_config_set"] = bool(
            str(services.get("proxy_core_manual_config") or "").strip())
        services.pop("proxy_core_manual_config", None)
        # 密码不落明文: 以 0600 密钥文件的存在与否兜底 _set 标志。
        services["quark_openlist_admin_password_set"] = bool(
            services.get("quark_openlist_admin_password_set")
        ) or self.secret_store.exists()
        smb_creds = services.pop("media_smb_credentials", None)
        services["media_smb_credentials_root_ids"] = (
            sorted(smb_creds.keys()) if isinstance(smb_creds, dict) else []
        )
        metadata = payload.setdefault("metadata", {})
        metadata["tmdb_bearer_token_set"] = bool(metadata.get("tmdb_bearer_token"))
        metadata.pop("tmdb_bearer_token", None)
        return {"ok": True, **payload}

    def validate_base_url(self, value: str) -> str:
        url = (value or DEFAULT_AI_BASE_URL).strip().rstrip("/")
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("AI base_url must be an http(s) URL")
        if len(url) > 240:
            raise ValueError("AI base_url is too long")
        return url

    def validate_opensubtitles_base_url(self, value: str) -> str:
        url = (value or OPENSUBTITLES_API_BASE).strip().rstrip("/")
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.netloc.lower() != "api.opensubtitles.com":
            raise ValueError("OpenSubtitles base URL must be https://api.opensubtitles.com/api/v1")
        if not parsed.path.rstrip("/").endswith("/api/v1"):
            raise ValueError("OpenSubtitles base URL must end with /api/v1")
        return url

    def validate_asr_base_url(self, value: str) -> str:
        # 规则实现在 rules/asr_providers.py(多模型清单清洗器共用同一校验)。
        return _validate_asr_base_url_rule(value)

    def _sync_aisubs_head_api_key(self, api_key: str) -> None:
        """顶层 aisubs.api_key 补丁写穿到多模型清单 0 号条目(两侧视图一致)。"""
        providers = self.data["aisubs"].get("providers")
        if isinstance(providers, list) and providers and isinstance(providers[0], dict):
            providers[0]["api_key"] = api_key

    def validate_optional_http_url(self, value: str, label: str) -> str:
        url = str(value or "").strip().rstrip("/")
        if not url:
            return ""
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"{label} must be an http(s) URL")
        if len(url) > 240:
            raise ValueError(f"{label} is too long")
        return url

    def validate_optional_path(self, value: str, label: str) -> str:
        text = str(value or "").strip().rstrip("/")
        if not text:
            return ""
        if "\x00" in text or len(text) > 260:
            raise ValueError(f"{label} is invalid")
        if not text.startswith("/"):
            raise ValueError(f"{label} must be an absolute path")
        return text or "/"

    def validate_resource_sites(self, value: Any) -> list[str]:
        if not isinstance(value, list):
            raise ValueError("Agent 资源站必须是网址列表")
        result: list[str] = []
        for raw in value[:12]:
            url = str(raw or "").strip()
            if not url:
                continue
            probe = url.replace("{query}", "test") if "{query}" in url else url
            parsed = urllib.parse.urlsplit(probe)
            host = (parsed.hostname or "").lower().rstrip(".")
            if parsed.scheme != "https" or not host or parsed.username or parsed.password:
                raise ValueError("Agent 资源站必须使用不含登录信息的 HTTPS 地址")
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                if not address.is_global:
                    raise ValueError("Agent 资源站不能指向内网或保留地址")
            if parsed.port not in {None, 443} or len(url) > 320:
                raise ValueError("Agent 资源站地址无效")
            normalized = url if "{query}" in url else url.rstrip("/") + "/"
            if normalized not in result:
                result.append(normalized)
        if not result:
            raise ValueError("至少保留一个 Agent 资源站")
        return result

    def update_from_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            ai = cast(dict[str, Any], payload.get("ai")) if isinstance(payload.get("ai"), dict) else {}
            follow = cast(dict[str, Any], payload.get("follow")) if isinstance(payload.get("follow"), dict) else {}
            subtitles = cast(dict[str, Any], payload.get("subtitles")) if isinstance(payload.get("subtitles"), dict) else {}
            danmaku = cast(dict[str, Any], payload.get("danmaku")) if isinstance(payload.get("danmaku"), dict) else {}
            services = cast(dict[str, Any], payload.get("services")) if isinstance(payload.get("services"), dict) else {}
            metadata = cast(dict[str, Any], payload.get("metadata")) if isinstance(payload.get("metadata"), dict) else {}
            if "enabled" in ai:
                self.data["ai"]["enabled"] = bool(ai.get("enabled"))
            if "episode_mapping_enabled" in ai:
                self.data["ai"]["episode_mapping_enabled"] = bool(ai.get("episode_mapping_enabled"))
            if "scrape_frame_identify" in ai:
                self.data["ai"]["scrape_frame_identify"] = bool(ai.get("scrape_frame_identify"))
            if "resource_sites" in ai:
                self.data["ai"]["resource_sites"] = self.validate_resource_sites(ai.get("resource_sites"))
            if "ai_via_builtin_proxy" in ai:
                self.data["ai"]["ai_via_builtin_proxy"] = bool(ai.get("ai_via_builtin_proxy"))
            if "agent_file_approval_mode" in ai:
                mode = str(ai.get("agent_file_approval_mode") or "manual").strip().lower()
                if mode not in {"manual", "ai"}:
                    raise ValueError("agent_file_approval_mode must be manual or ai")
                self.data["ai"]["agent_file_approval_mode"] = mode
            if "agent_download_delete_approval_mode" in ai:
                mode = str(ai.get("agent_download_delete_approval_mode") or "manual").strip().lower()
                if mode not in {"manual", "ai"}:
                    raise ValueError("agent_download_delete_approval_mode must be manual or ai")
                self.data["ai"]["agent_download_delete_approval_mode"] = mode
            if "base_url" in ai:
                self.data["ai"]["base_url"] = self.validate_base_url(str(ai.get("base_url") or ""))
            if "model" in ai:
                model = re.sub(r"\s+", "", str(ai.get("model") or ""))[:120]
                if not model:
                    raise ValueError("AI model cannot be empty")
                self.data["ai"]["model"] = model
            if bool(ai.get("clear_api_key")):
                self.data["ai"]["api_key"] = ""
            elif "api_key" in ai:
                api_key = str(ai.get("api_key") or "").strip()
                if api_key:
                    if len(api_key) > 4096:
                        raise ValueError("AI API key is too long")
                    self.data["ai"]["api_key"] = api_key
            if "fallback_enabled" in ai:
                self.data["ai"]["fallback_enabled"] = bool(ai.get("fallback_enabled"))
            if "fallback_base_url" in ai:
                fallback_url = str(ai.get("fallback_base_url") or "").strip().rstrip("/")
                if fallback_url:
                    parsed = urllib.parse.urlparse(fallback_url)
                    if parsed.scheme not in {"http", "https"} or not parsed.netloc or len(fallback_url) > 240:
                        raise ValueError("AI fallback base_url must be an http(s) URL")
                self.data["ai"]["fallback_base_url"] = fallback_url
            if "fallback_model" in ai:
                fallback_model = re.sub(r"\s+", "", str(ai.get("fallback_model") or ""))[:120]
                self.data["ai"]["fallback_model"] = fallback_model
            if bool(ai.get("clear_fallback_api_key")):
                self.data["ai"]["fallback_api_key"] = ""
            elif "fallback_api_key" in ai:
                fallback_api_key = str(ai.get("fallback_api_key") or "").strip()
                if fallback_api_key:
                    if len(fallback_api_key) > 4096:
                        raise ValueError("AI fallback API key is too long")
                    self.data["ai"]["fallback_api_key"] = fallback_api_key
            if "providers" in ai:
                # 有序 AI 提供商(0 号=主 AI, 其余按优先级递补): 每条含 id/
                # base_url/model/enabled, api_key 缺省沿用同 id 已存密钥,
                # 显式空串清除; 上限 6 条(1 主 + 5 备)。
                raw_providers = cast(list[Any], ai.get("providers")) if isinstance(ai.get("providers"), list) else []
                if len(raw_providers) > 6:
                    raise ValueError("At most 6 AI providers (1 primary + 5 fallbacks)")
                existing = {str(e.get("id") or ""): e for e in (self.data["ai"].get("providers") or []) if isinstance(e, dict)}
                cleaned = []
                for index, entry in enumerate(raw_providers):
                    if not isinstance(entry, dict):
                        continue
                    pid = re.sub(r"[^a-zA-Z0-9_-]+", "", str(entry.get("id") or ""))[:64] or secrets.token_hex(4)
                    base = str(entry.get("base_url") or "").strip().rstrip("/")
                    parsed = urllib.parse.urlparse(base)
                    if parsed.scheme not in {"http", "https"} or not parsed.netloc or len(base) > 240:
                        raise ValueError(f"AI provider #{index + 1} base_url must be an http(s) URL")
                    model = re.sub(r"\s+", "", str(entry.get("model") or ""))[:120] or DEFAULT_AI_MODEL
                    provider = {"id": pid, "base_url": base, "model": model, "enabled": bool(entry.get("enabled", True))}
                    old_proxy = existing.get(pid, {}).get("use_proxy", False)
                    selected_proxy = entry.get("use_proxy", old_proxy)
                    if type(selected_proxy) is not bool:
                        raise ValueError("AI 启用代理必须为布尔值")
                    if selected_proxy and not old_proxy:
                        raw_services = self.data.get("services")
                        available_services = raw_services if isinstance(raw_services, dict) else {}
                        if not effective_proxy_available(available_services):
                            raise ValueError("请先正确配置代理服务器并开启应用代理")
                    provider["use_proxy"] = selected_proxy
                    if "api_key" in entry:
                        api_key = str(entry.get("api_key") or "").strip()
                        if len(api_key) > 4096:
                            raise ValueError("AI provider API key is too long")
                        provider["api_key"] = api_key
                    elif pid in existing:
                        provider["api_key"] = str(existing[pid].get("api_key") or "")
                    elif pid == "primary":
                        provider["api_key"] = str(self.data["ai"].get("api_key") or "")
                    elif pid == "legacy-fallback":
                        provider["api_key"] = str(self.data["ai"].get("fallback_api_key") or "")
                    cleaned.append(provider)
                if not cleaned:
                    raise ValueError("At least one AI provider is required")
                self.data["ai"]["providers"] = cleaned
                # 主 AI(0 号)镜像到旧字段: 既有的测试端点与其余消费方不受影响。
                head = cleaned[0]
                if head.get("base_url"):
                    self.data["ai"]["base_url"] = head["base_url"]
                if head.get("model"):
                    self.data["ai"]["model"] = head["model"]
                self.data["ai"]["api_key"] = str(head.get("api_key") or "")
                self.data["ai"]["enabled"] = bool(head.get("enabled", True))
            for prompt_key, prompt_label in (
                ("follow_group_prompt", "follow group"),
                ("follow_translate_prompt", "follow translate"),
            ):
                if prompt_key in ai:
                    prompt_text = str(ai.get(prompt_key) or "").strip()
                    if len(prompt_text) > 8_000:
                        raise ValueError(f"AI {prompt_label} prompt is too long (max 8000 chars)")
                    self.data["ai"][prompt_key] = prompt_text
            if "quick_auto_default" in follow:
                self.data["follow"]["quick_auto_default"] = bool(follow.get("quick_auto_default"))
            if "requirements_default" in follow:
                requirements = sanitize_requirements(follow.get("requirements_default"))
                if requirements in {LEGACY_DEFAULT_FOLLOW_REQUIREMENTS, PREVIOUS_DEFAULT_FOLLOW_REQUIREMENTS}:
                    requirements = DEFAULT_FOLLOW_REQUIREMENTS
                self.data["follow"]["requirements_default"] = requirements or DEFAULT_FOLLOW_REQUIREMENTS
            if "opensubtitles_enabled" in subtitles:
                self.data["subtitles"]["opensubtitles_enabled"] = bool(subtitles.get("opensubtitles_enabled"))
            if "opensubtitles_base_url" in subtitles:
                self.data["subtitles"]["opensubtitles_base_url"] = self.validate_opensubtitles_base_url(
                    str(subtitles.get("opensubtitles_base_url") or "")
                )
            if bool(subtitles.get("clear_opensubtitles_api_key")):
                self.data["subtitles"]["opensubtitles_api_key"] = ""
            elif "opensubtitles_api_key" in subtitles:
                api_key = str(subtitles.get("opensubtitles_api_key") or "").strip()
                if api_key:
                    if len(api_key) > 4096:
                        raise ValueError("OpenSubtitles API key is too long")
                    self.data["subtitles"]["opensubtitles_api_key"] = api_key
            if "font_family" in subtitles:
                font_family = re.sub(r"[\x00-\x1f;{}]+", "", str(subtitles.get("font_family") or "")).strip()[:120]
                self.data["subtitles"]["font_family"] = font_family or "AutoBangumi CJK"
            aisubs = cast(dict[str, Any], payload.get("aisubs")) if isinstance(payload.get("aisubs"), dict) else {}
            if "enabled" in aisubs:
                self.data["aisubs"]["enabled"] = bool(aisubs.get("enabled"))
            if "providers" in aisubs:
                # 有序语音识别模型链(0 号=主模型): 清洗继承密钥后整表落库,
                # 并把 0 号镜像到顶层 provider/base_url/model/api_key 旧字段
                # (既有 resolve_config/签名/脱敏读路径不受影响)。清单存在时
                # 顶层三键补丁整体跳过, 避免「新卡片 + 旧顶层镜像」互相踩。
                raw_models = aisubs.get("providers")
                existing_models = self.data["aisubs"].get("providers")
                # 迁移种子: 首次从「顶层单模型 + 已存密钥」切到多模型清单时,
                # 顶层已存密钥归入第一张卡片(卡片显式密钥优先, 不受影响),
                # 否则首次保存就会把存量密钥抹掉。
                inherit_seed: list[Any] = []
                if isinstance(raw_models, list) and raw_models and isinstance(existing_models, list) and not existing_models:
                    first_card = raw_models[0] if isinstance(raw_models[0], dict) else {}
                    inherit_seed = [{"id": str(first_card.get("id") or ""),
                                     "api_key": str(self.data["aisubs"].get("api_key") or "")}]
                cleaned_models = sanitize_asr_model_entries(
                    raw_models, existing_models if isinstance(existing_models, list) and existing_models else inherit_seed)
                self.data["aisubs"]["providers"] = cleaned_models
                if cleaned_models:
                    head = cleaned_models[0]
                    self.data["aisubs"]["provider"] = str(head["provider"])
                    self.data["aisubs"]["base_url"] = str(head["base_url"])
                    self.data["aisubs"]["model"] = str(head["model"])
                    self.data["aisubs"]["api_key"] = str(head.get("api_key") or "")
            elif {"provider", "base_url", "model"} & aisubs.keys():
                asr_patch = dict(aisubs)
                if "provider" in asr_patch:
                    asr_provider = str(asr_patch["provider"] or DEFAULT_ASR_PROVIDER).strip().lower()
                    if asr_provider not in ASR_PROVIDER_DEFAULTS:
                        raise ValueError("语音识别 provider 目前支持 openrouter / elevenlabs")
                if "base_url" in asr_patch:
                    asr_base_url = str(asr_patch["base_url"] or "").strip()
                    if asr_base_url:
                        asr_patch["base_url"] = self.validate_asr_base_url(asr_base_url)
                if "model" in asr_patch:
                    asr_patch["model"] = re.sub(r"[\x00-\x1f\s]+", "", str(asr_patch["model"] or ""))[:120]
                asr_provider, asr_base_url, asr_model = asr_provider_values(self.data["aisubs"], asr_patch)
                self.data["aisubs"].update(provider=asr_provider, base_url=asr_base_url, model=asr_model)
            if bool(aisubs.get("clear_aisubs_api_key")):
                self.data["aisubs"]["api_key"] = ""
                self._sync_aisubs_head_api_key("")
            elif "aisubs_api_key" in aisubs or "api_key" in aisubs:
                api_key = str(aisubs.get("aisubs_api_key") or aisubs.get("api_key") or "").strip()
                if api_key and api_key != "***":
                    if len(api_key) > 4096:
                        raise ValueError("语音识别 API Key 过长")
                    self.data["aisubs"]["api_key"] = api_key
                    self._sync_aisubs_head_api_key(api_key)
            if "language" in aisubs:
                language = str(aisubs.get("language") or "ja").strip().lower()[:12]
                self.data["aisubs"]["language"] = language or "ja"
            for key, low, high, label, as_int in (
                ("segment_seconds", 60, 1800, "分段时长", True),
                ("overlap_seconds", 0.5, 5.0, "分段重叠", False),
                ("per_user_active_limit", 1, 20, "单用户任务上限", True),
                ("max_concurrent", 1, 4, "并发任务上限", True),
                ("request_timeout", 30, 1800, "请求超时", True),
                ("max_retries", 0, 6, "重试次数", True),
                ("translate_batch_size", 8, 60, "翻译批次大小", True),
            ):
                if key in aisubs:
                    try:
                        number = float(aisubs.get(key) or 0)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"语音识别{label}必须是数字") from exc
                    if not low <= number <= high:
                        raise ValueError(f"语音识别{label}超出范围（{low} ~ {high}）")
                    self.data["aisubs"][key] = int(number) if as_int else round(number, 2)
            if "font_family" in aisubs:
                self.data["aisubs"]["font_family"] = sanitize_font_family(
                    aisubs.get("font_family"), DEFAULT_FONT_FAMILY)
            if "fonts" in aisubs:
                if not isinstance(aisubs.get("fonts"), dict):
                    raise ValueError("字幕字体按语言配置格式错误")
                self.data["aisubs"]["fonts"] = sanitize_fonts(aisubs.get("fonts"))
            hardsub = cast(dict[str, Any], payload.get("hardsub")) if isinstance(payload.get("hardsub"), dict) else {}
            if "enabled" in hardsub:
                self.data["hardsub"]["enabled"] = bool(hardsub.get("enabled"))
            if "use_gpu" in hardsub:
                use_gpu = str(hardsub.get("use_gpu") or "auto").strip().lower()
                if use_gpu not in ("auto", "off"):
                    raise ValueError("画面翻译 GPU 策略只支持 auto / off")
                self.data["hardsub"]["use_gpu"] = use_gpu
            if "detect_language" in hardsub:
                language = str(hardsub.get("detect_language") or "japan").strip().lower()[:12]
                self.data["hardsub"]["detect_language"] = language or "japan"
            for key, low, high, label, as_int in (
                ("scan_stride", 6, 96, "初筛抽样间隔", True),
                ("text_score", 0.3, 0.95, "识别置信度阈值", False),
                ("min_box_height", 6, 120, "最小文字框高度", True),
            ):
                if key in hardsub:
                    try:
                        number = float(hardsub.get(key) or 0)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"画面翻译{label}必须是数字") from exc
                    if not low <= number <= high:
                        raise ValueError(f"画面翻译{label}超出范围（{low} ~ {high}）")
                    self.data["hardsub"][key] = int(number) if as_int else round(number, 2)
            if "font_family" in hardsub:
                self.data["hardsub"]["font_family"] = sanitize_font_family(
                    hardsub.get("font_family"), DEFAULT_FONT_FAMILY)
            if "fonts" in hardsub:
                if not isinstance(hardsub.get("fonts"), dict):
                    raise ValueError("画面翻译字体配置必须是对象")
                self.data["hardsub"]["fonts"] = sanitize_fonts(hardsub.get("fonts"))
            if "enabled" in danmaku:
                self.data["danmaku"]["enabled"] = bool(danmaku.get("enabled"))
            if "app_id" in danmaku:
                app_id = re.sub(r"[^0-9A-Za-z_-]+", "", str(danmaku.get("app_id") or ""))[:80]
                self.data["danmaku"]["app_id"] = app_id
            for key in ("app_secret_1", "app_secret_2"):
                if bool(danmaku.get(f"clear_{key}")):
                    self.data["danmaku"][key] = ""
                elif key in danmaku:
                    secret = str(danmaku.get(key) or "").strip()
                    if secret:
                        if len(secret) > 512:
                            raise ValueError("Dandanplay application secret is too long")
                        self.data["danmaku"][key] = secret
            # 个人 API Token(发送弹幕): 与应用密钥同款只写不读语义。
            if bool(danmaku.get("clear_user_token")):
                self.data["danmaku"]["user_token"] = ""
            elif "user_token" in danmaku:
                user_token = str(danmaku.get("user_token") or "").strip()
                if user_token:
                    if len(user_token) > 512:
                        raise ValueError("Dandanplay personal token is too long")
                    self.data["danmaku"]["user_token"] = user_token
            if "username" in danmaku:
                self.data["danmaku"]["username"] = re.sub(r"[\x00-\x1f]+", "", str(danmaku.get("username") or "")).strip()[:80]
            if "version" in danmaku:
                version = re.sub(r"[^0-9A-Za-z._-]+", "", str(danmaku.get("version") or ""))[:32]
                self.data["danmaku"]["version"] = version or "1.0"
            if "qb_url" in services:
                self.data["services"]["qb_url"] = self.validate_optional_http_url(str(services.get("qb_url") or ""), "qB URL")
            if "qb_username" in services:
                self.data["services"]["qb_username"] = str(services.get("qb_username") or "").strip()[:120]
            if bool(services.get("clear_qb_password")):
                self.data["services"]["qb_password"] = ""
            elif "qb_password" in services:
                password = str(services.get("qb_password") or "")
                if password:
                    if len(password) > 4096:
                        raise ValueError("qB password is too long")
                    self.data["services"]["qb_password"] = password
            if "email_smtp_host" in services:
                self.data["services"]["email_smtp_host"] = str(services.get("email_smtp_host") or "").strip()[:253]
            if "email_smtp_port" in services:
                try:
                    port = int(services.get("email_smtp_port") or 0)
                except (TypeError, ValueError) as exc:
                    raise ValueError("SMTP port must be a number") from exc
                if not 0 <= port <= 65535:
                    raise ValueError("SMTP port out of range")
                self.data["services"]["email_smtp_port"] = port
            if "email_smtp_username" in services:
                self.data["services"]["email_smtp_username"] = str(services.get("email_smtp_username") or "").strip()[:254]
            if "email_smtp_security" in services:
                security = str(services.get("email_smtp_security") or "ssl").strip().lower()
                if security not in ("ssl", "starttls", "none"):
                    raise ValueError("SMTP security must be ssl/starttls/none")
                self.data["services"]["email_smtp_security"] = security
            if "email_from_name" in services:
                self.data["services"]["email_from_name"] = re.sub(r"[\x00-\x1f]+", "", str(services.get("email_from_name") or "")).strip()[:120]
            if "email_from_address" in services:
                from_address = str(services.get("email_from_address") or "").strip().lower()[:254]
                # 地址经 formataddr 进入 From 头(安全扫描 2026-10-26 SEC-10):
                # 空白/控制字符是头注入面, 整体拒绝而不是静默清洗。
                if from_address and any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in from_address):
                    raise ValueError("发件地址不能包含空白或控制字符")
                self.data["services"]["email_from_address"] = from_address
            if "email_smtp_password" in services:
                # 与 qB 密码同语义: 留空提交表示不修改, 不清空已存凭据。
                smtp_password = str(services.get("email_smtp_password") or "")
                if smtp_password:
                    if len(smtp_password) > 4096:
                        raise ValueError("SMTP password is too long")
                    self.data["services"]["email_smtp_password"] = smtp_password
            if "auto_backfill_enabled" in services:
                self.data["services"]["auto_backfill_enabled"] = bool(services.get("auto_backfill_enabled"))
            if "subscription_engine_enabled" in services:
                self.data["services"]["subscription_engine_enabled"] = bool(services.get("subscription_engine_enabled"))
            if "subscription_engine_dry_run" in services:
                self.data["services"]["subscription_engine_dry_run"] = bool(services.get("subscription_engine_dry_run"))
            if "rss_poll_interval_seconds" in services:
                try:
                    interval = int(cast(Any, services.get("rss_poll_interval_seconds")))
                except (TypeError, ValueError) as exc:
                    raise ValueError("RSS poll interval must be an integer") from exc
                if not 300 <= interval <= 86400:
                    raise ValueError("RSS poll interval must be between 300 and 86400 seconds")
                self.data["services"]["rss_poll_interval_seconds"] = interval
            if "auto_refresh_download" in services:
                self.data["services"]["auto_refresh_download"] = bool(services.get("auto_refresh_download"))
            if "agent_auto_scrape_review" in services:
                self.data["services"]["agent_auto_scrape_review"] = bool(services.get("agent_auto_scrape_review"))
            if "downloads_host" in services:
                self.data["services"]["downloads_host"] = self.validate_optional_path(str(services.get("downloads_host") or ""), "NAS download path")
            if "downloader_path" in services:
                self.data["services"]["downloader_path"] = self.validate_optional_path(str(services.get("downloader_path") or ""), "qB save path")
            if "post_seed_transcode_enabled" in services:
                self.data["services"]["post_seed_transcode_enabled"] = bool(services.get("post_seed_transcode_enabled"))
            if "post_seed_transcode_ratio" in services:
                try:
                    ratio = float(cast(Any, services.get("post_seed_transcode_ratio")))
                except (TypeError, ValueError) as exc:
                    raise ValueError("qB maximum sharing ratio must be a number") from exc
                if not 0.1 <= ratio <= 1000:
                    raise ValueError("qB maximum sharing ratio must be between 0.1 and 1000")
                self.data["services"]["post_seed_transcode_ratio"] = round(ratio, 3)
            if "quark_enabled" in services:
                self.data["services"]["quark_enabled"] = bool(services.get("quark_enabled"))
            if "quark_web_cookie" in services:
                self.data["services"]["quark_web_cookie"] = str(services.get("quark_web_cookie") or "")
            if "quark_openlist_admin_password" in services or "quark_openlist_clear_admin_password" in services:
                # 管理密码只落 0600 密钥文件, 不进设置存储; 留空提交=保留,
                # 显式 quark_openlist_clear_admin_password 才删除。
                ol_password = str(services.get("quark_openlist_admin_password") or "")
                if "quark_openlist_clear_admin_password" in services and not ol_password:
                    self.secret_store.delete()
                    self.data["services"]["quark_openlist_admin_password_set"] = False
                elif ol_password:
                    if len(ol_password) > 4096:
                        raise ValueError("OpenList admin password is too long")
                    self.secret_store.write(ol_password)
                    self.data["services"]["quark_openlist_admin_password_set"] = True
            if "quark_openlist_base" in services:
                self.data["services"]["quark_openlist_base"] = self.validate_optional_http_url(
                    str(services.get("quark_openlist_base") or ""), "OpenList URL"
                )
            if "quark_openlist_admin_username" in services:
                self.data["services"]["quark_openlist_admin_username"] = re.sub(r"[\x00-\x1f]+", "", str(services.get("quark_openlist_admin_username") or "")).strip()[:120]
            for wd_key in ("quark_webdav_base", "quark_webdav_user", "quark_webdav_password"):
                if wd_key in services:
                    self.data["services"][wd_key] = str(services.get(wd_key) or "")
            for tv_key in ("quark_tv_refresh_token", "quark_tv_device_id", "quark_tv_query_token"):
                if tv_key in services:
                    self.data["services"][tv_key] = str(services.get(tv_key) or "")
            # Retired scheduler controls are accepted for old clients and ignored.
            rotate_pikpak_window(self.data["services"], services)
            for key in ("pikpak_enabled", "pikpak_rolling_enabled"):
                if key in services:
                    self.data["services"][key] = services[key]
            if "pikpak_stalled_hours" in services:
                try:
                    pikpak_hours = float(cast(Any, services.get("pikpak_stalled_hours")))
                except (TypeError, ValueError) as exc:
                    raise ValueError("pikpak stalled hours must be a number") from exc
                if not 1 <= pikpak_hours <= 24 * 30:
                    raise ValueError("pikpak stalled hours must be between 1 and 720 hours")
                self.data["services"]["pikpak_stalled_hours"] = round(pikpak_hours, 3)
            if "pikpak_daily_traffic_gb" in services:
                try:
                    pikpak_quota = float(cast(Any, services.get("pikpak_daily_traffic_gb")))
                except (TypeError, ValueError) as exc:
                    raise ValueError("pikpak daily traffic quota must be a number") from exc
                if not 0 <= pikpak_quota <= 100_000:
                    raise ValueError("pikpak daily traffic quota must be between 0 and 100000 GB (0 = unlimited)")
                self.data["services"]["pikpak_daily_traffic_gb"] = round(pikpak_quota, 2)
            if "tmdb_enabled" in metadata:
                self.data["metadata"]["tmdb_enabled"] = bool(metadata.get("tmdb_enabled"))
            if "tmdb_base_url" in metadata:
                base_url = self.validate_optional_http_url(str(metadata.get("tmdb_base_url") or ""), "TMDB URL")
                parsed = urllib.parse.urlparse(base_url)
                if parsed.scheme != "https" or parsed.netloc.lower() != "api.themoviedb.org":
                    raise ValueError("TMDB URL 必须为 https://api.themoviedb.org/3")
                self.data["metadata"]["tmdb_base_url"] = base_url
            if bool(metadata.get("clear_tmdb_bearer_token")):
                self.data["metadata"]["tmdb_bearer_token"] = ""
            elif "tmdb_bearer_token" in metadata:
                token = str(metadata.get("tmdb_bearer_token") or "").strip()
                if token:
                    if len(token) > 4096:
                        raise ValueError("TMDB Bearer Token 过长")
                    self.data["metadata"]["tmdb_bearer_token"] = token
            if "default_source_priority" in metadata:
                raw_priority = metadata.get("default_source_priority")
                if not isinstance(raw_priority, list):
                    raise ValueError("元数据来源优先级无效")
                priority = [str(item) for item in raw_priority if str(item) in {"bangumi", "tmdb"}]
                if len(priority) != len(set(priority)) or not priority:
                    raise ValueError("元数据来源优先级无效")
                self.data["metadata"]["default_source_priority"] = priority
        self.save()
        result = self.public_payload()
        incoming_services = payload.get("services")
        if isinstance(incoming_services, dict) and any(key in incoming_services for key in DEPRECATED_FIELDS):
            result["deprecated_fields"] = list(DEPRECATED_FIELDS)
        return result


def build_test_ai_settings(current: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    settings = copy.deepcopy(current)
    ai = settings.setdefault("ai", {})
    incoming = cast(dict[str, Any], payload.get("ai")) if isinstance(payload.get("ai"), dict) else {}
    if "providers" in incoming:
        class DraftSettings(AppSettingsStore):
            def save(self) -> None:
                pass

            def public_payload(self) -> dict[str, Any]:
                # Validation only: no filesystem-backed public status is needed.
                return {}
        draft = object.__new__(DraftSettings)
        draft.data = settings
        draft.lock = threading.Lock()
        draft.update_from_payload({"ai": incoming})
        return draft.data
    if "enabled" in incoming:
        ai["enabled"] = bool(incoming.get("enabled"))
    if "base_url" in incoming:
        base_url = str(incoming.get("base_url") or DEFAULT_AI_BASE_URL).strip().rstrip("/")
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("AI base_url must be an http(s) URL")
        if len(base_url) > 240:
            raise ValueError("AI base_url is too long")
        ai["base_url"] = base_url
    if "model" in incoming:
        model = re.sub(r"\s+", "", str(incoming.get("model") or ""))[:120]
        if not model:
            raise ValueError("AI model cannot be empty")
        ai["model"] = model
    if bool(incoming.get("clear_api_key")):
        ai["api_key"] = ""
    elif "api_key" in incoming:
        api_key = str(incoming.get("api_key") or "").strip()
        if api_key:
            if len(api_key) > 4096:
                raise ValueError("AI API key is too long")
            ai["api_key"] = api_key
    return settings
