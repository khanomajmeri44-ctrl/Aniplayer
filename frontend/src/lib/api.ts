import type { RoomMediaTarget } from "./watchRoomMedia";
import type { DownloadsOverview, PikPakRescuePayload, ProxyCoreNodes, ProxyCoreState, ProxyCoreSubscriptionInfo, ProxySettings, ProxyTestResult } from "../types";
import type { BuiltinProxyStatus } from "../types";
import { beginApiTiming, type ApiTimingObserver } from "./apiTiming";
import { i18nStore, isMessageKey, tNow, type MessageParams } from "../i18n";
import { currentSessionEpoch } from "./sessionEpoch";
import type { MediaRootDiagnostics } from "./mediaRootDiagnostics";
import type { AgentCandidate, AgentJobTrace, AgentMessage, AgentRun, AgentThread, AgentUserMemoryPayload, AgentVisionCapability, AuditEvent, User, AuthState, CatalogPayload, DanmakuFontEntry, DanmakuPayload, AppRelease, EpisodeDownloadStatus, InviteRecord, McpServersPayload, McpTestResult, UiFontEntry, EpisodeMedia, Job, MediaRoot, MikanCard, MikanDetail, ManualRssListResult, ManualRssRequest, ManualRssResult, ManualRssSubscription, ManualRssUpdateRequest, Preferences, ProductionStaffPayload, QrLoginCredentials, QrLoginStatus, QrLoginTicket, ScrapeReviewsPayload, SeriesEntry, StorageDirectory, VoiceActorWorksPayload, VoiceCastPayload, VoiceGraphPayload, WatchProgress, WatchRoom } from "../types";

/** 结构化错误（B1 全栈 i18n 错误协议）：code 优先于服务端 detail 渲染；
 * validation 保留 FastAPI 原始 detail 数组（422 摘要按 type+loc 生成，
 * 不匹配框架 msg，防依赖版本漂移）。 */
export class ApiError extends Error {
  status: number;
  requestId?: string;
  code?: string;
  params?: MessageParams;
  validation?: ValidationErrorItem[];

  constructor(message: string, status: number, requestId?: string, code?: string, params?: MessageParams, validation?: ValidationErrorItem[]) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.requestId = requestId;
    this.code = code;
    this.params = params;
    this.validation = validation;
  }
}

export interface ValidationErrorItem {
  type?: string;
  loc?: unknown;
  msg?: string;
}

/** 422 摘要：type 识别校验原因、loc 定位字段；未知 type 走通用文案。 */
export function summarizeValidation(detail: ValidationErrorItem[]): string {
  const first = detail.find((item) => item && typeof item === "object");
  const type = String(first?.type || "");
  const segments = Array.isArray(first?.loc)
    ? first.loc.filter((seg) => typeof seg === "string" && !["body", "query", "path"].includes(seg))
    : [];
  const field = segments.length ? segments.join(".") : tNow("api.validation.fieldFallback");
  if (type === "missing") return tNow("api.validation.missing", { field });
  if (type.startsWith("enum")) return tNow("api.validation.enum", { field });
  if (/(_parsing|_type|string_|int_|float_|number_|bool_|uuid_|date_|time_|list_|dict_|value_error|greater_than|less_than|min_length|max_length)/.test(type)) {
    return tNow("api.validation.invalid", { field });
  }
  if (type) return tNow("api.validation.generic", { field });
  return tNow("api.validation.unknown");
}

/** api() 请求选项：sessionEpoch 用于迟到 401 隔离（旧会话请求的 401 不得
 * 把新会话登出，见 lib/sessionEpoch.ts）。 */
export interface ApiInit extends RequestInit {
  sessionEpoch?: number;
  /** A completed HTTP response can describe a failed check. */
  allowFailedResult?: boolean;
}

/** A normal API call lost its session (not a login/setup attempt). */
export const UNAUTHORIZED_EVENT = "aniplayer:unauthorized";

function announcesSessionExpiry(path: string, status: number): boolean {
  return status === 401
    && !path.startsWith("/api/auth/")
    && !path.startsWith("/api/v1/auth/");
}

export function isNetworkError(error: unknown): boolean {
  // fetch 网络层失败(TypeError: Failed to fetch/断网/代理中断)经 api() 已被包成
  // ApiError(status=0, code="network", 7e3f634a); 重试分类等消费方统一用本判定,
  // 裸 TypeError 保留兼容(不经 api() 的直连 fetch)。
  if (error instanceof TypeError) return true;
  return error instanceof ApiError && error.status === 0 && error.code === "network";
}

export async function api<T>(path: string, init: ApiInit = {}, onTiming?: ApiTimingObserver): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  // 传输矩阵（B1 全栈 i18n）：中央封装统一携带当前界面语言；SSE/WS 走
  // ui_locale 查询参数（EventSource 无法带自定义头）。
  headers.set("X-UI-Locale", i18nStore.locale);
  const timing = beginApiTiming(onTiming);
  let outcome: "complete" | "failed" | "aborted" = "failed";
  try {
    const { sessionEpoch, allowFailedResult, ...requestInit } = init;
    let response: Response;
    try {
      response = await fetch(path, { ...requestInit, headers, credentials: "same-origin" });
    } catch (error) {
      // 浏览器网络层失败(TypeError: Failed to fetch / 断网 / 代理中断)原样上抛
      // 只会显示「Failed to fetch」: 转成可读的原因(「显示具体错误原因」2026-11-30)。
      if (error instanceof DOMException && error.name === "AbortError") throw error;
      if (error instanceof TypeError) {
        // reason 是浏览器原样错误消息（不翻译）；兜底词与外层文案走目录键。
        const reason = String(error.message || "").trim() || tNow("api.error.networkFallbackReason");
        throw new ApiError(tNow("api.error.network", { reason }), 0, undefined, "network");
      }
      throw error;
    }
    // 迟到 401 隔离：请求发送时的会话代次 ≠ 当前代次 → 旧会话的过期响应，
    // 只向调用方上抛，不再广播登出（否则会把新登录的会话踢下线）。
    const staleSession = sessionEpoch !== undefined && sessionEpoch !== currentSessionEpoch();
    if (!staleSession && announcesSessionExpiry(path, response.status) && typeof window !== "undefined") {
      window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    }
    timing?.headers(response);
    const requestId = response.headers.get("x-request-id") || undefined;
    const type = response.headers.get("content-type") || "";
    const payload = type.includes("json") ? await response.json() : await response.text();
    if (!response.ok || (!allowFailedResult && payload && typeof payload === "object" && payload.ok === false)) {
      // 错误渲染优先级（B1 错误协议）：识别的 code → 前端目录按 code+params；
      // 403 无 code（旧服务端）→ 本地化通用权限提示（不显示旧中文 detail）；
      // 422 结构化数组 → 按 type+loc 生成本地化摘要（原文保留在 error.validation）；
      // 其余 → 服务端 message/detail → HTTP 状态码兜底。
      const payloadObject = payload && typeof payload === "object" ? payload as { code?: unknown; params?: unknown; message?: unknown; error?: unknown } : null;
      const code = typeof payloadObject?.code === "string" ? payloadObject.code : undefined;
      const codeParams = payloadObject?.params && typeof payloadObject.params === "object" && !Array.isArray(payloadObject.params)
        ? payloadObject.params as MessageParams : undefined;
      const rawDetail = (payload as { detail?: unknown } | null)?.detail;
      const rawObject = rawDetail && typeof rawDetail === "object" && !Array.isArray(rawDetail)
        ? rawDetail as { message?: unknown; error?: unknown } : null;
      const objectText = typeof rawObject?.message === "string" ? rawObject.message
        : typeof rawObject?.error === "string" ? rawObject.error : "";
      const detailText = typeof rawDetail === "string" ? rawDetail : objectText;
      const validationItems = Array.isArray(rawDetail)
        ? (rawDetail as ValidationErrorItem[]).filter((item) => item && typeof item === "object")
        : undefined;
      const objectMessage = typeof payloadObject?.message === "string" ? payloadObject.message
        : typeof payloadObject?.error === "string" ? payloadObject.error : "";
      const message = code && isMessageKey(code) ? tNow(code, codeParams)
        : response.status === 403 ? tNow("api.forbidden")
        : response.status === 422 && validationItems?.length ? summarizeValidation(validationItems)
        : typeof payload === "string" ? payload
        : objectMessage || detailText || tNow("api.error.http", { status: response.status });
      throw new ApiError(message, response.status, requestId, code, codeParams, validationItems);
    }
    outcome = "complete";
    return payload as T;
  } finally { timing?.finish(init.signal?.aborted ? "aborted" : outcome); }
}

// The browser's authentication cookie can change in another tab between
// rendering a user-specific action and submitting it.
function ownerHeaders(userId: string) {
  return { "X-Expected-User-Id": userId };
}

export const endpoints = {
  auth: () => api<AuthState>("/api/v1/auth/state"),
  login: (username: string, password: string, setup = false) =>
    api<AuthState>(setup ? "/api/auth/setup" : "/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),
  guestStatus: () => api<{ ok: boolean; initialized: boolean; enabled: boolean }>("/api/v1/auth/guest"),
  guestLogin: () => api<AuthState>("/api/v1/auth/guest", { method: "POST", body: "{}" }),
  logout: () => api<{ ok: boolean }>("/api/auth/logout", { method: "POST", body: "{}" }),
  startQrLogin: () => api<QrLoginTicket>("/api/v1/auth/qr/start", { method: "POST", body: "{}" }),
  inspectQrLogin: (payload: QrLoginCredentials) =>
    api<QrLoginStatus>("/api/v1/auth/qr/inspect", { method: "POST", body: JSON.stringify(payload) }),
  approveQrLogin: (payload: QrLoginCredentials) =>
    api<QrLoginStatus>("/api/v1/auth/qr/approve", { method: "POST", body: JSON.stringify(payload) }),
  exchangeQrLogin: (payload: QrLoginCredentials) =>
    api<QrLoginStatus>("/api/v1/auth/qr/exchange", { method: "POST", body: JSON.stringify(payload) }),
  cancelQrLogin: (payload: QrLoginCredentials) =>
    api<QrLoginStatus>("/api/v1/auth/qr/cancel", { method: "POST", body: JSON.stringify(payload) }),
  // 目录快照在 monitor 降级时 ok:false 但 items 仍有效; 严格抛错会让片库/播放页
  // 在降级窗口整片空转(实测评论区误报「未关联 Bangumi 条目」), 因此只对 HTTP 层错误抛。
  catalog: async (force = false, signal?: AbortSignal): Promise<CatalogPayload> => {
    const response = await fetch(`/api/v1/catalog${force ? "?refresh=1&force=1" : ""}`, {
      credentials: "same-origin",
      signal,
      headers: { "X-UI-Locale": i18nStore.locale },
    });
    const payload = await response.json();
    if (!response.ok) {
      throw new ApiError(payload?.message || payload?.error || `HTTP ${response.status}`, response.status);
    }
    return payload as CatalogPayload;
  },
  preferences: () => api<{ ok: boolean; preferences: Preferences }>("/api/v1/preferences"),
  // expectedUserId：服务端写入前与已认证账号比对（跨标签页换号防线，B1）。
  // sessionEpoch：发送前会话代次已由调用方校验，这里随请求传递用于 401 隔离。
  patchPreferences: (patch: Partial<Preferences> & { expected_user_id?: string }, expectedUserId?: string, options?: { sessionEpoch?: number }) =>
    api<{ ok: boolean; preferences: Preferences }>("/api/v1/preferences", {
      method: "PATCH",
      body: JSON.stringify({ ...patch, ...(expectedUserId ? { expected_user_id: expectedUserId } : {}) }),
      sessionEpoch: options?.sessionEpoch,
    }),
  jobs: (signal?: AbortSignal) => api<{ ok: boolean; jobs: Job[] }>("/api/v1/jobs", { signal }),
  activeDownloads: (signal?: AbortSignal) => api<DownloadsOverview>("/api/v1/downloads/active", { signal }),
  pikpakRescueTasks: (signal?: AbortSignal) => api<PikPakRescuePayload>("/api/v1/pikpak/rescue-tasks", { signal }),
  retryPikpakRescue: (retryId: string) =>
    api<{ ok: true; queued: true }>("/api/v1/pikpak/rescue-tasks/retry", {
      method: "POST",
      body: JSON.stringify({ retry_id: retryId }),
      signal: AbortSignal.timeout(35000),
    }),
  jobAction: (jobId: string, action: "cancel" | "delete") =>
    api<{ ok: boolean; jobs?: Job[] }>("/api/v1/jobs/action", { method: "POST", body: JSON.stringify({ job_id: jobId, action }) }),
  mediaRoots: () => api<{ ok: boolean; items: MediaRoot[] }>("/api/v1/media-roots"),
  storageDirectories: (path = "") => api<{ ok: boolean; path: string; parent?: string | null; directories: StorageDirectory[] }>(`/api/v1/storage/directories${path ? `?path=${encodeURIComponent(path)}` : ""}`),
  createMediaRoot: (payload: Partial<MediaRoot>) => api<{ ok: boolean; item: MediaRoot; job: Job | null }>("/api/v1/media-roots", { method: "POST", body: JSON.stringify(payload) }),
  patchMediaRoot: (id: number, payload: Partial<MediaRoot>) => api<{ ok: boolean; item: MediaRoot }>(`/api/v1/media-roots/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteMediaRoot: (id: number, replacementPrimaryId?: number) => api<{ ok: boolean; message: string }>(`/api/v1/media-roots/${id}${replacementPrimaryId ? `?replacement_primary_id=${replacementPrimaryId}` : ""}`, { method: "DELETE" }),
  validateMediaRoot: (id: number) => api<MediaRootDiagnostics>(`/api/v1/media-roots/${id}/validate`, {
    method: "POST", body: "{}", allowFailedResult: true,
  }),
  scanMediaRoot: (id: number, full = false) => api<{ ok: boolean; job: Job }>(`/api/v1/media-roots/${id}/scan?full=${full ? "true" : "false"}`, { method: "POST", body: "{}" }),
  createSmbMediaRoot: (payload: Record<string, unknown>) => api<{ ok: boolean; item: MediaRoot }>("/api/v1/media-roots/smb", { method: "POST", body: JSON.stringify(payload) }),
  smbMediaRootStatus: (id: number) => api<{ ok: boolean; status: { mounted?: boolean; writable?: boolean; endpoint?: string } }>(`/api/v1/media-roots/${id}/smb/status`),
  smbMediaRootMount: (id: number) => api<{ ok: boolean; status: { mounted?: boolean; writable?: boolean } }>(`/api/v1/media-roots/${id}/smb/mount`, { method: "POST", body: "{}" }),
  smbMediaRootUnmount: (id: number) => api<{ ok: boolean; status: { mounted?: boolean; writable?: boolean } }>(`/api/v1/media-roots/${id}/smb/unmount`, { method: "POST", body: "{}" }),
  smbMediaRootCredentials: (id: number, payload: { username: string; password: string; domain?: string }) => api<{ ok: boolean }>(`/api/v1/media-roots/${id}/smb/credentials`, { method: "POST", body: JSON.stringify(payload) }),
  getServerPort: () => api<{ ok: boolean; effective_port: number; configured_port: number | null; env_port: number; restart_pending: boolean; helper_installed: boolean; service_name: string }>("/api/v1/server/port"),
  setServerPort: (port: number) => api<{ ok: boolean; changed: boolean; port?: number; restarting?: boolean; message: string }>("/api/v1/server/port", { method: "POST", body: JSON.stringify({ port }) }),
  proxySettings: () => api<ProxySettings>("/api/v1/settings/proxy"),
  saveProxySettings: (payload: Record<string, unknown>) => api<ProxySettings>("/api/v1/settings/proxy", { method: "PUT", body: JSON.stringify(payload) }),
  testProxySettings: (payload: Record<string, unknown>) => api<{ ok: boolean; result: ProxyTestResult }>("/api/v1/settings/proxy/test", { method: "POST", body: JSON.stringify(payload) }),
  importLegacyProxy: () => api<ProxySettings>("/api/v1/settings/proxy/import-legacy", { method: "POST", body: "{}" }),
  proxyCoreState: () => api<ProxyCoreState>("/api/v1/settings/proxy-core"),
  saveProxyCore: (payload: Record<string, unknown>) => api<ProxyCoreState>("/api/v1/settings/proxy-core", { method: "PUT", body: JSON.stringify(payload) }),
  installProxyCore: (payload: Record<string, unknown>) => api<{ ok: boolean; binary: { version: string; sha256: string } }>("/api/v1/settings/proxy-core/install", { method: "POST", body: JSON.stringify(payload) }),
  startProxyCore: () => api<Record<string, unknown>>("/api/v1/settings/proxy-core/start", { method: "POST", body: "{}" }),
  stopProxyCore: () => api<Record<string, unknown>>("/api/v1/settings/proxy-core/stop", { method: "POST", body: "{}" }),
  restartProxyCore: () => api<Record<string, unknown>>("/api/v1/settings/proxy-core/restart", { method: "POST", body: "{}" }),
  testProxyCore: () => api<{ ok: boolean; result: { success: boolean; message: string; elapsed_ms: number } }>("/api/v1/settings/proxy-core/test", { method: "POST", body: "{}" }),
  proxyCoreNodes: () => api<ProxyCoreNodes>("/api/v1/settings/proxy-core/nodes"),
  selectProxyCoreNode: (name: string) => api<{ ok: boolean; selected: string }>("/api/v1/settings/proxy-core/nodes/select", { method: "POST", body: JSON.stringify({ name }) }),
  proxyCoreNodeDelay: (name?: string) => api<{ ok: boolean; delay?: number; delays?: Record<string, number> }>("/api/v1/settings/proxy-core/nodes/delay", { method: "POST", body: JSON.stringify(name ? { name } : {}) }),
  refreshProxyCoreSubscription: () => api<{ ok: boolean; provider_updated: boolean; subscription: ProxyCoreSubscriptionInfo }>("/api/v1/settings/proxy-core/subscription/refresh", { method: "POST", body: "{}" }),
  getBuiltinProxy: () => api<BuiltinProxyStatus>("/api/v1/server/proxy"),
  setBuiltinProxy: (payload: Record<string, unknown>) => api<{ ok: boolean; status: BuiltinProxyStatus }>("/api/v1/server/proxy", { method: "POST", body: JSON.stringify(payload) }),
  scanAllMediaRoots: (full = false) => api<{ ok: boolean; job: Job }>(`/api/v1/media-roots/scan-all?full=${full ? "true" : "false"}`, { method: "POST", body: "{}" }),
  rescrapeAllMedia: () => api<{ ok: boolean; job: Job }>("/api/v1/media-roots/rescrape-all", { method: "POST", body: "{}" }),
  setupStatus: () =>
    api<{ ok: boolean; initialized: boolean; media_ready: boolean; media_root_count: number; qb_configured: boolean; qb_url: string; ai_configured: boolean; done: boolean }>("/api/v1/setup/status"),
  testQb: (payload: { qb_url?: string; qb_username?: string; qb_password?: string } = {}) =>
    api<{ ok: boolean; version: string; elapsed_ms: number }>("/api/v1/settings/test-qb", { method: "POST", body: JSON.stringify(payload) }),
  scrapeReviews: () => api<ScrapeReviewsPayload>("/api/v1/scrape/reviews"),
  resolveScrapeReview: (itemId: number, payload: Record<string, unknown>) => api<{ ok: boolean }>(`/api/v1/scrape/reviews/${itemId}/resolve`, { method: "POST", body: JSON.stringify(payload) }),
  testTmdb: () => api<{ ok: boolean; latency_ms: number }>("/api/v1/metadata/tmdb/test", { method: "POST", body: "{}" }),
  calendar: (day: string, signal?: AbortSignal) => api<{ ok: boolean; items: MikanCard[] }>(`/api/mikan/calendar?day=${encodeURIComponent(day)}`, { signal }),
  search: (query: string, signal?: AbortSignal) => api<{ ok: boolean; items: MikanCard[] }>(`/api/mikan/search?q=${encodeURIComponent(query)}`, { signal }),
  agentSearch: (content: string, threadId: string, clientActionKey: string, localSearch = true, images: string[] = []) =>
    api<{ ok: boolean; thread_id: string; run: AgentRun; job?: Job }>("/api/v1/discover/ai-search", {
      method: "POST",
      body: JSON.stringify({ content, thread_id: threadId, client_action_key: clientActionKey, local_search: localSearch, images }),
    }),
  agentVision: () => api<AgentVisionCapability>("/api/v1/agent/vision"),
  probeAgentVision: () => api<{ ok: boolean; capable: boolean; model: string; detail: string }>("/api/v1/agent/vision/probe", { method: "POST", body: "{}" }),
  agentImageUrl: (imageId: string) => `/api/v1/agent/images/${encodeURIComponent(imageId)}`,
  agentJobTrace: (jobId: string, signal?: AbortSignal) => api<{ ok: boolean } & AgentJobTrace>(`/api/v1/jobs/${encodeURIComponent(jobId)}/agent-trace`, { signal }),
  agentRun: (runId: string) => api<{ ok: boolean; run: AgentRun }>(`/api/v1/agent/runs/${encodeURIComponent(runId)}`),
  agentRuns: (limit = 20) => api<{ ok: boolean; runs: AgentRun[] }>(`/api/v1/agent/runs?limit=${limit}`),
  agentThread: (threadId: string) => api<{ ok: boolean; thread: AgentThread; messages: AgentMessage[]; latest_run?: AgentRun | null }>(`/api/v1/agent/threads/${encodeURIComponent(threadId)}`),
  agentThreads: () => api<{ ok: boolean; threads: AgentThread[] }>("/api/v1/agent/threads"),
  agentUserMemory: () => api<AgentUserMemoryPayload>("/api/v1/agent/user-memory"),
  addAgentUserMemory: (payload: { content: string; category?: string; pinned?: boolean }) =>
    api<AgentUserMemoryPayload>("/api/v1/agent/user-memory", { method: "POST", body: JSON.stringify(payload) }),
  deleteAgentUserMemory: (memoryId: string) =>
    api<AgentUserMemoryPayload>(`/api/v1/agent/user-memory/${encodeURIComponent(memoryId)}`, { method: "DELETE" }),
  clearAgentUserMemory: () =>
    api<AgentUserMemoryPayload>("/api/v1/agent/user-memory", { method: "DELETE" }),
  cancelAgentRun: (runId: string) => api<{ ok: boolean; run: AgentRun }>(`/api/v1/agent/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST", body: "{}" }),
  interjectAgentRun: (runId: string, content: string) => api<{ ok: boolean; message: AgentMessage; run: AgentRun }>(`/api/v1/agent/runs/${encodeURIComponent(runId)}/interject`, {
    method: "POST",
    body: JSON.stringify({ content }),
  }),
  confirmAgentAction: (runId: string, proposalId: string) => api<{ ok: boolean; existing?: boolean; action: AgentCandidate["action"]; job?: Job }>("/api/v1/agent/actions/confirm", {
    method: "POST",
    body: JSON.stringify({ run_id: runId, proposal_id: proposalId }),
  }),
  mikanDetail: (id: number) => api<{ ok: boolean; item?: MikanDetail; detail?: MikanDetail }>(`/api/mikan/bangumi/${id}`),
  subscribe: (payload: Record<string, unknown>) =>
    api<{ ok: boolean; job: Job }>("/api/v1/subscriptions", { method: "POST", body: JSON.stringify(payload) }),
  manualRss: (payload: ManualRssRequest) =>
    api<ManualRssResult>("/api/v1/subscriptions/manual-rss", { method: "POST", body: JSON.stringify(payload) }),
  manualRssList: () => api<ManualRssListResult>("/api/v1/subscriptions/manual-rss"),
  manualRssUpdate: (rssId: number, payload: ManualRssUpdateRequest) =>
    api<{ ok: boolean; item: ManualRssSubscription }>(`/api/v1/subscriptions/manual-rss/${rssId}`, { method: "PATCH", body: JSON.stringify(payload) }),
  manualRssDelete: (rssId: number) =>
    api<{ ok: boolean; rss_id: number; message: string }>(`/api/v1/subscriptions/manual-rss/${rssId}`, { method: "DELETE" }),
  follow: (bangumiId: number, follow: boolean) =>
    api<{ ok: boolean; followed: boolean }>("/api/user-follow", { method: "POST", body: JSON.stringify({ bangumi_id: bangumiId, follow }) }),
  settings: () => api<Record<string, any>>("/api/settings"),
  saveSettings: (payload: Record<string, unknown>) => api<Record<string, any>>("/api/settings", { method: "POST", body: JSON.stringify(payload) }),
  accountEmail: () => api<{ ok: boolean; email: string; push_enabled: boolean }>("/api/v1/account/email"),
  setAccountEmailPush: (enabled: boolean) =>
    api<{ ok: boolean; enabled: boolean }>("/api/v1/account/email/push", { method: "POST", body: JSON.stringify({ enabled }) }),
  sendAccountEmailCode: (email: string) =>
    api<{ ok: boolean; cooldown: number }>("/api/v1/account/email/code", { method: "POST", body: JSON.stringify({ email }) }),
  verifyAccountEmail: (email: string, code: string) =>
    api<{ ok: boolean; email: string }>("/api/v1/account/email/verify", { method: "POST", body: JSON.stringify({ email, code }) }),
  unbindAccountEmail: () => api<{ ok: boolean }>("/api/v1/account/email", { method: "DELETE" }),
  sendLoginEmailCode: (email: string) =>
    api<{ ok: boolean; cooldown: number }>("/api/v1/auth/email/code", { method: "POST", body: JSON.stringify({ email }) }),
  loginWithEmailCode: (email: string, code: string) =>
    api<AuthState>("/api/v1/auth/email/login", { method: "POST", body: JSON.stringify({ email, code }) }),
  pushStatus: () =>
    api<{ ok: boolean; registration: { provider: string; reg_id: string; updated_at: number } | null; providers?: Record<string, Record<string, boolean>>; server_ready?: boolean }>("/api/v1/push/status"),
  savePushConfig: (payload: Record<string, Record<string, string | null>>) =>
    api<{ ok: boolean; providers: Record<string, Record<string, boolean>> }>("/api/v1/settings/push", { method: "POST", body: JSON.stringify(payload) }),
  users: () => api<{ ok: boolean; users: any[]; permissions: any[]; permission_tree?: import("../types").PermissionTreeNode[]; default_permissions?: string[] }>("/api/users"),
  guestAccess: () => api<{ ok: boolean; guest_access: boolean }>("/api/v1/users/guest-access"),
  setGuestAccess: (enabled: boolean) => api<{ ok: boolean; guest_access: boolean }>("/api/v1/users/guest-access", { method: "POST", body: JSON.stringify({ enabled }) }),
  updateUser: (payload: Record<string, unknown>) => api<{ ok: boolean; users: any[] }>("/api/users/update", { method: "POST", body: JSON.stringify(payload) }),
  deleteUser: (userId: string) => api<{ ok: boolean; deleted_user_id: string; users: any[] }>(`/api/v1/users/${encodeURIComponent(userId)}`, { method: "DELETE" }),
  episodeMedia: (bangumiId: number, signal?: AbortSignal) => api<{ ok: boolean; cover?: string; series_key?: string; series_title?: string; installment_kind?: string; installment_label?: string; series_entries?: SeriesEntry[]; items: EpisodeMedia[] }>(`/api/v1/library/${bangumiId}/episodes`, { signal }),
  episodeDownload: (bangumiId: number, episode: number) =>
    api<EpisodeDownloadStatus>(`/api/v1/library/${bangumiId}/episodes/${episode}/download`),
  episodeDownloads: (bangumiId: number, selected: string[], signal?: AbortSignal) => {
    const params = new URLSearchParams(selected.map((entry) => ["selected", entry]));
    return api<{ ok: boolean; episodes: Record<string, EpisodeDownloadStatus> }>(
      `/api/v1/library/${bangumiId}/episode-downloads?${params}`, { signal },
    );
  },
  prioritizeEpisode: (bangumiId: number, episode: number, kind?: "tv" | "sp") =>
    api<{ ok: boolean; prioritized: string[]; resumed: string[] }>(
      `/api/v1/library/${bangumiId}/episodes/${episode}/prioritize${kind === "sp" ? "?kind=sp" : ""}`,
      { method: "POST" },
    ),
  voiceCast: (bangumiId: number, signal?: AbortSignal) => api<VoiceCastPayload>(`/api/v1/library/${bangumiId}/cast`, { signal }),
  productionStaff: (bangumiId: number, signal?: AbortSignal) => api<ProductionStaffPayload>(`/api/v1/library/${bangumiId}/staff`, { signal }),
  voiceActorWorks: (personId: number) => api<VoiceActorWorksPayload>(`/api/v1/people/${personId}/works?profile=3`),
  voiceGraph: (signal?: AbortSignal) => api<VoiceGraphPayload>("/api/v1/voice-graph", { signal }),
  watchProgress: (signal?: AbortSignal) => api<{ ok: boolean; items: Record<string, WatchProgress> }>("/api/v1/watch-progress", { signal }),
  saveWatchProgress: (payload: Omit<WatchProgress, "updated_at" | "completed">) => api<{ ok: boolean; item: WatchProgress; conflict?: string | null }>("/api/v1/watch-progress", { method: "PUT", body: JSON.stringify(payload) }),
  watchRooms: () => api<{ ok: boolean; rooms: WatchRoom[] }>("/api/v1/watch-rooms"),
  watchRoom: (roomId: string) => api<{ ok: boolean; room: WatchRoom }>(`/api/v1/watch-rooms/${encodeURIComponent(roomId)}`),
  createWatchRoom: (payload: RoomMediaTarget & { name: string; title: string }, signal?: AbortSignal) =>
    api<{ ok: boolean; room: WatchRoom }>("/api/v1/watch-rooms", { signal, method: "POST", body: JSON.stringify(payload) }),
  closeWatchRoom: (roomId: string, signal?: AbortSignal) =>
    api<{ ok: boolean }>(`/api/v1/watch-rooms/${encodeURIComponent(roomId)}`, { signal, method: "DELETE" }),
  moveWatchRoom: (roomId: string, payload: RoomMediaTarget & { title?: string }, signal?: AbortSignal) =>
    api<{ ok: boolean; room: WatchRoom }>(`/api/v1/watch-rooms/${encodeURIComponent(roomId)}/move`, { signal, method: "POST", body: JSON.stringify(payload) }),
  danmaku: (bangumiId: number, episode: number, file: number, signal?: AbortSignal, onTiming?: ApiTimingObserver, kind: "tv" | "sp" = "tv") =>
    api<DanmakuPayload>(`/api/v1/danmaku?bangumi_id=${bangumiId}&episode=${episode}&file=${file}&background=1&kind=${kind}`, { signal }, onTiming),
  danmakuFonts: () => api<{ ok: boolean; fonts: DanmakuFontEntry[] }>("/api/v1/danmaku/fonts"),
  acousticCapabilities: () => api<{ ok: boolean; enabled: boolean; song_recognize_enabled: boolean; effective_song_recognize: boolean }>("/api/v1/acoustic/capabilities"),
  acousticStatus: () => api<import("../types").AcousticStatusPayload>("/api/v1/acoustic/status"),
  updateAcousticSettings: (patch: { enabled?: boolean; song_recognize_enabled?: boolean }) =>
    api<import("../types").AcousticStatusPayload>("/api/v1/acoustic/settings", { method: "PATCH", body: JSON.stringify(patch) }),
  triggerAcousticScan: (bangumiId?: number) =>
    api<import("../types").AcousticStatusPayload>("/api/v1/acoustic/scan", { method: "POST", body: JSON.stringify(bangumiId ? { bangumi_id: bangumiId } : {}) }),
  acousticEpisode: (bangumiId: number, episode: number, file: number, episodeKind: "tv" | "sp" = "tv", signal?: AbortSignal) =>
    api<import("../types").AcousticEpisodePayload>(`/api/v1/acoustic/episode?bangumi_id=${bangumiId}&episode=${episode}&file=${file}&episode_kind=${episodeKind}`, { signal }),
  recognizeAcousticEpisode: (payload: { bangumi_id: number; episode: number; file: number; episode_kind: "tv" | "sp" }) =>
    api<import("../types").AcousticEpisodePayload>("/api/v1/acoustic/recognize", { method: "POST", body: JSON.stringify(payload) }),
  danmuPlayStatus: () => api<{ ok: boolean; logged_in: boolean }>("/api/v1/danmaku/danmu/status"),
  bindDanmuPlayAccount: (token: string) => api<{ ok: boolean; logged_in: boolean }>("/api/v1/danmaku/danmu/account", {
    method: "PUT", body: JSON.stringify({ token }),
  }),
  unbindDanmuPlayAccount: () => api<{ ok: boolean; logged_in: boolean }>("/api/v1/danmaku/danmu/account", { method: "DELETE" }),
  danmuPlayMatch: (media: { bangumi_id: number; episode: number; file: number; episode_kind: "tv" | "sp" }) =>
    api<{ ok: boolean; episodeId: number; cached?: boolean }>("/api/v1/danmaku/danmu/match", { method: "POST", body: JSON.stringify(media) }),
  danmuPlaySend: (payload: { episode_id: number; text: string; mode: number; color: number; position: number }) =>
    api<{ ok: boolean; sent: boolean }>("/api/v1/danmaku/danmu/send", { method: "POST", body: JSON.stringify(payload) }),
  appLatest: () => api<{ ok: boolean; releases: AppRelease[]; latest: AppRelease | null }>("/api/v1/app/latest"),
  listInvites: () => api<{ ok: boolean; invites: InviteRecord[] }>("/api/v1/invites"),
  createInvite: (payload: { name?: string; code?: string; permissions: string[]; daily_traffic_limit_gb: number; max_uses: number; expires_days: number }) =>
    api<{ ok: boolean; invite: InviteRecord }>("/api/v1/invites", { method: "POST", body: JSON.stringify(payload) }),
  deleteInvite: (id: number) => api<{ ok: boolean }>(`/api/v1/invites/${id}`, { method: "DELETE" }),
  sendRegisterEmailCode: (inviteCode: string, email: string) =>
    api<{ ok: boolean; cooldown: number }>("/api/v1/register/email-code", { method: "POST", body: JSON.stringify({ invite_code: inviteCode, email }) }),
  registerWithInvite: (payload: { invite_code: string; email: string; code: string; username: string; password: string }) =>
    api<{ ok: boolean; user: User }>("/api/v1/register", { method: "POST", body: JSON.stringify(payload) }),
  patchLibraryMetadata: (libraryKey: string, patch: { bangumi_subject_id?: number; title?: string; original_title?: string; year?: number; clear_cover?: boolean }) =>
    api<{ ok: boolean; item: Record<string, unknown> }>(`/api/v1/library/${encodeURIComponent(libraryKey)}/metadata`, { method: "PATCH", body: JSON.stringify(patch) }),
  uploadLibraryCover: async (libraryKey: string, file: File): Promise<{ ok: boolean; item: Record<string, unknown> }> => {
    const response = await fetch(`/api/v1/library/${encodeURIComponent(libraryKey)}/cover?filename=${encodeURIComponent(file.name)}`, { method: "POST", body: file });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error((payload as { detail?: string }).detail || `HTTP ${response.status}`);
    return payload as { ok: boolean; item: Record<string, unknown> };
  },
  uiFonts: () => api<{ ok: boolean; fonts: UiFontEntry[] }>("/api/v1/ui/fonts"),
  uploadUiFont: async (file: File): Promise<{ ok: boolean; fonts: UiFontEntry[] }> => {
    const response = await fetch(`/api/v1/ui/fonts?filename=${encodeURIComponent(file.name)}`, { method: "POST", body: file });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error((payload as { detail?: string }).detail || `HTTP ${response.status}`);
    return payload as { ok: boolean; fonts: UiFontEntry[] };
  },
  deleteUiFont: (id: string) => api<{ ok: boolean; fonts: UiFontEntry[] }>(`/api/v1/ui/fonts/${encodeURIComponent(id)}`, { method: "DELETE" }),
  chooseDanmaku: (payload: { bangumi_id: number; episode: number; episode_kind?: "tv" | "sp"; file: number; episode_id: number }, signal?: AbortSignal) =>
    api<DanmakuPayload>("/api/v1/danmaku/match", { method: "POST", body: JSON.stringify(payload), signal }),
  refreshDanmaku: (payload: { bangumi_id: number; episode: number; episode_kind?: "tv" | "sp"; file: number }, signal?: AbortSignal) =>
    api<DanmakuPayload>("/api/v1/danmaku/refresh", { method: "POST", body: JSON.stringify(payload), signal }),
  rescrapeItem: (libraryKey: string) =>
    api<{ ok: boolean; item: Record<string, unknown> }>(`/api/v1/library/${encodeURIComponent(libraryKey)}/rescrape`, { method: "POST", body: "{}" }),
  auditEvents: (limit = 120) =>
    api<{ ok: boolean; events: AuditEvent[] }>(`/api/v1/audit?limit=${limit}`),
  bgmEpisodes: (subjectId: number) =>
    api<{ ok?: boolean; data?: Array<{ id: number; type?: number; ep?: number; sort?: number; name?: string; name_cn?: string }> }>(`/api/v1/bgm/episodes?subject_id=${subjectId}`),
  bgmComments: (epId: number, userId: string) =>
    api<{ ok: boolean; html: string; erasable: number[] }>(`/api/v1/bgm/ep/${epId}/comments`, { headers: ownerHeaders(userId) }),
  bgmPostComment: (epId: number, content: string, userId: string) =>
    api<{ ok: boolean }>(`/api/v1/bgm/ep/${epId}/comments`, { headers: ownerHeaders(userId), method: "POST", body: JSON.stringify({ content }) }),
  bgmDeleteComment: (epId: number, commentId: number, userId: string) =>
    api<{ ok: boolean; status?: number }>(`/api/v1/bgm/ep/${epId}/comments/${commentId}/delete`, { headers: ownerHeaders(userId), method: "POST" }),
  bgmSession: (userId: string) =>
    api<{ ok: boolean; bound: boolean; nickname?: string | null; avatar?: string | null }>("/api/v1/bgm/session", { headers: ownerHeaders(userId) }),
  bgmUploadSession: (cookie: string, ua: string, userId: string) =>
    api<{ ok: boolean; bound: boolean; nickname?: string | null; avatar?: string | null; verified?: boolean }>("/api/v1/bgm/session", { headers: ownerHeaders(userId), method: "POST", body: JSON.stringify({ cookie, ua }) }),
  bgmUnbindSession: (userId: string) =>
    api<{ ok: boolean; bound: boolean }>("/api/v1/bgm/session", { headers: ownerHeaders(userId), method: "DELETE" }),
  bgmRateSubject: (subjectId: number, rating: number, comment: string, interest: "wish" | "do" | "collect" | "on_hold" | "dropped", userId: string) =>
    api<{ ok: boolean; rating: number }>(`/api/v1/bgm/subject/${subjectId}/rate`, { headers: ownerHeaders(userId), method: "POST", body: JSON.stringify({ rating, comment, interest }) }),
  mcpServers: () => api<McpServersPayload>("/api/v1/admin/mcp/servers"),
  saveGlmWebSearchMcp: (payload: {
    enabled: boolean;
    region: "cn" | "intl" | "custom";
    url?: string;
    auth_token?: string;
    clear_auth_token?: boolean;
    use_proxy?: boolean;
    timeout_seconds?: number;
  }) => api<McpServersPayload>("/api/v1/admin/mcp/builtin/glm-web-search", { method: "PUT", body: JSON.stringify(payload) }),
  saveMcpServer: (payload: {
    id?: string;
    name: string;
    transport: "streamable_http" | "sse";
    url: string;
    enabled: boolean;
    auth_token?: string;
    clear_auth_token?: boolean;
    headers?: Record<string, string>;
    use_proxy?: boolean;
    timeout_seconds?: number;
    effect?: "read" | "mutate";
    allowed_tools?: string[];
    denied_tools?: string[];
  }, editingId?: string) =>
    api<McpServersPayload>(
      editingId ? `/api/v1/admin/mcp/servers/${encodeURIComponent(editingId)}` : "/api/v1/admin/mcp/servers",
      { method: editingId ? "PUT" : "POST", body: JSON.stringify(payload) },
    ),
  deleteMcpServer: (serverId: string) =>
    api<McpServersPayload>(`/api/v1/admin/mcp/servers/${encodeURIComponent(serverId)}`, { method: "DELETE" }),
  testMcpServer: (serverId: string) =>
    api<McpTestResult>(`/api/v1/admin/mcp/servers/${encodeURIComponent(serverId)}/test`, { method: "POST", body: "{}" }),
  importMcpServersJson: (jsonText: string) =>
    api<McpServersPayload>("/api/v1/admin/mcp/import-json", { method: "POST", body: JSON.stringify({ json: jsonText }) }),
};
