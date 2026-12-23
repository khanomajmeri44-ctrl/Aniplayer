from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class HealthPayload(BaseModel):
    ok: bool = True
    version: str
    time: str


class AuthCredentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class DanmakuDisplaySettings(BaseModel):
    show_scrolling: bool = True
    show_fixed: bool = True
    show_colored: bool = True
    scale_with_screen: bool = True
    display_area: float = Field(default=0.8, ge=0.25, le=1)
    density: Literal["sparse", "normal", "more", "dense"] = "normal"
    opacity: float = Field(default=0.8, ge=0.2, le=1)
    font_scale: float = Field(default=1, ge=0.6, le=1.6)
    speed: float = Field(default=1, ge=0.5, le=2)
    font_id: str = Field(default="", pattern=r"^(?:|[a-fA-F0-9]{16,24})$")


_HEX_COLOR_PATTERN = r"^#[0-9a-fA-F]{6}$"


SongSubtitlePosition = Literal[
    "top",
    "top-left",
    "top-right",
    "left-vertical",
    "right",
    "right-vertical",
    "bottom",
]


class SongSubtitleStyleSettings(BaseModel):
    """Per-track personalized style for OP / ED / insert song lyrics."""

    position: SongSubtitlePosition = "top"
    offset_x: float = Field(default=0.0, ge=-40.0, le=40.0)
    line_spacing: float = Field(default=1.32, ge=0.9, le=2.2)
    text_color: str = Field(default="#FFF6EB", pattern=_HEX_COLOR_PATTERN)
    edge_color: str = Field(default="#1E528A", pattern=_HEX_COLOR_PATTERN)
    edge_width: float = Field(default=2.5, ge=0.5, le=4.0)
    size_scale: float = Field(default=1.0, ge=0.6, le=1.5)
    italic: bool = True
    italic_translation: bool = False
    fade: bool = True
    bg_color: str = Field(default="#141824", pattern=_HEX_COLOR_PATTERN)
    bg_opacity: float = Field(default=0.0, ge=0.0, le=0.85)


class SubtitleStyleSettings(BaseModel):
    """Per-account personalized subtitle display settings synced across Web & mobile."""

    preset: Literal["classic", "shadow", "light_blue", "warm_gold", "plum", "box", "custom"] = "classic"
    font_preset: Literal["default", "sans", "rounded", "serif", "mono"] = "default"
    font_id: str = Field(default="", pattern=r"^(?:|[a-fA-F0-9]{16,24}|system:[a-z0-9_-]{1,24})$")
    size_percent: float = Field(default=100.0, ge=55.0, le=200.0)
    line_percent: float = Field(default=90.0, ge=10.0, le=95.0)
    offset_x: float = Field(default=0.0, ge=-40.0, le=40.0)
    font_weight: Literal["normal", "medium", "bold"] = "medium"
    italic: bool = False
    text_color: str = Field(default="#FFFFFF", pattern=_HEX_COLOR_PATTERN)
    text_opacity: float = Field(default=1.0, ge=0.35, le=1.0)
    edge_style: Literal["outline", "shadow", "raised", "depressed", "none"] = "outline"
    edge_color: str = Field(default="#0A0C10", pattern=_HEX_COLOR_PATTERN)
    edge_opacity: float = Field(default=0.92, ge=0.0, le=1.0)
    edge_width: float = Field(default=2.0, ge=0.5, le=4.0)
    bg_color: str = Field(default="#0E1218", pattern=_HEX_COLOR_PATTERN)
    bg_opacity: float = Field(default=0.0, ge=0.0, le=0.9)
    letter_spacing: float = Field(default=0.02, ge=-0.05, le=0.25)
    line_height: float = Field(default=1.35, ge=1.1, le=1.8)
    op_style: SongSubtitleStyleSettings | None = None
    ed_style: SongSubtitleStyleSettings | None = None
    lyric_style: SongSubtitleStyleSettings | None = None


class ManualRssPreferences(BaseModel):
    """Per-account habits for manually adding an RSS subscription."""

    requirements: str = Field(default="", max_length=2000)
    filters: list[str] = Field(default_factory=list, max_length=16)
    download_existing: bool = True

    @field_validator("filters")
    @classmethod
    def _clean_filters(cls, value: list[str]) -> list[str]:
        cleaned = [str(item).strip()[:80] for item in value if str(item).strip()]
        return cleaned[:16]


class PreferencePatch(BaseModel):
    status_filter: Literal["all", "ongoing", "completed"] | None = None
    mine_only: bool | None = None
    library_sort: Literal["default", "title", "rating", "updated", "watched"] | None = None
    density: Literal["compact", "comfortable"] | None = None
    follow_quick_auto: bool | None = None
    library_minimal_cards: bool | None = None
    ui_font: str | None = Field(default=None, max_length=64)
    ui_font_scale: float | None = Field(default=None, ge=0.85, le=1.3)
    # B1 全栈 i18n:界面语言(账号级偏好;设备级快照由前端维护)。
    ui_language: Literal["zh-Hans", "zh-Hant", "ja", "en"] | None = None
    # B1 跨标签页换号防线:与已认证账号比对,不随偏好持久化(路由层弹出)。
    expected_user_id: str | None = Field(default=None, max_length=64)
    last_discover_day: str | None = Field(default=None, max_length=8)
    danmaku_enabled: bool | None = None
    danmaku_settings: DanmakuDisplaySettings | None = None
    subtitle_style: SubtitleStyleSettings | None = None
    song_badge_enabled: bool | None = None
    # 右上角 OP/ED/剧中曲气泡持续时间(秒): 0=不自动消失, 5..120=自动消失秒数, 缺省由前端默认 10 秒。
    song_badge_duration_sec: int | None = None
    player_volume: float | None = Field(default=None, ge=0, le=1)
    player_muted: bool | None = None
    player_client_transcode: bool | None = Field(default=None, strict=True)
    player_playback_mode: Literal["auto", "data-saver", "original", "manual"] | None = None
    series_installments: dict[str, int] | None = Field(default=None, max_length=256)
    episode_sources: dict[str, str] | None = Field(default=None, max_length=2000)
    manual_rss: ManualRssPreferences | None = None

    @field_validator("song_badge_duration_sec")
    @classmethod
    def _validate_song_badge_duration_sec(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("song_badge_duration_sec 必须是整数")
        if value == 0 or 5 <= value <= 120:
            return int(value)
        raise ValueError("song_badge_duration_sec 仅支持 0（不自动消失）或 5~120 秒")


class LibraryManualMetadata(BaseModel):
    """手动刮削覆盖: 空/0 值语义 = 清除该字段, 缺省 = 不改动。"""
    bangumi_subject_id: int | None = Field(default=None, ge=0, le=999999999)
    title: str | None = Field(default=None, max_length=256)
    original_title: str | None = Field(default=None, max_length=256)
    year: int | None = Field(default=None, ge=0, le=2100)
    clear_cover: bool = False


class InviteCreate(BaseModel):
    permissions: list[str] = Field(default_factory=list, max_length=64)
    daily_traffic_limit_gb: float = Field(default=0, ge=0, le=10000)
    max_uses: int = Field(default=1, ge=0, le=1000)
    # 0 = 永久有效; 上限 9999 天。名称与自定义号码可选: 留空由服务端随机生成。
    expires_days: int = Field(default=7, ge=0, le=9999)
    name: str | None = Field(default=None, max_length=40)
    code: str | None = Field(default=None, max_length=24, pattern=r"^[A-Za-z0-9]{3,8}(?:-[A-Za-z0-9]{3,8}){0,3}$")


class InviteRegisterCodeRequest(BaseModel):
    invite_code: str = Field(min_length=4, max_length=24)
    email: str = Field(min_length=3, max_length=254)


class InviteRegisterRequest(InviteRegisterCodeRequest):
    code: str = Field(min_length=4, max_length=8)
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=8, max_length=128)


MediaProvider = Literal["bangumi", "tmdb"]


def _default_media_sources() -> list[MediaProvider]:
    return ["bangumi", "tmdb"]


class MediaRootCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    host_path: str = Field(min_length=1, max_length=2048)
    downloader_path: str = Field(default="", max_length=2048)
    is_primary: bool = False
    enabled: bool = True
    layout_mode: Literal["auto", "library", "single"] = "auto"
    scan_interval_seconds: int = Field(default=21600, ge=0, le=31_536_000)
    recursive_depth: int = Field(default=5, ge=1, le=16)
    source_priority: list[MediaProvider] = Field(default_factory=_default_media_sources, max_length=2)
    metadata_language: str = Field(default="zh-CN", min_length=2, max_length=24)
    ignore_patterns: list[str] = Field(default_factory=list, max_length=100)
    llm_assist: bool = True
    scrape_sidecar: bool = False
    auto_scan_on_change: bool = True


class MediaRootPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    host_path: str | None = Field(default=None, min_length=1, max_length=2048)
    downloader_path: str | None = Field(default=None, max_length=2048)
    is_primary: bool | None = None
    enabled: bool | None = None
    layout_mode: Literal["auto", "library", "single"] | None = None
    scan_interval_seconds: int | None = Field(default=None, ge=0, le=31_536_000)
    recursive_depth: int | None = Field(default=None, ge=1, le=16)
    source_priority: list[MediaProvider] | None = Field(default=None, max_length=2)
    metadata_language: str | None = Field(default=None, min_length=2, max_length=24)
    ignore_patterns: list[str] | None = Field(default=None, max_length=100)
    llm_assist: bool | None = None
    scrape_sidecar: bool | None = None
    auto_scan_on_change: bool | None = None


class EmailCodeRequest(BaseModel):
    email: str = Field(min_length=6, max_length=254)


class EmailVerifyRequest(BaseModel):
    email: str = Field(min_length=6, max_length=254)
    code: str = Field(min_length=6, max_length=6)


class EmailPushToggle(BaseModel):
    enabled: bool


class MediaRootSmbCreate(BaseModel):
    """Create a media root backed by an app-managed SMB (CIFS) connection.

    Carries the same scan/metadata settings as a local root so the SMB flow
    can mirror the plain-directory form one-to-one.
    """

    name: str = Field(min_length=1, max_length=120)
    server: str = Field(min_length=1, max_length=255)
    share: str = Field(min_length=1, max_length=255)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=128)
    domain: str = Field(default="", max_length=64)
    vers: str = Field(default="auto", max_length=24)
    downloader_path: str = Field(default="", max_length=2048)
    enabled: bool = True
    layout_mode: Literal["auto", "library", "single"] = "auto"
    scan_interval_seconds: int = Field(default=21600, ge=0, le=31_536_000)
    recursive_depth: int = Field(default=5, ge=1, le=16)
    metadata_language: str = Field(default="zh-CN", min_length=2, max_length=24)
    llm_assist: bool = True
    source_priority: list[MediaProvider] | None = None
    ignore_patterns: list[str] = Field(default_factory=list, max_length=100)
    scrape_sidecar: bool = False
    auto_scan_on_change: bool = True
    make_primary: bool = False


class SmbCredentialsUpdate(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=128)
    domain: str = Field(default="", max_length=64)


class SmbShareListRequest(BaseModel):
    """Enumerate disk shares of an SMB server before saving the root."""

    server: str = Field(min_length=1, max_length=255)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(default="", max_length=128)
    domain: str = Field(default="", max_length=64)


class ScrapeReviewResolve(BaseModel):
    action: Literal["accept", "ignore", "rescrape"]
    candidate_id: int | None = Field(default=None, gt=0)
    provider: Literal["bangumi", "tmdb"] | None = None
    provider_id: str | None = Field(default=None, max_length=80)


class SeriesReviewResolve(BaseModel):
    same_series: bool


class DanmakuMatchRequest(BaseModel):
    episode_kind: Literal["tv", "sp"] = "tv"
    bangumi_id: int = Field(gt=0)
    episode: float = Field(ge=0, le=100_000)
    file: int = Field(default=0, ge=0, le=100)
    episode_id: int = Field(gt=0)


class DanmakuRefreshRequest(BaseModel):
    episode_kind: Literal["tv", "sp"] = "tv"
    bangumi_id: int = Field(gt=0)
    episode: float = Field(ge=0, le=100_000)
    file: int = Field(default=0, ge=0, le=100)


class DanmuPlayMatchRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    episode: float = Field(ge=0, le=100_000)
    bangumi_id: int | None = Field(default=None, gt=0)
    file: int | None = Field(default=None, ge=0)
    episode_kind: Literal["tv", "sp"] = "tv"


class DanmuPlaySendRequest(BaseModel):
    episode_id: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=100)
    mode: int = Field(default=0, ge=0, le=2)
    color: int = Field(default=0xFFFFFF, ge=0, le=0xFFFFFF)
    position: float = Field(default=0, ge=0)


class SubscriptionRequest(BaseModel):
    mikan_bangumi_id: int = Field(gt=0)
    subgroup_id: int | None = Field(default=None, gt=0)
    filters: list[str] = Field(default_factory=list, max_length=40)
    quick_auto: bool = True
    requirements: str = Field(default="", max_length=2000)
    dry_run: bool = False
    allow_duplicate: bool = False
    display_title: str = Field(default="", max_length=160)
    client_action_key: str = Field(default="", max_length=240)


class ManualRssRequest(ManualRssPreferences):
    url: str = Field(min_length=8, max_length=2048)
    title: str = Field(default="", max_length=160)
    group_name: str = Field(default="", max_length=120)
    # 0 = 自动识别季度, 前端预览后回填检测结果。
    season: int = Field(default=0, ge=0, le=99)
    dry_run: bool = False


class ManualRssUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=160)
    group_name: str | None = Field(default=None, max_length=120)
    season: int | None = Field(default=None, ge=1, le=99)
    filters: list[str] | None = Field(default=None, max_length=16)

    @field_validator("filters")
    @classmethod
    def _clean_filters(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [str(item).strip()[:80] for item in value if str(item).strip()]
        return cleaned[:16]


class JobAction(BaseModel):
    job_id: str = Field(min_length=3, max_length=128)
    action: Literal["cancel", "delete"]


class QbConnectionTest(BaseModel):
    # 全部可选: 留空的字段回落到已保存的 services 配置(qb 语义, 空密码=不修改)。
    qb_url: str = Field(default="", max_length=512)
    qb_username: str = Field(default="", max_length=254)
    qb_password: str = Field(default="", max_length=4096)


class UploadCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    total_size: int = Field(gt=0, le=256 * 1024 * 1024 * 1024)
    metadata: dict[str, Any] = Field(default_factory=dict)


class UploadComplete(BaseModel):
    metadata: dict[str, Any] = Field(default_factory=dict)


class WatchProgressUpdate(BaseModel):
    bangumi_id: int = Field(gt=0)
    episode: float = Field(ge=0)
    file: int = Field(default=0, ge=0, le=100)
    # SP 与正片共用集号: kind 隔离进度键(缺省 tv 兼容旧客户端)。
    episode_kind: str = Field(default="tv", pattern="^(tv|sp)$")
    position: float = Field(ge=0, le=24 * 60 * 60)
    duration: float = Field(default=0, ge=0, le=24 * 60 * 60)
    # 客户端进度事件时间, 墙钟毫秒. 提供时服务端做原子冲突判断:
    # 仅当本地修订新于已存记录时才落库, 防跨设备 GET/PUT 竞争.
    revision: int | None = Field(default=None, ge=0, le=9_007_199_254_740_991)


class BgmSessionUpload(BaseModel):
    """客户端在 WebView 完成 bgm 登录后上传的网页会话; 服务端按 AniPlayer
    账号存储, 同一账号的所有设备共享绑定。cookie 只落库, 不写日志。
    """

    cookie: str = Field(min_length=1, max_length=8192)
    ua: str = Field(default="", max_length=512)


class BgmCommentPost(BaseModel):
    """发表章节吐槽: 正文必填; bgm 会话取服务端存储的账号绑定。"""

    content: str = Field(min_length=1, max_length=4000)


class BgmSubjectRate(BaseModel):
    """番剧评分: 1-10 分 + 可选短评, 以用户 bgm 会话发表到 bangumi 对应条目。

    interest 为收藏状态(wish 想看/do 在看/collect 看过/...): bgm 的评分依附于
    收藏条目, 未收藏时评分会顺带创建该收藏。
    """

    rating: int = Field(ge=1, le=10)
    comment: str = Field(default="", max_length=2000)
    interest: Literal["wish", "do", "collect", "on_hold", "dropped"] = "collect"


class NotificationRead(BaseModel):
    """追番新集通知已读: 传 ids 标记指定条目, mark_all=true 全部标记。"""

    ids: list[str] = Field(default_factory=list, max_length=100)
    mark_all: bool = False


class PushRegister(BaseModel):
    """厂商推送 regId 注册: provider=xiaomi|oppo|vivo。"""

    provider: Literal["xiaomi", "oppo", "vivo"]
    reg_id: str = Field(min_length=4, max_length=512)


class PushConfigPatch(BaseModel):
    """厂商推送密钥配置: 厂商名 → 字段; 空串/缺省保留旧值, null 清除。"""

    xiaomi: dict[str, str | None] | None = None
    oppo: dict[str, str | None] | None = None
    vivo: dict[str, str | None] | None = None


class WatchRoomCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    title: str = Field(default="", max_length=160)
    bangumi_id: int = Field(gt=0)
    episode: float = Field(ge=0, le=100_000)
    file: int = Field(default=0, ge=0, le=100)
    episode_kind: Literal["tv", "sp"] = "tv"


class WatchRoomMove(BaseModel):
    bangumi_id: int = Field(gt=0)
    episode: float = Field(ge=0, le=100_000)
    file: int = Field(default=0, ge=0, le=100)
    title: str | None = Field(default=None, max_length=160)
    episode_kind: Literal["tv", "sp"] = "tv"


class GuestAccessUpdate(BaseModel):
    enabled: bool


class QrLoginCredentials(BaseModel):
    ticket: str = Field(pattern=r"^[A-Za-z0-9_-]{20,64}$")
    secret: str = Field(pattern=r"^[A-Za-z0-9_-]{32,96}$")


class AgentThreadCreate(BaseModel):
    title: str = Field(default="", max_length=160)


class AgentMessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    client_action_key: str = Field(default="", max_length=240)
    local_search: bool = True


class AgentDiscoverRequest(AgentMessageCreate):
    thread_id: str = Field(default="", max_length=64)
    # 会话附图(data URL, 前端已压缩); 仅在模型支持图片输入时由前端展示入口。
    images: list[str] = Field(default_factory=list, max_length=8)


class QuarkAgentLogin(BaseModel):
    code: str


class QuarkTvPoll(BaseModel):
    session_id: str = Field(default="", max_length=64)


class QuarkPageCodeLogin(BaseModel):
    page_code: str
    authorize_url: str = ""


class QuarkCookieLogin(BaseModel):
    cookie: str


class PikPakBind(BaseModel):
    # 账号密码与 refresh_token 二选一: 账号密码登录可能被 PikPak
    # 风控拦下要求人机验证, 此时可直接粘贴 refresh_token 绑定。
    username: str = Field(default="", max_length=254)
    password: str = Field(default="", max_length=4096)
    refresh_token: str = Field(default="", max_length=4096)


class AgentActionConfirm(BaseModel):
    run_id: str = Field(min_length=8, max_length=64)
    proposal_id: str = Field(min_length=8, max_length=96)
