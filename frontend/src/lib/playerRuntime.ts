export { clientActionKey as playbackClientId } from "./actionKey";

import { tNow } from "../i18n";

export type ActiveTranscode = {
  key: string;
  clientId: string;
  /** Validated final absolute media end, owned by this exact lease. */
  completedEnd?: number;
};

type TranscodeStopTransport = {
  sendBeacon?: (url: string, data: Blob) => boolean;
  fetch: typeof fetch;
};

type NativeHlsMedia = {
  src: string;
  addEventListener: (type: "loadedmetadata" | "error", listener: EventListener) => void;
  removeEventListener: (type: "loadedmetadata" | "error", listener: EventListener) => void;
};

/** A transcode lease is usable while the encode is live, pending, or finished. */
export function transcodeLeaseAlive(status: { status?: string; ready?: boolean }): boolean {
  if (status.ready) return true;
  const state = String(status.status || "");
  return state === "running" || state === "queued";
}

/**
 * The server reports how far the HLS encode has reached (`transcoded_until`,
 * in source-media seconds). A seek target past that frontier must wait for
 * ffmpeg to catch up, which deserves its own playback feedback.
 */
export function seekAheadOfTranscodeFrontier(position: number, transcodedUntil: number, tolerance = 1): boolean {
  if (!Number.isFinite(transcodedUntil) || transcodedUntil <= 0) return false;
  const safePosition = Number.isFinite(position) ? position : 0;
  return safePosition > transcodedUntil - tolerance;
}

export function shouldPersistProgress(hasPlayed: boolean, position: number): boolean {
  const safePosition = Number.isFinite(position) ? position : 0;
  return hasPlayed || safePosition > 0;
}

export function localProgressBucket(position: number, intervalSeconds = 5): number | null {
  if (!Number.isFinite(position) || position < 0 || !Number.isFinite(intervalSeconds) || intervalSeconds <= 0) {
    return null;
  }
  return Math.floor(position / intervalSeconds);
}

export function releaseBurnSubtitleLease(
  lease: ActiveTranscode | null,
  stopTranscode: (lease: ActiveTranscode | null, keepalive?: boolean) => void,
): null {
  stopTranscode(lease, true);
  return null;
}

export function rangeCommitHandlers(
  readDraft: () => number,
  apply: (value: number) => void,
): { onPointerUp: () => void; onBlur: () => void; onKeyUp: () => void } {
  let lastCommitted: number | undefined;
  const commit = () => {
    const value = readDraft();
    if (Object.is(value, lastCommitted)) return;
    lastCommitted = value;
    apply(value);
  };
  return { onPointerUp: commit, onBlur: commit, onKeyUp: commit };
}

export function subtitleTrackUrl(params: {
  bangumiId: number;
  episode: number;
  file: number;
  subtitleId: string;
  offset: number;
  sourceStartTime: number;
  line?: number;
  size?: number;
  offsetX?: number;
  styleVersion?: string;
  kind?: "tv" | "sp";
  sourceVersion?: string;
}): string {
  const kindQuery = params.kind === "sp" ? "&kind=sp" : "";
  const lineQuery = typeof params.line === "number" && Number.isFinite(params.line) ? `&line=${params.line}` : "";
  const sizeQuery = typeof params.size === "number" && Number.isFinite(params.size) ? `&size=${params.size}` : "";
  const offsetXQuery = typeof params.offsetX === "number" && Number.isFinite(params.offsetX) && Math.abs(params.offsetX) >= 0.05
    ? `&offset_x=${Math.round(Math.min(40, Math.max(-40, params.offsetX)))}`
    : "";
  const styleQuery = params.styleVersion ? `&sv=${encodeURIComponent(params.styleVersion)}` : "";
  const sourceQuery = params.sourceVersion ? `&source_version=${encodeURIComponent(params.sourceVersion)}` : "";
  return `/api/subtitles/vtt?bangumi_id=${params.bangumiId}&episode=${params.episode}&file=${params.file}&subtitle=${encodeURIComponent(params.subtitleId)}&offset=${params.offset}&source_start=${params.sourceStartTime.toFixed(3)}${lineQuery}${sizeQuery}${offsetXQuery}${styleQuery}${kindQuery}${sourceQuery}`;
}

export function attachNativeHls(
  video: NativeHlsMedia,
  url: string,
  timeoutMs = 12_000,
  signal?: AbortSignal,
): Promise<void> {  return new Promise<void>((resolve, reject) => {
    let settled = false;
    const cleanup = () => {
      globalThis.clearTimeout(timeout);
      video.removeEventListener("loadedmetadata", onLoadedMetadata);
      video.removeEventListener("error", onError);
      signal?.removeEventListener("abort", onAbort);
    };
    const finish = (reason?: Error) => {
      if (settled) return;
      settled = true;
      cleanup();
      if (reason) reject(reason);
      else resolve();
    };
    const onAbort = () => finish(new DOMException("Canceled", "AbortError"));
    const onLoadedMetadata: EventListener = () => finish();
    const onError: EventListener = () => finish(new Error(tNow("watch.playerRuntime.compatLoadFailed")));
    const timeout = globalThis.setTimeout(() => finish(new Error(tNow("watch.playerRuntime.manifestTimeout"))), timeoutMs);
    video.addEventListener("loadedmetadata", onLoadedMetadata);
    video.addEventListener("error", onError);
    signal?.addEventListener("abort", onAbort, { once: true });
    if (signal?.aborted) onAbort();
    else video.src = url;
  });
}

/** Clear only the abandoned URL, never a newer source that replaced it. */
export function clearAbortedNativeSource(
  video: { getAttribute(name: string): string | null; removeAttribute(name: string): void; load(): void },
  url: string,
): void {
  if (video.getAttribute("src") !== url) return;
  video.removeAttribute("src");
  video.load();
}

export function sendTranscodeStop(
  lease: ActiveTranscode | null,
  keepalive = false,
  transport?: TranscodeStopTransport,
): void {
  if (!lease?.key) return;
  const body = JSON.stringify({ key: lease.key, client_id: lease.clientId });
  const activeTransport = transport || {
    sendBeacon: typeof navigator !== "undefined" && typeof navigator.sendBeacon === "function"
      ? navigator.sendBeacon.bind(navigator)
      : undefined,
    // fetch 必须绑定 globalThis：作为 transport 对象的方法调用时 this
    // 不是全局对象，Chrome 抛 "Illegal invocation"，被下面的 .catch
    // 静默吞掉——stop 请求从未离开页面（浏览器探针 CDP 抓包证实）。
    fetch: globalThis.fetch.bind(globalThis),
  };
  if (keepalive && activeTransport.sendBeacon) {
    try {
      const queued = activeTransport.sendBeacon(
        "/api/transcode/stop",
        new Blob([body], { type: "application/json" }),
      );
      if (queued) return;
    } catch {
      // Fall through to a keepalive request when the browser rejects Beacon.
    }
  }
  void activeTransport.fetch("/api/transcode/stop", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body,
    keepalive,
  }).catch(() => undefined);
}
