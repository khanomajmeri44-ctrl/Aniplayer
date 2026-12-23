import type { AgentUiDocument, AgentUiStream } from "./agentUi";

import type { EpisodeDownloadFields } from "./lib/episodeDownloadFields";
export type Permission = string;

export interface User {
  id: string;
  username: string;
  role: "admin" | "user" | "guest";
  enabled: boolean;
  permissions: Permission[];
  is_admin: boolean;
  daily_traffic_limit_gb?: number;
  daily_traffic_used_bytes?: number;
  daily_traffic_date?: string;
}

export interface AuthState {
  ok: boolean;
  initialized: boolean;
  authenticated: boolean;
  user: User | null;
  /** 当前登录账户绑定的邮箱(全量, 仅本人可见)。 */
  email?: string;
  permissions?: Array<{ id: string; label: string; permissions: Array<{ id: string; label: string; description: string }> }>;
}

export interface QrLoginCredentials {
  ticket: string;
  secret: string;
}

export interface QrLoginTicket extends QrLoginCredentials {
  ok: boolean;
  device: string;
  expires_at: number;
}

export interface QrLoginStatus {
  ok: boolean;
  state: "pending" | "approved" | "authenticated";
  device?: string;
  expires_at?: number;
  user?: User;
}

export type EpisodeState = "complete" | "downloading" | "incomplete" | "missing" | "upcoming" | "not_aired" | "unknown";

export interface DownloadProgress {
  ratio: number;
  percent: number;
  total_size: number;
  completed_size: number;
  download_speed: number;
  eta_seconds?: number | null;
  label?: string;
}

export interface QbTaskSummary {
  hash?: string;
  name?: string;
  state?: string;
  progress?: number;
  size?: number;
  completed?: number;
  dlspeed?: number;
  num_seeds?: number;
  num_leechs?: number;
  priority?: number;
  save_path?: string;
  content_path?: string;
}

export interface EpisodeDownloadStatus extends EpisodeDownloadFields {
  ok: boolean;
  bangumi_id: number;
  episode: number;
  status: EpisodeState;
  playable?: boolean;
  progress: DownloadProgress;
  updated_at: string;
  stage?: string;
  stage_label?: string;
  qb_state?: string;
  primary_qb_hash?: string | null;
  qb_tasks?: QbTaskSummary[];
  source?: "live" | "snapshot";
  can_retry_download?: boolean;
  retry_source_url?: string;
  retry_source_hash?: string;
  retry_torrent_id?: number;
}

export interface EpisodeStatus {
  episode: number;
  display_episode?: number;
  official_episode?: number | null;
  episode_kind?: "tv" | "sp";
  episode_key?: string;
  status: EpisodeState;
  status_text?: string;
  /** B2 目录码: 细粒度中立状态(downloaded/checking/not_aired/...), 前端按 catalog.status.* 渲染;
   * 缺省(旧后端)回退 status_text。 */
  status_code?: string;
  official_airdate?: string | null;
  tooltip?: string;
  /** B2 目录码: 状态明细的结构化行(集号/状态两行除外), 按 catalog.tooltip.* 渲染;
   * 缺省回退 tooltip 原文。 */
  tooltip_lines?: CatalogTooltipLine[];
  progress?: number | DownloadProgress;
  can_retry_download?: boolean;
  resource_available?: boolean;
  retry_source_url?: string;
  retry_source_hash?: string;
  retry_torrent_id?: number;
  retry_unavailable_reason?: string;
  /** B2 目录码: 重下不可用原因(collection_covered/no_source/already_complete/no_link)。 */
  retry_unavailable_reason_code?: string;
  /** 该集是否已解析出可播放文件(catalog 扫描确认); live 已 100% 但本字段为
   * false 时, 弹窗显示「等待媒体扫描」说明。 */
  playable?: boolean;
  torrent_links?: Array<{
    id?: number;
    torrent_id?: number;
    source_type?: string;
    name?: string;
    magnet?: string;
    url?: string;
    hash?: string;
  }>;
  video_files?: Array<{ index: number; name: string; size?: number }>;
  primary_qb_hash?: string | null;
  upload_target_hint?: string | null;
  upload_expected_size?: number | null;
  qb_tasks?: QbTaskSummary[];
  /** 字幕组更新状态卡: 组名+「下载中/暂未更新」+基于全库历史的更新时间预测。 */
  download_card?: FansubDownloadCard | null;
  /** 前端乐观标记：刚提交换源，服务端快照尚未追上。 */
  replacement_pending?: boolean;
}

export interface FansubForecast {
  group: string;
  forecast_at: string;
  forecast_delay_hours: number;
  anime_samples: number;
  group_samples: number;
  basis: "anime+group" | "group";
  stale?: boolean;
}

export interface FansubDistributionSegment {
  start: number;
  end: number;
  groups: string[];
  state: "downloaded" | "downloading" | "expected";
}

export interface FansubDownloadCard {
  group: string;
  downloading: boolean;
  forecast: FansubForecast | null;
}

export interface EpisodeMedia {
  episode: number;
  display_episode?: number;
  official_episode?: number | null;
  status: EpisodeState;
  name: string;
  /** B2 目录码: 集名为兜底「第 N 集/SP N」时按 kind 渲染各语言, name 保留中文兼容。 */
  name_fallback?: "tv" | "sp" | null;
  name_original?: string;
  airdate?: string;
  description?: string;
  playable: boolean;
  file: number;
  thumbnail?: string;
  kind?: "tv" | "sp";
}

export interface SeriesEntry {
  id: number;
  title: string;
  season: number;
  kind: "tv" | "movie" | "ova" | "reedit" | "recap";
  label: string;
  /** B2 目录码: 分卷弧段名(标题上游数据不翻译), 前端按 kind/season/arc 渲染 label。 */
  arc?: string;
  landed_count: number;
  expected_count: number;
}

/** B2 目录码: 状态明细的结构化行(catalog.tooltip.* 键 + 参数)。 */
export interface CatalogTooltipLine {
  key: string;
  params?: Record<string, string | number>;
}

export interface ActiveDownloadRow {
  bangumi_id: number;
  title: string;
  episode?: number;
  display_episode?: number;
  waiting: boolean;
  progress: DownloadProgress;
}

export interface DownloadsOverview {
  ok: boolean;
  items: ActiveDownloadRow[];
  updated_at?: string;
}

export type { PikPakRescueTask, PikPakRescuePayload } from "./lib/pikpak";

export type { WatchProgress } from "./lib/watchProgress";

export type { WatchRoom, WatchRoomState } from "./lib/watchRoomMedia";

export interface BangumiItem {
  id: number;
  library_key?: string;
  media_item_id?: number;
  scrape_state?: "pending" | "matched" | "review" | "unmatched" | "ignored";
  title: string;
  raw_title?: string;
  year?: number;
  group_name?: string;
  rss_link?: string;
  host_save_path?: string;
  local?: { path?: string; paths?: string[]; path_exists?: boolean; video_count?: number };
  status: string;
  followed?: boolean;
  user_followed?: boolean;
  cover?: string;
  season?: number;
  series_key?: string;
  series_title?: string;
  series_entry_count?: number;
  installment_kind?: SeriesEntry["kind"];
  installment_label?: string;
  /** B2 目录码: 条目弧段名(与 series_entries[].arc 同源)。 */
  installment_arc?: string;
  /** B2 目录码: group_name 为泛称「本地媒体」时按 catalog.localMedia 渲染。 */
  group_kind?: string;
  series_entries?: SeriesEntry[];
  /** 本地最新一集文件的 mtime(秒, 由目录富化注入); 0/缺省表示未知。 */
  latest_episode_at?: number;
  official_completed?: boolean;
  episode_statuses: EpisodeStatus[];
  special_episode_statuses?: EpisodeStatus[];
  fansub_distribution?: FansubDistributionSegment[];
  summary?: {
    expected_count?: number;
    landed_count?: number;
    missing_count_estimate?: number;
  };
  qb?: {
    progress_ratio?: number;
    download_speed?: number;
    active_count?: number;
  };
  bangumi_tv?: {
    expected_count?: number;
    aired_count?: number;
    subject?: {
      id?: number;
      name?: string;
      name_cn?: string;
      summary?: string;
      image?: string;
      images?: { large?: string; common?: string; medium?: string };
      rating?: { score?: number; total?: number };
      date?: string;
      air_date?: string;
      infobox?: Array<{ key?: string; value?: unknown }>;
    };
  };
  /** Frontend-only enrichment from collapseSeries: aliases of every member item. */
  search_aliases?: string[];
}

export interface CatalogPayload {
  cache_age_seconds?: number;
  ok: boolean;
  refreshing?: boolean;
  generated_at?: string;
  items: BangumiItem[];
  totals?: Record<string, number | string | boolean>;
  error?: string;
}

export interface AiSubsStage {
  key: string;
  label: string;
  status: "pending" | "running" | "success" | "failed" | "skipped" | "canceled";
  detail?: string;
  started_at?: string;
  finished_at?: string;
}

export interface AiSubsJobView {
  media?: { title?: string; episode_label?: string };
  track?: { index?: number; label?: string };
  audio_seconds?: number | null;
  cue_count?: number | null;
  cost_usd?: number;
  usage_seconds?: number;
  translate_failures?: number;
  stage?: { key?: string; label?: string; status?: string };
  stages?: AiSubsStage[];
  eta?: { min_seconds?: number; max_seconds?: number; note?: string | null; basis?: string } | null;
}

export interface AiSubsBatchJobView {
  media?: { title?: string };
  total_episodes?: number;
  completed_episodes?: number;
  succeeded_episodes?: number;
  failed_episodes?: number;
  current_episode?: string | null;
  child_job_id?: string | null;
  child_percent?: number | null;
  episodes?: Array<{ episode: number; status: "pending" | "running" | "succeeded" | "failed" | "skipped"; label?: string; error?: string }>;
}

export interface HardsubStage {
  key: string;
  label: string;
  status: "pending" | "running" | "success" | "failed" | "skipped" | "canceled";
  detail?: string;
  started_at?: string;
  finished_at?: string;
}

export interface HardsubJobView {
  media?: { title?: string; episode_label?: string };
  video_seconds?: number | null;
  ocr_gpu?: boolean;
  coverage?: {
    observed?: number;
    translated?: number;
    replaced?: number;
    frames?: number;
  };
  stage?: { key?: string; label?: string; status?: string };
  stages?: HardsubStage[];
  eta?: string | null;
}

export interface HardsubStatus {
  ok: boolean;
  enabled: boolean;
  engine_available: boolean;
  active_job: (Job & { hardsub?: HardsubJobView | null }) | null;
  last_job: (Job & { hardsub?: HardsubJobView | null }) | null;
  existing_output: boolean;
}

export interface NetdiskJobView {
  files_done?: number;
  files_total?: number;
  bytes_done?: number;
  bytes_total?: number;
  speed_bps?: number;
  eta_seconds?: number | null;
  current_file?: string;
}

export interface BackfillStage {
  key: string;
  label: string;
  status: "pending" | "running" | "success" | "failed" | "skipped" | "canceled";
  detail?: string;
}

export interface BackfillJobView {
  bangumi_id?: number;
  title?: string;
  group_name?: string;
  episode?: string;
  episode_label?: string;
  official_airdate?: string | null;
  reason?: string;
  reason_text?: string;
  detected_at?: string;
  attempts?: number;
  source_title?: string;
  stages?: BackfillStage[];
}

export interface Job {
  id: string;
  type: string;
  status: "queued" | "running" | "waiting_input" | "canceling" | "canceled" | "succeeded" | "failed";
  percent: number;
  title: string;
  // B1 全栈 i18n：展示键+参数（查看时按界面语言渲染，载荷语言中立）；
  // 旧任务行无键 → 按已存文本兜底。title/message 仍恒为服务端规范文本。
  title_key?: string | null;
  title_params?: Record<string, string | number> | null;
  message_key?: string | null;
  message_params?: Record<string, string | number> | null;
  error_key?: string | null;
  error_params?: Record<string, string | number> | null;
  message?: string;
  error?: string;
  error_code?: string;
  created_at?: string;
  updated_at?: string;
  completed_at?: string;
  cancelable?: boolean;
  media_item_id?: number;
  mikan_bangumi_id?: number;
  system_task?: boolean;
  series_pair?: { key: string; left_title?: string; right_title?: string } | null;
  result_message?: string | null;
  result_steps?: Array<{ title: string; detail: string }> | null;
  aisubs?: AiSubsJobView | null;
  aisubs_batch?: AiSubsBatchJobView | null;
  hardsub?: HardsubJobView | null;
  backfill?: BackfillJobView | null;
  netdisk?: NetdiskJobView | null;
}

export interface AiSubsTrackInfo {
  index: number;
  codec?: string;
  channels?: number;
  language?: string;
  title?: string;
  default?: boolean;
  label?: string;
}

export interface AiSubsStatus {
  ok: boolean;
  enabled: boolean;
  configured: boolean;
  duration?: number;
  tracks?: AiSubsTrackInfo[];
  default_track_index?: number | null;
  ambiguous_track?: boolean;
  active_job?: Job | null;
  recent_job?: Job | null;
  existing?: Array<{ id: string; name: string }>;
  estimate?: { min_seconds?: number; max_seconds?: number; note?: string | null; basis?: string } | null;
}

export interface InviteRecord {
  id: number;
  code: string;
  /** 管理员创建时填写的名称, 留空为无名称。 */
  name?: string | null;
  created_by?: string;
  permissions: string[];
  daily_traffic_limit_gb: number;
  max_uses: number;
  used_count: number;
  expires_at: number | null;
  expired?: boolean;
  disabled?: boolean;
  created_at: number;
}

export interface AppRelease {
  file: string;
  version: string;
  variant: "release" | "debug";
  size: number;
  sha256: string;
  download_url: string;
  notes: string;
}

export interface UiFontEntry {
  id: string;
  family: string;
  name: string;
  format: string;
  url: string;
  size?: number;
}

export type SubtitleStylePresetId = "classic" | "shadow" | "light_blue" | "warm_gold" | "plum" | "box" | "custom";
export type SubtitleFontPresetId = "default" | "sans" | "rounded" | "serif" | "mono";
export type SubtitleFontWeight = "normal" | "medium" | "bold";
export type SubtitleEdgeStyle = "outline" | "shadow" | "raised" | "depressed" | "none";
export type SongSubtitlePosition =
  | "top"
  | "top-left"
  | "top-right"
  | "left-vertical"
  | "right"
  | "right-vertical"
  | "bottom";
export type SongSubtitleTrackKey = "op_style" | "ed_style" | "lyric_style";

export interface SongSubtitleStyleSettings {
  position: SongSubtitlePosition;
  offset_x: number;
  line_spacing: number;
  text_color: string;
  edge_color: string;
  edge_width: number;
  size_scale: number;
  italic: boolean;
  italic_translation: boolean;
  fade: boolean;
  bg_color: string;
  bg_opacity: number;
}

export interface SubtitleStyleSettings {
  preset: SubtitleStylePresetId;
  font_preset: SubtitleFontPresetId;
  font_id: string;
  size_percent: number;
  line_percent: number;
  offset_x: number;
  font_weight: SubtitleFontWeight;
  italic: boolean;
  text_color: string;
  text_opacity: number;
  edge_style: SubtitleEdgeStyle;
  edge_color: string;
  edge_opacity: number;
  edge_width: number;
  bg_color: string;
  bg_opacity: number;
  letter_spacing: number;
  line_height: number;
  op_style?: SongSubtitleStyleSettings;
  ed_style?: SongSubtitleStyleSettings;
  lyric_style?: SongSubtitleStyleSettings;
}

export interface ManualRssPreferences {
  requirements: string;
  filters: string[];
  download_existing: boolean;
}

export interface Preferences {
  player_client_transcode?: boolean;
  status_filter?: "all" | "ongoing" | "completed";
  mine_only?: boolean;
  library_sort?: "default" | "title" | "rating" | "updated" | "watched";
  density?: "compact" | "comfortable";
  follow_quick_auto?: boolean;
  library_minimal_cards?: boolean;
  ui_font?: string;
  ui_font_scale?: number;
  ui_language?: "zh-Hans" | "zh-Hant" | "ja" | "en";
  last_discover_day?: string;
  danmaku_enabled?: boolean;
  danmaku_settings?: DanmakuSettings;
  subtitle_style?: SubtitleStyleSettings;
  song_badge_enabled?: boolean;
  /** 右上角 OP/ED/剧中曲气泡持续时间(秒): 0=不自动消失, 5..60=自动消失秒数, 缺省默认 10 秒。 */
  song_badge_duration_sec?: number;
  player_volume?: number;
  player_muted?: boolean;
  player_playback_mode?: "auto" | "data-saver" | "original" | "manual";
  series_installments?: Record<string, number>;
  episode_sources?: Record<string, string>;
  manual_rss?: ManualRssPreferences;
}

export interface ManualRssRequest extends ManualRssPreferences {
  url: string;
  title: string;
  group_name: string;
  season: number;
  dry_run: boolean;
}

export interface ManualRssResult {
  ok: boolean;
  dry_run: boolean;
  subscribed: boolean;
  already_subscribed: boolean;
  rss: { id?: number; name: string; url: string };
  title: string;
  group_name: string;
  season: number;
  cover?: string | null;
  item_count: number;
  samples: string[];
  analysis: {
    confidence: number;
    warnings: string[];
    dpi?: string | null;
    source?: string | null;
    subtitle?: string | null;
  };
  initial_download_plan: Array<{ episode?: number | null; name?: string; hash?: string; url?: string }>;
  manual_rss: ManualRssPreferences;
  message: string;
  initial_downloads?: { submitted_count?: number; error_count?: number };
  initial_download_submit_error?: string;
  preferences?: Preferences;
}

export interface ManualRssSubscription {
  rss_id: number;
  bangumi_id: number;
  title: string;
  group_name: string;
  season: number;
  filters: string[];
  cover?: string;
  source_host: string;
}

export interface ManualRssListResult {
  ok: boolean;
  items: ManualRssSubscription[];
  count: number;
}

export interface ManualRssUpdateRequest {
  title?: string;
  group_name?: string;
  season?: number;
  filters?: string[];
}

export interface McpToolSummary {
  name: string;
  description: string;
}

export interface McpServerItem {
  id: string;
  name: string;
  transport: "streamable_http" | "sse";
  url: string;
  enabled: boolean;
  builtin: boolean;
  auth_token_set: boolean;
  has_effective_token: boolean;
  using_inherited_ai_key: boolean;
  region?: "cn" | "intl" | "custom" | "";
  headers: Record<string, string>;
  use_proxy: boolean;
  timeout_seconds: number;
  effect: "read" | "mutate";
  allowed_tools: string[];
  denied_tools: string[];
  cached_tools?: McpToolSummary[];
}

export interface McpServersPayload {
  ok: boolean;
  builtin: McpServerItem | null;
  servers: McpServerItem[];
  imported?: { added: number; updated: number };
}

export interface McpTestResult {
  ok: boolean;
  server_id?: string;
  latency_ms?: number;
  tools: McpToolSummary[];
  total?: number;
  error?: string;
}

export interface AgentCitation {
  label: string;
  url: string;
}

export interface AgentActionRef {
  id: string;
  type: "mikan_auto_subscribe" | "external_qb_download" | "agent_source_discovery" | "agent_retry_download" | "quark_file_operation" | "download_delete";
  label: string;
  source_label: string;
  state: "ready" | "queued" | "completed" | "failed";
}

export interface AgentCandidate {
  key: string;
  title: string;
  original_title?: string;
  summary?: string;
  cover?: string;
  year?: number | null;
  rating_score?: number | null;
  rating_total?: number | null;
  confidence: number;
  reason: string;
  sources: Array<"local" | "bangumi" | "mikan" | "tmdb" | "web" | "external">;
  locally_available: boolean;
  local_bangumi_id?: number | null;
  bangumi_subject_id?: number | null;
  mikan_id?: number | null;
  downloading?: boolean;
  download_note?: string | null;
  citations: AgentCitation[];
  action?: AgentActionRef;
}

export interface AgentResource {
  title: string;
  episode?: number | null;
  url: string;
  kind: "magnet" | "torrent" | "page";
  reason?: string;
  action?: AgentActionRef;
}

export interface AgentFix {
  bangumi_id: number;
  episode: number;
  title: string;
  reason: string;
  action?: AgentActionRef;
}

export interface AgentApproval {
  title: string;
  operation: "delete" | "move" | "mkdir" | "delete_download";
  source: string;
  destination: string;
  recursive: boolean;
  reason?: string;
  approval_reason?: string;
  action?: AgentActionRef;
}

export interface AgentVisionCapability {
  capable: boolean | null;
  configured: boolean;
  model: string;
  detail?: string;
  checked_at?: number | null;
}

export interface AgentJobRef {
  job_id: string;
  title?: string;
}

export interface AgentRoundUsage {
  round: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens?: number;
  reasoning_tokens?: number;
  model?: string;
}

export interface AgentTokenUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens?: number;
  reasoning_tokens?: number;
  calls?: number;
  rounds?: AgentRoundUsage[];
}

export interface AgentMessage {
  id: string;
  thread_id: string;
  role: "user" | "assistant";
  content: string;
  citations: AgentCitation[];
  payload?: {
    kind?: "conversation" | "clarification" | "recommendation" | "download_status";
    run_id?: string;
    images?: string[];
    ui?: AgentUiDocument[];
    followup?: boolean;
    hidden?: boolean;
    items?: AgentCandidate[];
    fixes?: AgentFix[];
    approvals?: AgentApproval[];
    model_used?: string | null;
    usage?: AgentTokenUsage | null;
    resources?: AgentResource[];
    jobs?: AgentJobRef[];
    steps?: AgentStep[];
    stages?: Array<{ round?: number | null; text: string }>;
    log?: Array<{ kind: string; text: string }>;
    retrieval_stats?: {
      query_terms: number;
      cloud_candidates: number;
      local_matches: number;
      recommended: number;
      autonomous?: boolean;
      tool_calls?: Record<string, number>;
    };
    model_mode?: string;
    model_warning?: string;
  };
  created_at: number;
}

export interface AgentStep {
  id: "understand" | "cloud" | "external" | "local" | "rank" | "propose";
  title: string;
  detail: string;
  status: "pending" | "running" | "completed";
}

export interface AgentThread {
  id: string;
  title: string;
  state: string;
  created_at: number;
  updated_at: number;
  message_count?: number;
  last_message?: string;
}

export type AgentUserMemoryCategory = "preference" | "taste" | "goal" | "fact" | "context";

export interface AgentUserMemoryEntry {
  id: string;
  category: string;
  content: string;
  source_thread_id?: string;
  pinned?: boolean;
  created_at: number;
  updated_at: number;
}

export interface AgentUserMemoryPayload {
  ok: boolean;
  entries: AgentUserMemoryEntry[];
  entry?: AgentUserMemoryEntry;
  limit: number;
  max_content_chars?: number;
  categories?: Record<string, string>;
}

export interface AgentRun {
  id: string;
  thread_id: string;
  job_id: string;
  status: "queued" | "planning" | "researching" | "composing" | "completed" | "failed" | "canceled";
  mode: "json_plan" | "fast_plan" | "retrieval_only" | "native_tools" | "json_plan+autonomous" | "fast_plan+autonomous" | "followup" | "followup+autonomous";
  query: string;
  error?: string;
  error_code?: string;
  result?: {
    answer?: string;
    error_code?: string;
    error_message?: string;
    stream_answer?: string;
    ui?: AgentUiDocument[];
    ui_stream?: AgentUiStream;
    model_mode?: string;
    model_used?: string | null;
    usage?: AgentTokenUsage | null;
    model_warning?: string;
    partial?: boolean;
    awaiting_clarification?: boolean;
    conversation_only?: boolean;
    series_request?: boolean;
    steps?: AgentStep[];
    stages?: Array<{ round?: number | null; text: string }>;
    log?: Array<{ kind: string; text: string }>;
    retrieval_stats?: {
      query_terms: number;
      cloud_candidates: number;
      local_matches: number;
      recommended: number;
      autonomous?: boolean;
      tool_calls?: Record<string, number>;
    };
    items?: AgentCandidate[];
    fixes?: AgentFix[];
    approvals?: AgentApproval[];
    resources?: AgentResource[];
    jobs?: AgentJobRef[];
  };
  created_at: number;
  updated_at: number;
}

/** 任务列表「查看 AI 过程」追踪视图(任务 → 关联 run 全过程)。 */
export interface AgentJobTrace {
  job: {
    id: string;
    type: string;
    status: Job["status"];
    title?: string;
    message?: string;
    error?: string;
    percent: number;
    created_at?: string;
    completed_at?: string;
  };
  run: null | {
    run_id: string;
    thread_id: string;
    status: string;
    mode: string;
    query: string;
    answer: string;
    stream_answer?: string;
    error: string;
    intent: Record<string, unknown>;
    retrieval_stats: {
      query_terms?: number;
      cloud_candidates?: number;
      local_matches?: number;
      recommended?: number;
      tool_calls?: Record<string, number>;
    };
    steps: Array<{ id: string; title: string; detail: string; status: string }>;
    log: Array<{ kind: string; text: string }>;
  };
  proposal: null | {
    title?: string;
    state?: string;
    source_audit?: Array<{ source: string; status: string; candidates?: number; detail?: string }>;
  };
  generated_at: string;
}

export interface MediaRoot {
  id: number;
  name: string;
  host_path?: string;
  downloader_path?: string;
  is_primary: boolean;
  enabled: boolean;
  layout_mode: "auto" | "library" | "single";
  scan_interval_seconds: number;
  recursive_depth: number;
  source_priority: Array<"bangumi" | "tmdb">;
  metadata_language: string;
  ignore_patterns: string[];
  llm_assist: boolean;
  scrape_sidecar: boolean;
  auto_scan_on_change: boolean;
  status: "pending" | "scanning" | "online" | "offline" | "error";
  last_error?: string;
  last_scan_at?: number | null;
  next_scan_at?: number | null;
  mount_type?: "local" | "smb";
  smb_server?: string;
  smb_share?: string;
  smb_vers?: string;
  smb_status?: import("./lib/smbMountStatus").SmbMountStatus;
}

export interface BuiltinProxyStatus {
  lan_host?: string;
  lan_port?: number;
  tls_certfile?: string;
  tls_keyfile?: string;
  lan_listener?: string | null;
  enabled?: boolean;
  running?: boolean;
  port?: number;
  hostname?: string;
  allow_lan?: boolean;
  auth_ok?: boolean;
  use_for_app?: boolean;
  listener?: string | null;
  filtered_upstream_hosts?: string[];
}

export interface PermissionTreeNode {
  id: string;
  label: string;
  description?: string;
  children?: PermissionTreeNode[];
}

export interface StorageDirectory {
  name?: string;
  path: string;
  filesystem?: string;
  source?: string;
}

export interface AuditEvent {
  id: number;
  request_id?: string | null;
  actor_id?: string | null;
  action: string;
  resource?: string | null;
  details?: Record<string, unknown>;
  created_at?: string | null;
}

export interface ScrapeCandidate {
  id: number;
  item_id: number;
  provider: "bangumi" | "tmdb";
  provider_id: string;
  title: string;
  year?: number | null;
  score: number;
  llm_explanation?: string;
  payload?: Record<string, unknown>;
}

export interface ScrapeReview {
  item: {
    id: number;
    library_key: string;
    folder_name: string;
    title: string;
    year?: number | null;
    season: number;
    installment_kind: string;
    metadata?: Record<string, unknown> | null;
  };
  candidates: ScrapeCandidate[];
  /** 确认面可读标题: 季号/类型词目录(「Season 1」)由后端用系列层重建。 */
  display_title?: string;
  /** 条目完整落盘路径(媒体根 host_path + 相对路径), 供核对。 */
  media_path?: string;
}

export interface MetadataProviderAvailability {
  enabled: boolean;
  label: string;
  reason?: string;
}

export interface ScrapeReviewsPayload {
  ok: boolean;
  items: ScrapeReview[];
  providers?: Partial<Record<"bangumi" | "tmdb", MetadataProviderAvailability>>;
}

export interface DanmakuSettings {
  show_scrolling: boolean;
  show_fixed: boolean;
  show_colored: boolean;
  scale_with_screen: boolean;
  display_area: number;
  density: "sparse" | "normal" | "more" | "dense";
  opacity: number;
  font_scale: number;
  speed: number;
  font_id: string;
}

export interface DanmakuFontEntry {
  id: string;
  family: string;
  name: string;
  format: string;
  source: "uploaded" | "system";
  url: string;
}

export interface AcousticSettings {
  enabled: boolean;
  song_recognize_enabled: boolean;
  effective_song_recognize: boolean;
  updated_at?: number;
}

export interface AcousticProgress {
  state: "disabled" | "idle" | "scanning" | "yielding";
  reason: string;
  scanned: number;
  total: number;
  segments_found: number;
  songs_matched: number;
  current_title: string;
  updated_at: number;
}

export interface AcousticStatusPayload {
  ok: boolean;
  settings: AcousticSettings;
  progress: AcousticProgress;
}

export interface AcousticSongInfo {
  song_id: number;
  title: string;
  artists: string;
  album: string;
  cover_url: string;
  netease_url: string;
}

export interface AcousticSegment {
  kind: "op" | "ed" | "lyric";
  start: number;
  end: number;
  confidence: number;
  source: string;
  song: AcousticSongInfo;
}

export interface AcousticTimelineSegment {
  kind: "op" | "ed" | "lyric";
  start: number;
  end: number;
  confidence: number;
  source: string;
  song?: AcousticSongInfo | null;
}

export interface AcousticEpisodePayload {
  ok: boolean;
  enabled: boolean;
  song_recognize_enabled: boolean;
  state: "disabled" | "unavailable" | "ready" | "recognizing" | "pending" | "unrecognized";
  segments: AcousticSegment[];
  timeline_segments?: AcousticTimelineSegment[];
}

export interface DanmakuComment {
  cid: number;
  time: number;
  mode: "rtl" | "top" | "bottom";
  color: string;
  text: string;
}

export interface DanmakuCandidate {
  episode_id: number;
  anime_title: string;
  episode_title: string;
  shift: number;
}

export interface DanmakuPayload {
  ok: boolean;
  state: "ready" | "disabled" | "unmatched" | "needs_selection" | "matching";
  episode_id?: number;
  comments: DanmakuComment[];
  count: number;
  candidates?: DanmakuCandidate[];
  match?: { anime_title?: string; episode_title?: string; shift?: number };
  cache?: { hit: boolean; age_seconds: number; stale: boolean; expires_at?: number };
  message?: string;
}

export interface MikanCard {
  id: number;
  title: string;
  cover?: string;
  cover_remote?: string;
  cover_cached?: boolean;
  image?: string;
  image_local?: string;
  update_text?: string;
  rating_state?: "pending" | "ready" | "unavailable";
  bangumi?: { id?: number; score?: number; total?: number; rating_score?: number; rating_total?: number; url?: string };
}

export interface MikanGroup {
  id: number;
  name: string;
  rss?: string;
  latest?: string;
  subscribed?: boolean;
  already_subscribed?: boolean;
}

export interface MikanDetail extends MikanCard {
  summary?: string;
  groups?: MikanGroup[];
  rss_preview?: Array<{ title: string; url?: string; magnet?: string }>;
  already_subscribed?: boolean;
  existing_subscriptions?: Array<{ name?: string; subgroup_id?: number; url?: string }>;
}

export interface VoiceRole {
  id: number;
  name: string;
  relation?: string;
  avatar?: string;
}

export interface VoiceActor {
  id: number;
  name: string;
  name_original?: string;
  avatar?: string;
  roles: VoiceRole[];
}

export interface VoiceCastPayload {
  ok: boolean;
  state: "ready" | "warming" | "unmatched";
  subject_id?: number | null;
  items: VoiceActor[];
  cache?: { hit: boolean; age_seconds: number };
}

export interface ProductionCredit {
  relation: string;
  episodes?: string;
}

export interface ProductionStaff {
  id: number;
  name: string;
  name_original?: string;
  avatar?: string;
  credits: ProductionCredit[];
}

export interface ProductionStaffPayload {
  ok: boolean;
  state: "ready" | "warming" | "unmatched";
  subject_id?: number | null;
  items: ProductionStaff[];
  cache?: { hit: boolean; age_seconds: number };
}

export interface VoiceActorWork {
  subject_id: number;
  title: string;
  name_original?: string;
  cover?: string;
  staff?: string;
  participation?: string;
  episode_count?: number;
  rating?: number;
  rating_total?: number;
  local_bangumi_id?: number | null;
  roles?: Array<{ id: number; name: string; staff?: string }>;
}

export interface VoiceActorWorksPayload {
  ok: boolean;
  state: "ready" | "warming";
  person: {
    id: number;
    name: string;
    name_cn?: string;
    name_original?: string;
    summary?: string;
    avatar?: string;
    bangumi_url?: string;
    kind?: "voice_actor" | "staff";
  };
  items: VoiceActorWork[];
}

/** 声优关系图(发现页入口): 片库角色缓存的图形态投影。
 * 节点=声优, 边=同作品内两两共演(weight=共同作品数)。 */
export interface VoiceGraphNode {
  id: number;
  name: string;
  name_original?: string;
  avatar?: string;
  works: number;
  lead_roles: number;
  top_works?: number[];
}

export interface VoiceGraphEdge {
  a: number;
  b: number;
  weight: number;
  subjects: number[];
}

export interface VoiceGraphSubject {
  id: number;
  title: string;
  cover?: string;
}

export interface VoiceGraphPayload {
  ok: boolean;
  state: "ready" | "warming";
  generated_at?: string;
  subject_count: number;
  library_subjects: number;
  total_nodes: number;
  nodes: VoiceGraphNode[];
  edges: VoiceGraphEdge[];
  subjects: Record<string, VoiceGraphSubject>;
  cache?: { hit: boolean; age_seconds: number };
}

export interface ProxyTestResult {
  target: string;
  tested_at: number;
  elapsed_ms: number;
  success: boolean;
  stage: string;
  message: string;
  draft: boolean;
}
export interface ProxySettings {
  can_enable_ai_proxy: boolean;
  enabled: boolean;
  protocol: "http" | "https" | "socks5";
  host: string;
  port: number;
  username: string;
  password_set: boolean;
  ca_set: boolean;
  version: number;
  ai_domains: Record<string, boolean>;
  ai_domain_options: Array<{ host: string; providers: string[] }>;
  last_test?: ProxyTestResult | null;
  import_token?: string;
  via_core?: boolean;
}
export interface ProxyCoreRuntimeStatus {
  enabled: boolean;
  running: boolean;
  listener: string | null;
  mode: string;
  use_for_app: boolean;
  subscription_configured: boolean;
  binary_installed: boolean;
  binary_version: string;
  core_version: string;
  manually_stopped?: boolean;
}
export interface ProxyCoreSettingsView {
  enabled: boolean;
  use_for_app: boolean;
  port: number;
  controller_port: number;
  mode: string;
  subscription_url: string;
  subscription_url_set: boolean;
  subscription_host: string;
  manual_config_set: boolean;
  subscription_update_hours: number;
  direct_domains: string[];
  controller_secret_set: boolean;
  binary_version: string;
  binary_sha256: string;
  modes: string[];
}
export interface ProxyCoreState {
  ok: boolean;
  settings: ProxyCoreSettingsView;
  runtime: ProxyCoreRuntimeStatus;
}
export interface ProxyCoreNode {
  name: string;
  type: string;
  alive: boolean;
  delay: number | null;
}
export interface ProxyCoreNodes {
  ok: boolean;
  group: string;
  selected: string;
  nodes: ProxyCoreNode[];
}
export interface ProxyCoreSubscriptionInfo {
  configured: boolean;
  fetchable?: boolean;
  reason?: string;
  upload?: number;
  download?: number;
  total?: number;
  expire?: number;
}
