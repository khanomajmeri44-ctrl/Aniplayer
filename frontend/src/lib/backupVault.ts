import { tNow, type MessageKey } from "../i18n";
import { ApiError, UNAUTHORIZED_EVENT } from "./api";

/** POST /api/v1/backup/* — 全量加密备份的导出/检查/导入（仅管理员）。
 *  展示文案约定：BACKUP_TABLE_LABELS 的表名显示名与通用请求错误存消息键，
 *  渲染/抛错时经 t()/tNow() 解析；table 的键名（users/media_roots…）是逻辑键。 */

export interface BackupSummary {
  ok: boolean;
  format?: string;
  backup_version?: number;
  app_version?: string;
  created_at?: string;
  secret_files?: string[];
  tables?: Record<string, number>;
}

export interface BackupImportResult extends BackupSummary {
  safety_backup?: string | null;
  restart_required?: boolean;
}

async function responseError(response: Response): Promise<Error> {
  let message = tNow("set.bak.requestFailed", { status: response.status });
  try {
    const payload = await response.json();
    const detail = (payload as { detail?: unknown } | null)?.detail;
    if (typeof detail === "string" && detail) message = detail;
  } catch {
    /* 非 JSON 响应保留通用文案 */
  }
  return new ApiError(message, response.status);
}

function announceSessionExpiry(path: string, status: number): void {
  if (status === 401 && typeof window !== "undefined") {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
}

export async function exportBackupBundle(password: string): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch("/api/v1/backup/export", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
  });
  if (!response.ok) {
    announceSessionExpiry("/api/v1/backup/export", response.status);
    throw await responseError(response);
  }
  const disposition = response.headers.get("content-disposition") || "";
  const match = /filename="?([^";]+)"?/.exec(disposition);
  return { blob: await response.blob(), filename: match?.[1] || "aniplayer-backup.anipbk" };
}

async function postBundle<T>(endpoint: string, file: File, password: string): Promise<T> {
  const form = new FormData();
  form.append("file", file);
  form.append("password", password);
  const response = await fetch(endpoint, { method: "POST", credentials: "same-origin", body: form });
  if (!response.ok) {
    announceSessionExpiry(endpoint, response.status);
    throw await responseError(response);
  }
  return response.json() as Promise<T>;
}

export function inspectBackupBundle(file: File, password: string): Promise<BackupSummary> {
  return postBundle<BackupSummary>("/api/v1/backup/inspect", file, password);
}

export function importBackupBundle(file: File, password: string): Promise<BackupImportResult> {
  return postBundle<BackupImportResult>("/api/v1/backup/import", file, password);
}

export const BACKUP_TABLE_LABELS: Record<string, MessageKey> = {
  users: "set.bak.table.users",
  media_roots: "set.bak.table.mediaRoots",
  media_items: "set.bak.table.mediaItems",
  media_files: "set.bak.table.mediaFiles",
  subscription_bangumi: "set.bak.table.subscriptionBangumi",
  subscription_rss: "set.bak.table.subscriptionRss",
  subscription_torrent: "set.bak.table.subscriptionTorrent",
  user_preferences: "set.bak.table.userPreferences",
  invite_codes: "set.bak.table.inviteCodes",
  scrape_candidates: "set.bak.table.scrapeCandidates",
  agent_threads: "set.bak.table.agentThreads",
  agent_messages: "set.bak.table.agentMessages",
  agent_runs: "set.bak.table.agentRuns",
  cache_entries: "set.bak.table.cacheEntries",
  audit_events: "set.bak.table.auditEvents",
};
