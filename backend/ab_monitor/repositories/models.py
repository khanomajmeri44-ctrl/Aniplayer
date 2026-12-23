from __future__ import annotations

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class MetaEntry(Base):
    __tablename__ = "meta_entries"
    key: Mapped[str] = mapped_column(String(160), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class UserRecord(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    role: Mapped[str] = mapped_column(String(24), default="user")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    permissions_json: Mapped[str] = mapped_column(Text, default="[]")
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    session_epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    email: Mapped[str] = mapped_column(String(254), default="")
    email_push_enabled: Mapped[bool] = mapped_column(Boolean, default=False)


class DanmuCredential(Base):
    __tablename__ = "danmu_credentials"
    # save_auth rewrites its user snapshot; account deletion cleans this table
    # through delete_user_personal_state, independently of snapshot updates.
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    token: Mapped[str] = mapped_column(Text, nullable=False)


class AppSettingsRecord(Base):
    __tablename__ = "app_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class CacheEntry(Base):
    __tablename__ = "cache_entries"
    __table_args__ = (UniqueConstraint("namespace", "cache_key", name="uq_cache_namespace_key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    namespace: Mapped[str] = mapped_column(String(80), index=True)
    cache_key: Mapped[str] = mapped_column(String(512), index=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    expires_at: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)


class StatusSnapshot(Base):
    __tablename__ = "status_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    generated_at: Mapped[float] = mapped_column(Float, nullable=False)


class UserPreference(Base):
    __tablename__ = "user_preferences"
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class WorkerLease(Base):
    __tablename__ = "worker_leases"
    key: Mapped[str] = mapped_column(String(160), primary_key=True)
    owner: Mapped[str] = mapped_column(String(160), nullable=False)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False, index=True)


class ResumableUpload(Base):
    __tablename__ = "resumable_uploads"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    total_size: Mapped[int] = mapped_column(Integer, nullable=False)
    received_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunk_size: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="uploading", index=True)
    temp_path: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(64), index=True)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(120), index=True)
    resource: Mapped[str] = mapped_column(String(255), default="")
    details_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[float] = mapped_column(Float, index=True)


class QrLoginTicket(Base):
    __tablename__ = "qr_login_tickets"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    secret_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="pending", index=True)
    approved_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    requester_device: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    approved_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    consumed_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class MediaRoot(Base):
    __tablename__ = "media_roots"
    __table_args__ = (
        Index(
            "uq_media_roots_single_primary",
            "is_primary",
            unique=True,
            sqlite_where=text("is_primary = 1"),
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    mount_type: Mapped[str] = mapped_column(String(16), nullable=False, default="local")
    host_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    downloader_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    smb_server: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    smb_share: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    smb_vers: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    layout_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="auto")
    scan_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=21600)
    recursive_depth: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    source_priority_json: Mapped[str] = mapped_column(Text, nullable=False, default='["bangumi","tmdb"]')
    metadata_language: Mapped[str] = mapped_column(String(24), nullable=False, default="zh-CN")
    ignore_patterns_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    llm_assist: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    scrape_sidecar: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    auto_scan_on_change: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending", index=True)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    scan_mount_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    scan_submounts_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    scan_write_token: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    scan_listing_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    last_scan_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    next_scan_at: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class MediaItem(Base):
    __tablename__ = "media_items"
    __table_args__ = (
        UniqueConstraint("root_id", "relative_path", name="uq_media_item_root_relative"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    root_id: Mapped[int] = mapped_column(ForeignKey("media_roots.id", ondelete="CASCADE"), index=True)
    library_key: Mapped[str] = mapped_column(String(80), nullable=False, unique=True, index=True)
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    folder_name: Mapped[str] = mapped_column(String(512), nullable=False)
    scrape_state: Mapped[str] = mapped_column(String(24), nullable=False, default="pending", index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    original_title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    normalized_title: Mapped[str] = mapped_column(String(512), nullable=False, default="", index=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    season: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    installment_kind: Mapped[str] = mapped_column(String(24), nullable=False, default="tv")
    bangumi_subject_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    tmdb_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    tmdb_media_type: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    imdb_id: Mapped[str] = mapped_column(String(24), nullable=False, default="", index=True)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    match_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    missing_scans: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_seen_at: Mapped[float] = mapped_column(Float, nullable=False)
    last_seen_at: Mapped[float] = mapped_column(Float, nullable=False)
    last_scraped_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class MediaFile(Base):
    __tablename__ = "media_files"
    __table_args__ = (
        UniqueConstraint("item_id", "relative_path", name="uq_media_file_item_relative"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("media_items.id", ondelete="CASCADE"), index=True)
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    filename: Mapped[str] = mapped_column(String(1024), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    mtime_ns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fingerprint: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    episode: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    season: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    episode_kind: Mapped[str] = mapped_column(String(24), nullable=False, default="tv")
    media_info_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    missing_scans: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_seen_at: Mapped[float] = mapped_column(Float, nullable=False)
    last_seen_at: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class InviteCode(Base):
    __tablename__ = "invite_codes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(24), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    permissions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    daily_traffic_limit_gb: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    max_uses: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    used_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)


class ScrapeCandidate(Base):
    __tablename__ = "scrape_candidates"
    __table_args__ = (
        UniqueConstraint("item_id", "provider", "provider_id", name="uq_scrape_candidate_provider"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("media_items.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    provider_id: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score: Mapped[float] = mapped_column(Float, nullable=False, default=0, index=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    llm_explanation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="pending", index=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class AgentThread(Base):
    __tablename__ = "agent_threads"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="active", index=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, index=True)


class AgentMessage(Base):
    __tablename__ = "agent_messages"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(
        ForeignKey("agent_threads.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    citations_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[float] = mapped_column(Float, nullable=False, index=True)


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        UniqueConstraint("owner_id", "action_key", name="uq_agent_run_owner_action"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(
        ForeignKey("agent_threads.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    action_key: Mapped[str] = mapped_column(String(240), nullable=False)
    job_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued", index=True)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default="retrieval_only")
    query: Mapped[str] = mapped_column(Text, nullable=False)
    intent_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    result_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    started_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    completed_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, index=True)


class SubscriptionBangumi(Base):
    __tablename__ = "subscription_bangumi"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    deleted: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    rss_link: Mapped[str] = mapped_column(Text, nullable=False, default="", index=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)


class SubscriptionRss(Base):
    __tablename__ = "subscription_rss"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    url: Mapped[str] = mapped_column(Text, nullable=False, default="", index=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)


class SubscriptionTorrent(Base):
    __tablename__ = "subscription_torrent"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    bangumi_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    rss_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)


class AgentExternalFollow(Base):
    __tablename__ = "agent_external_follows"
    __table_args__ = (
        UniqueConstraint("owner_id", "proposal_id", name="uq_agent_external_follow_proposal"),
        Index("ix_agent_external_follow_due", "status", "next_check_at"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    proposal_id: Mapped[str] = mapped_column(String(96), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    original_title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    bangumi_subject_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active", index=True)
    submitted_sources_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    last_checked_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    next_check_at: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, index=True)


class AgentTokenLimit(Base):
    __tablename__ = "agent_token_limits"
    owner_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    daily_limit: Mapped[int] = mapped_column(Integer)


class AgentTokenCharge(Base):
    __tablename__ = "agent_token_charges"
    __table_args__ = (Index("ix_agent_charge_day", "owner_id", "day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64))
    day: Mapped[str] = mapped_column(String(10))
    run_id: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(128))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    total_tokens: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[float] = mapped_column(Float)
