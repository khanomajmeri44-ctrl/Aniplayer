import { api, ApiError, isNetworkError } from "./api";
import { abortable, abortableDelay } from "./abortable";
import { readStartupMetadata } from "./startupMetadata";
import { pendingShouldOverrideServer, type PendingProgress } from "./offlineProgress";
import { watchMediaKey, type WatchProgress } from "./watchProgress";
import type { ApiRequestTiming } from "./apiTiming";
import { tNow } from "../i18n";

type StartupReads<M, S> = {
  metadata: Promise<M>;
  subtitles: Promise<S[]>;
  progress: Promise<Record<string, WatchProgress>>;
};
type MediaIdentity = { bangumiId: number; episode: number; file: number; kind?: "tv" | "sp"; sourceVersion?: string };
export type StartupStageObserver = (stage: keyof StartupReads<unknown, unknown>, status: "complete" | "failed", timings: readonly ApiRequestTiming[]) => void;

/** One episode attempt owns the transport. Consumers can stop observing it
 * independently; only the last consumer leaving cancels its shared reads. */
export class EpisodeStartupAttempt<M = unknown, S = unknown> {
  private readonly controller = new AbortController();
  private readonly consumers = new Set<AbortSignal>();
  private reads: StartupReads<M, S> | null = null;
  private progressFailed = false;
  private readonly timings: Record<keyof StartupReads<M, S>, ApiRequestTiming[]> = { metadata: [], subtitles: [], progress: [] };

  constructor(private readonly media: MediaIdentity, private readonly onMetadataRetry: (attempt: number) => void = () => undefined) {}
  get aborted(): boolean { return this.controller.signal.aborted; }

  consume(signal: AbortSignal, onStage?: StartupStageObserver): StartupReads<M, S> {
    signal.throwIfAborted();
    this.controller.signal.throwIfAborted();
    this.consumers.add(signal);
    signal.addEventListener("abort", () => {
      this.consumers.delete(signal);
      if (this.consumers.size === 0) this.controller.abort(signal.reason);
    }, { once: true });
    if (!this.reads) {
      const { bangumiId, episode, file, kind, sourceVersion } = this.media;
      const query = `bangumi_id=${bangumiId}&episode=${episode}&file=${file}${kind === "sp" ? "&kind=sp" : ""}`;
      const sourceQuery = sourceVersion ? `${query}&source_version=${encodeURIComponent(sourceVersion)}` : query;
      const sharedSignal = this.controller.signal;
      this.reads = {
        metadata: readStartupMetadata<M>(`/api/video/meta?${sourceQuery}`, sharedSignal, this.onMetadataRetry, timing => this.timings.metadata.push(timing)),
        subtitles: api<{ subtitles?: S[] }>(`/api/subtitles?${sourceQuery}`, { signal: sharedSignal }, timing => this.timings.subtitles.push(timing)).then((payload) => payload.subtitles || []),
        progress: this.startProgress(query, sharedSignal),
      };
    }
    // Observers belong to the consumer, not to shared/speculative transport.
    // A canceled or older page must not report stages into its replacement.
    const notify = (stage: keyof StartupReads<M, S>, status: "complete" | "failed") => {
      if (signal.aborted) return;
      try { onStage?.(stage, status, this.timings[stage].map(timing => ({ ...timing }))); } catch { /* Diagnostics cannot fail playback or replace transport errors. */ }
    };
    const observe = <T>(stage: keyof StartupReads<M, S>, read: Promise<T>) => abortable(read, signal).then(
      value => { notify(stage, "complete"); return value; },
      error => { notify(stage, "failed"); throw error; },
    );
    return { metadata: observe("metadata", this.reads.metadata), subtitles: observe("subtitles", this.reads.subtitles), progress: observe("progress", this.reads.progress) };
  }

  /** Every source-opening control shares this authority. Retry only a failed
   * progress read; do not duplicate metadata/subtitle transport or encoders. */
  progressForPlayback(signal: AbortSignal): Promise<Record<string, WatchProgress>> {
    signal.throwIfAborted();
    this.controller.signal.throwIfAborted();
    if (this.reads && this.progressFailed) {
      const { bangumiId, episode, file, kind } = this.media;
      this.reads.progress = this.startProgress(`bangumi_id=${bangumiId}&episode=${episode}&file=${file}${kind === "sp" ? "&kind=sp" : ""}`, this.controller.signal);
    }
    const reads = this.consume(signal);
    void Promise.allSettled([reads.metadata, reads.subtitles]);
    return reads.progress;
  }

  private startProgress(query: string, signal: AbortSignal): Promise<Record<string, WatchProgress>> {
    this.progressFailed = false;
    return this.readProgress(query, signal).catch(error => { this.progressFailed = true; throw error; });
  }

  private async readProgress(query: string, signal: AbortSignal): Promise<Record<string, WatchProgress>> {
    const controller = new AbortController();
    const cancel = () => controller.abort(signal.reason);
    signal.addEventListener("abort", cancel, { once: true });
    // A slow read is not evidence of absent history. Match the metadata budget
    // and fail visibly instead of silently selecting a stale browser position.
    const timer = setTimeout(() => controller.abort(new DOMException(tNow("watch.episodeStartup.progressTimeout"), "TimeoutError")), 15_000);
    const request = async <T>(path: string): Promise<T> => {
      for (let attempt = 0; ; attempt++) {
        controller.signal.throwIfAborted();
        try {
          return await abortable(api<T>(path, { signal: controller.signal }, timing => this.timings.progress.push(timing)), controller.signal);
        } catch (error) {
          if (controller.signal.aborted || !isNetworkError(error) || attempt >= 2) throw error;
          await abortableDelay(500 * (attempt + 1), controller.signal);
        }
      }
    };
    try {
      try {
        const payload = await request<{ item?: WatchProgress | null }>(`/api/v1/watch-progress/item?${query}`);
        const { bangumiId, episode, file, kind } = this.media;
        return payload.item ? { [watchMediaKey(bangumiId, episode, file, kind)]: payload.item } : {};
      } catch (error) {
        // A successful null item means no history; only old servers need the
        // complete progress collection. Both requests share the same deadline.
        if (!(error instanceof ApiError) || ![404, 405].includes(error.status)) throw error;
        const payload = await request<{ items?: Record<string, WatchProgress> }>("/api/v1/watch-progress");
        return payload.items || {};
      }
    } finally { clearTimeout(timer); signal.removeEventListener("abort", cancel); }
  }
}

/** Shared resume authority for both prewarm and actual source selection. */
export function startupResumePosition(remote: WatchProgress | undefined, pending: PendingProgress | null, localPosition: number): number {
  const authoritative = pending && pendingShouldOverrideServer(pending, remote) ? pending : remote;
  const position = authoritative ? Number(authoritative.position || 0) : localPosition;
  const duration = Number(authoritative?.duration || 0);
  // The completed badge uses a duration-aware near-end margin; only an actual
  // end restarts this explicitly opened episode instead of instantly advancing.
  if (Number.isFinite(duration) && duration > 0 && position >= duration) return 0;
  return Number.isFinite(position) ? Math.max(0, position) : 0;
}

/** Near-end completion rule shared with the server: clips shorter than 90s use
 * a 20% margin instead of an absolute one, otherwise position 0 is complete. */
export function watchProgressCompleted(position: number, duration: number): boolean {
  if (!Number.isFinite(duration) || duration <= 0) return false;
  const safePosition = Number.isFinite(position) ? position : 0;
  return safePosition >= duration - Math.min(90, duration * 0.2);
}

/** The formal consumer can proceed without canceling the underlying subtitle
 * catalog: it remains observable by the late-track handler and prewarm. */
export function boundedStartupSubtitles<S>(catalog: Promise<S[]>, signal: AbortSignal, onTimeout: () => void): Promise<{ items: S[]; error: string }> {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (result: { items: S[]; error: string }) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal.removeEventListener("abort", cancel);
      resolve(result);
    };
    const cancel = () => finish({ items: [], error: tNow("watch.episodeStartup.subtitleCanceled") });
    const timer = setTimeout(() => {
      onTimeout();
      finish({ items: [], error: tNow("watch.episodeStartup.subtitleTimeout") });
    }, 1200);
    if (signal.aborted) cancel();
    else signal.addEventListener("abort", cancel, { once: true });
    void catalog.then(
      (items) => finish({ items, error: "" }),
      (error: unknown) => finish({ items: [], error: error instanceof Error ? error.message : String(error) }),
    );
  });
}
