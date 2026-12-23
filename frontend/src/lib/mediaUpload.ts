import { useSyncExternalStore } from "react";
import { tNow } from "../i18n";

/** 本地换源分片直传客户端 (2026-11-03)。
 *
 * 走 /api/v1/uploads 会话: create(跨会话续传匹配) → 8MiB 分片(精确到分片
 * ACK 的进度/速度/ETA) → complete(携带换源意图, 服务端执行与兼容端点一致的
 * 落盘+qB 终结编排)。续传还要求文件采样和上传目标匹配。
 */

export type MediaUploadPhase = "uploading" | "installing";

export interface MediaUploadState {
  phase: MediaUploadPhase;
  progress: number;
  filename: string;
  speedBps?: number;
  etaSeconds?: number;
  resumed?: boolean;
}

const activeMediaUploads = new Map<string, MediaUploadState>();
const mediaUploadListeners = new Set<() => void>();

function notifyMediaUploads() {
  mediaUploadListeners.forEach((listener) => listener());
}

export function beginMediaUpload(key: string, filename: string): boolean {
  if (activeMediaUploads.has(key)) return false;
  activeMediaUploads.set(key, { phase: "uploading", progress: 0, filename });
  notifyMediaUploads();
  return true;
}

export function updateMediaUpload(key: string, patch: Partial<MediaUploadState>) {
  const current = activeMediaUploads.get(key);
  if (!current) return;
  activeMediaUploads.set(key, { ...current, ...patch });
  notifyMediaUploads();
}

export function finishMediaUpload(key: string) {
  if (!activeMediaUploads.delete(key)) return;
  notifyMediaUploads();
}

export function useMediaUpload(key: string): MediaUploadState | null {
  return useSyncExternalStore(
    (listener) => {
      mediaUploadListeners.add(listener);
      return () => mediaUploadListeners.delete(listener);
    },
    () => activeMediaUploads.get(key) || null,
  );
}

export class MediaUploadError extends Error {
  kind: "size_mismatch" | "server" | "network" | "aborted";
  payload?: Record<string, unknown>;

  constructor(kind: MediaUploadError["kind"], message: string, payload?: Record<string, unknown>) {
    super(message);
    this.name = "MediaUploadError";
    this.kind = kind;
    this.payload = payload;
  }
}

export function formatRate(speedBps: number | undefined): string {
  if (!speedBps || speedBps <= 0 || !Number.isFinite(speedBps)) return "";
  const units = ["B/s", "KB/s", "MB/s", "GB/s"];
  let value = speedBps;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
  return `${value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

export function formatEta(seconds: number | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return "";
  if (seconds >= 3600) return tNow("detail.mediaUpload.etaHours", { hours: Math.ceil(seconds / 3600) });
  if (seconds >= 60) return tNow("detail.mediaUpload.etaMinutes", { minutes: Math.ceil(seconds / 60) });
  return tNow("detail.mediaUpload.etaSeconds", { seconds: Math.max(1, Math.round(seconds)) });
}

interface SessionUpload {
  id: string;
  received_size: number;
  total_size: number;
  chunk_size: number;
  resumed?: boolean;
}

interface CreateResponse { ok: boolean; upload: SessionUpload }

type CompleteResponse = {
  ok?: boolean;
  upload?: { id: string; state: string };
  result?: Record<string, unknown>;
  message?: string;
  error?: string;
  size_mismatch?: boolean;
  detail?: string | Array<{ msg?: string }>;
};

const OFFSET_PATTERN = /expected (-?\d+)/;

async function readError(response: Response): Promise<{ message: string; payload: Record<string, unknown> }> {
  let payload: Record<string, unknown> = {};
  try { payload = await response.json() as Record<string, unknown>; } catch { /* 非 JSON 错误体 */ }
  const detail = payload.detail;
  const detailText = typeof detail === "string" ? detail
    : Array.isArray(detail) ? detail.map((item) => String(item?.msg || "")).filter(Boolean).join("；") : "";
  const errorText = typeof payload.error === "string" ? payload.error : "";
  const messageText = typeof payload.message === "string" ? payload.message : "";
  const message = errorText || messageText || detailText || `HTTP ${response.status}`;
  return { message, payload };
}

export interface RunMediaUploadParams {
  file: File;
  uploadKey: string;
  /** complete 时提交的换源意图 (mode/hash/bangumi_id/episode/...); 每次重试都重新构造。 */
  buildIntent: () => Record<string, unknown>;
  signal?: AbortSignal;
  /** 每个分片 ACK / 阶段切换后的合并状态 (批量 UI 的总进度用)。 */
  onState?: (state: MediaUploadState) => void;
}

export interface MediaUploadOutcome {
  result: Record<string, unknown>;
  resumed: boolean;
  message: string;
}

async function uploadResumeKey(file: File, uploadKey: string, intent: Record<string, unknown>): Promise<string> {
  // Sample a few small ranges to recognize a reselected file without reading
  // the entire video before uploading. This is a resume hint, not a checksum.
  const sampleSize = 4096;
  const last = Math.max(0, file.size - sampleSize);
  const offsets = new Set([0, Math.floor(last / 4), Math.floor(last / 2), Math.floor(last * 3 / 4), last]);
  const ranges = await Promise.all([...offsets].map((offset) => file.slice(offset, offset + sampleSize).arrayBuffer()));
  const identity = new TextEncoder().encode(JSON.stringify([
    uploadKey, file.lastModified, intent.mode, intent.bangumi_id, intent.episode, intent.episode_kind,
    intent.hash, intent.torrent_id, intent.source_hash, intent.source_url,
    intent.target_version, intent.conflict_policy, intent.overwrite, intent.confirm_combined_span,
  ]));
  let hash = 0xcbf29ce484222325n;
  for (const bytes of [identity, ...ranges.map((range) => new Uint8Array(range))]) {
    for (const byte of bytes) {
      hash = BigInt.asUintN(64, (hash ^ BigInt(byte)) * 0x100000001b3n);
    }
  }
  return `v1-${hash.toString(16).padStart(16, "0")}`;
}

export async function runMediaUpload(params: RunMediaUploadParams): Promise<MediaUploadOutcome> {
  const { file, uploadKey, buildIntent, signal } = params;
  if (!beginMediaUpload(uploadKey, file.name)) {
    throw new MediaUploadError("server", tNow("detail.mediaUpload.conflict"));
  }
  const emit = (patch: Partial<MediaUploadState>) => {
    updateMediaUpload(uploadKey, patch);
    const merged = activeMediaUploads.get(uploadKey);
    if (merged) params.onState?.(merged);
  };
  try {
    const intent = buildIntent();
    const resumeKey = await uploadResumeKey(file, uploadKey, intent);
    const created = await fetch("/api/v1/uploads", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        filename: file.name,
        total_size: file.size,
        metadata: { ...intent, resume_key: resumeKey },
      }),
      signal,
    });
    if (!created.ok) {
      const { message } = await readError(created);
      throw new MediaUploadError("server", message);
    }
    const session = ((await created.json()) as CreateResponse).upload;
    // chunk_size 以服务端会话为准 (append 校验分片不得大于它, 客户端钳制只会自找 400)。
    const chunkSize = session.chunk_size || 8 * 1024 * 1024;
    let offset = Math.min(session.received_size || 0, file.size);
    const resumed = session.resumed === true && offset > 0;
    if (resumed) emit({ resumed: true, progress: offset / file.size });

    // 速度/ETA: 以「分片 ACK」为采样点 (浏览器 xhr upload 口径会把本地缓冲
    // 当已发送, 分片确认才是服务端真实收到的字节)。
    const samples: Array<{ at: number; bytes: number }> = [];
    let smoothed: number | null = null;
    let resyncs = 0;
    while (offset < file.size) {
      if (signal?.aborted) throw new MediaUploadError("aborted", tNow("detail.mediaUpload.aborted"));
      const end = Math.min(offset + chunkSize, file.size);
      const response = await fetch(`/api/v1/uploads/${encodeURIComponent(session.id)}/chunks`, {
        method: "PUT",
        credentials: "same-origin",
        headers: { "Upload-Offset": String(offset), "Content-Type": "application/octet-stream" },
        body: file.slice(offset, end),
        signal,
      });
      if (response.status === 409) {
        const { message } = await readError(response);
        const expected = Number(OFFSET_PATTERN.exec(message)?.[1] ?? "-1");
        if (expected >= 0 && expected <= file.size && resyncs < 2) {
          resyncs += 1;
          offset = expected;
          emit({ progress: offset / file.size });
          continue;
        }
        throw new MediaUploadError("server", message);
      }
      if (!response.ok) {
        const { message } = await readError(response);
        throw new MediaUploadError("server", message);
      }
      offset = end;
      const now = performance.now();
      samples.push({ at: now, bytes: offset });
      while (samples.length > 6 || (samples.length > 2 && now - samples[0].at > 4000)) samples.shift();
      if (samples.length >= 2) {
        const first = samples[0];
        const instant = (offset - first.bytes) / Math.max(1, (now - first.at) / 1000);
        smoothed = smoothed == null ? instant : smoothed * 0.7 + instant * 0.3;
      }
      emit({
        progress: offset / file.size,
        phase: "uploading",
        speedBps: smoothed ?? undefined,
        etaSeconds: smoothed && smoothed > 0 ? (file.size - offset) / smoothed : undefined,
      });
    }

    emit({ progress: 1, phase: "installing" });
    const completed = await fetch(`/api/v1/uploads/${encodeURIComponent(session.id)}/complete`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ metadata: intent }),
      signal,
    });
    const completedPayload = (await completed.json().catch(() => ({}))) as CompleteResponse;
    if (completed.status === 409 && completedPayload.size_mismatch) {
      throw new MediaUploadError("size_mismatch", completedPayload.error || tNow("detail.mediaUpload.sizeMismatch"), completedPayload);
    }
    if (!completed.ok) {
      const detail = completedPayload.detail;
      const message = completedPayload.error
        || (typeof detail === "string" ? detail : Array.isArray(detail) ? detail.map((item) => String(item?.msg || "")).join("；") : "")
        || tNow("detail.mediaUpload.failedHttp", { status: completed.status });
      throw new MediaUploadError("server", message);
    }
    const result = completedPayload.result || {};
    const message = String((result as { message?: string }).message || completedPayload.message || tNow("detail.mediaUpload.done"));
    emit({ phase: "installing", progress: 1 });
    return { result, resumed, message };
  } catch (error) {
    if (error instanceof MediaUploadError) throw error;
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new MediaUploadError("aborted", tNow("detail.mediaUpload.aborted"));
    }
    throw new MediaUploadError("network", tNow("detail.mediaUpload.networkBroken"));
  } finally {
    finishMediaUpload(uploadKey);
  }
}
