import { tNow } from "../i18n";
import { api, ApiError } from "./api";

export const QB_QUEUE_POLICY_QUERY_KEY = ["qb-queue-policy"] as const;
export const QB_QUEUE_FIELDS = [
  "queueing_enabled", "dont_count_slow_torrents", "slow_torrent_dl_rate_threshold",
  "slow_torrent_ul_rate_threshold", "slow_torrent_inactive_timer",
] as const;
export type QbQueueField = typeof QB_QUEUE_FIELDS[number];
export type QbQueuePreferences = Partial<Record<QbQueueField, boolean | number>>;
export interface QbQueuePolicy {
  ok: true;
  supported_fields: string[];
  preferences: QbQueuePreferences;
  queue_enabled: boolean | null;
  legacy_managed_paused: Array<{ hash: string; name: string; state: string; status: "paused" | "running" | "unknown" }>;
  legacy_query_status: "available" | "unavailable";
  deprecated_fields: string[];
}
export type QbLegacyReport = Pick<QbQueuePolicy, "legacy_managed_paused" | "legacy_query_status">;
export class QbQueueReadError extends ApiError {
  constructor(status: number, readonly legacyReport?: QbLegacyReport) {
    super(tNow("set.qbqueue.readFailed"), status);
  }
}
const record = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === "object" && !Array.isArray(value);
function readLegacyErrorReport(payload: unknown): QbLegacyReport | undefined {
  const detail = record(payload) && record(payload.detail) ? payload.detail : undefined;
  if (!detail || !Array.isArray(detail.legacy_managed_paused)) return undefined;
  const rows = detail.legacy_managed_paused.filter(record).map<QbQueuePolicy["legacy_managed_paused"][number]>((item) => ({
    hash: typeof item.hash === "string" ? item.hash : "",
    name: typeof item.name === "string" ? item.name : "",
    state: "",
    status: item.status === "paused" || item.status === "running" ? item.status : "unknown",
  }));
  return { legacy_managed_paused: rows, legacy_query_status: detail.legacy_query_status === "available" ? "available" : "unavailable" };
}
const path = "/api/v1/settings/qb/queue-policy";
export async function readQbQueuePolicy(signal?: AbortSignal): Promise<QbQueuePolicy> {
  const response = await fetch(path, { signal, credentials: "same-origin" });
  const payload: unknown = await response.json();
  if (!response.ok) throw new QbQueueReadError(response.status, response.status === 502 ? readLegacyErrorReport(payload) : undefined);
  const data = payload as QbQueuePolicy;
  if (!record(data) || data.ok !== true || !Array.isArray(data.supported_fields) || !data.preferences || typeof data.preferences !== "object") {
    throw new Error(tNow("set.qbqueue.invalidPayload"));
  }
  return data;
}
export async function saveQbQueuePolicy(delta: QbQueuePreferences): Promise<QbQueuePolicy> {
  await api<QbQueuePolicy>(path, { method: "PUT", body: JSON.stringify(delta) });
  const actual = await readQbQueuePolicy();
  if (QB_QUEUE_FIELDS.some((field) => Object.hasOwn(delta, field) && (!actual.supported_fields.includes(field) || actual.preferences[field] !== delta[field]))) {
    throw new Error(tNow("set.qbqueue.mismatch"));
  }
  return actual;
}
