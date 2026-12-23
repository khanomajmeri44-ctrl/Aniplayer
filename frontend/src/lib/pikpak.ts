import { isMessageKey, type TranslateFn } from "../i18n";

export interface PikPakTraffic {
  used_bytes?: number;
  used_gb?: number;
  limit_gb?: number;
  unlimited?: boolean;
}

export interface PikPakFailure {
  code: string;
  stage: string;
  retry: string;
}

/** 任务页「PikPak 救种」行: 云端离线任务的安全投影(不含磁力/路径/原始错误)。 */
export interface PikPakRescueTask {
  hash: string;
  name: string;
  phase: string;
  phase_label: string;
  progress: number;
  size: number;
  completed_size: number;
  download_speed: number;
  eta_seconds: number;
  queue_position: number;
  submitted_at: number;
  updated_at: number;
  retrieve: string;
  failure?: PikPakFailure | null;
  retry_id?: string;
  retry_pending?: boolean;
  cleanup?: string;
}

export interface PikPakRescuePayload {
  ok: boolean;
  enabled: boolean;
  bound: boolean;
  proxy_ready: boolean;
  stalled_hours: number;
  rolling_enabled?: boolean;
  traffic?: PikPakTraffic;
  cleanup_pending?: number;
  released_videos?: number;
  items: PikPakRescueTask[];
  failures?: PikPakRescueTask[];
  failure_counts?: Record<string, number>;
}

export function reasonLabel(code: string, t: TranslateFn): string {
  const key = "pikpak.reason." + code;
  return isMessageKey(key) ? t(key) : t("pikpak.reason.unknown");
}

export function retryLabel(status: string, t: TranslateFn): string {
  const key = "pikpak.retry." + status;
  return isMessageKey(key) ? t(key) : t("pikpak.retry.check");
}

export function stageLabel(stage: string, t: TranslateFn): string {
  const key = "tasks.pikpak.stage." + stage;
  return isMessageKey(key) ? t(key) : t("tasks.status.failed");
}

export function rescuePhase(row: PikPakRescueTask, t: TranslateFn): string {
  if (row.failure) return stageLabel(row.failure.stage, t);
  if (row.retrieve === "queued") return t("tasks.pikpak.await");
  if (row.retrieve === "running") return t("tasks.pikpak.retrieving");
  if (row.phase === "submitted") return t("tasks.pikpak.queued");
  if (row.phase === "running") return t("tasks.pikpak.running");
  if (row.phase === "complete") return t("tasks.pikpak.awaitInfo");
  if (row.phase === "error" || row.phase === "failed") return t("tasks.status.failed");
  return row.phase_label;
}

export function rescueRows(payload?: PikPakRescuePayload): PikPakRescueTask[] {
  return [...(payload?.items ?? []), ...(payload?.failures ?? [])];
}

export function needsAttention(row: PikPakRescueTask): boolean {
  return Boolean(row.failure) || row.phase === "error" || row.phase === "failed";
}

export function matchingRescues(rows: PikPakRescueTask[], filter: string): PikPakRescueTask[] {
  if (filter === "all") return rows;
  if (filter === "finished") return [];
  return rows.filter((row) => needsAttention(row) === (filter === "attention"));
}
