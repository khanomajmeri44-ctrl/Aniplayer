// Cumulative counters survive trimming the diagnostic event ring.
import type { ApiRequestTiming } from "./apiTiming";
type RequestStage = "metadata" | "subtitles" | "progress" | "danmaku";
export type PlayerMetricEvent = { at: number; kind: string; elapsedMs?: number; value?: number; detail?: string };
export class PlayerMetrics {
  readonly events: PlayerMetricEvent[] = [];
  sessionStartedAt = Date.now();
  sessionGeneration = 0;
  private firstFrameAt: number | null = null;
  private firstFrameElapsed: number | null = null;
  private firstFramePosition: number | null = null;
  private readonly requestTimings: Array<ApiRequestTiming & { stage: RequestStage }> = [];
  private stalls = 0;
  private switches = 0;
  private waitingAt: number | null = null;
  private rebufferMs = 0;
  private monotonicStartedAt = performance.now();
  private sessionMedia: string | null = null;
  private abrObservation: unknown = null;
  private readonly listeners = new Set<() => void>();
  clockSource: "click" | "mount" = "mount";
  beginSession(target?: string): void {
    this.sessionGeneration++;
    const media = this.mediaIdentity(target);
    const navigation = [...this.events].reverse().find((event) => event.kind === "navigation_start"
      && media !== null && this.mediaIdentity(event.detail) === media && Date.now() - event.at < 60_000);
    const redirecting = media !== null && media === this.sessionMedia && this.firstFrameAt === null;
    if (navigation) {
      this.sessionStartedAt = navigation.at;
      this.monotonicStartedAt = navigation.value ?? performance.now();
      this.clockSource = "click";
    } else if (!redirecting) {
      this.sessionStartedAt = Date.now();
      this.monotonicStartedAt = performance.now();
      this.clockSource = "mount";
    }
    this.sessionMedia = media;
    this.events.length = 0;
    this.firstFrameAt = null; this.firstFrameElapsed = null; this.stalls = 0; this.switches = 0;
    this.firstFramePosition = null;
    this.requestTimings.length = 0;
    this.waitingAt = null; this.rebufferMs = 0;
    this.abrObservation = null;
    this.listeners.forEach((listener) => listener());
  }
  private mediaIdentity(target?: string): string | null {
    if (!target) return null;
    try {
      const url = new URL(target, "http://aniplayer.local");
      const kind = url.searchParams.get("kind") === "sp" ? "sp" : "tv";
      return url.pathname === "/watch" ? `${url.searchParams.get("bangumi_id")}:${url.searchParams.get("episode")}:${kind}` : null;
    } catch { return null; }
  }
  elapsedMs(): number { return Math.max(0, performance.now() - this.monotonicStartedAt); }
  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  }
  record(kind: string, value?: number, detail?: string, at = Date.now()): void {
    if (kind === "first_frame" && this.firstFrameAt === null) {
      this.firstFrameAt = at;
      this.firstFrameElapsed = this.elapsedMs();
      this.firstFramePosition = value !== undefined && Number.isFinite(value) ? value : null;
    }
    if (kind === "stall") this.stalls++;
    if (kind === "profile_switch") this.switches++;
    if (kind === "waiting" && this.firstFrameAt !== null && this.waitingAt === null) this.waitingAt = at;
    if ((kind === "playing" || kind === "user_pause" || kind === "ended" || kind === "seek") && this.waitingAt !== null) {
      this.rebufferMs += at - this.waitingAt; this.waitingAt = null;
    }
    this.events.push({ at, kind, elapsedMs: this.elapsedMs(), value, detail });
    if (this.events.length > 2000) this.events.splice(0, this.events.length - 2000);
    this.listeners.forEach((listener) => listener());
  }
  recordRequestTimings(stage: RequestStage, timings: readonly ApiRequestTiming[]): void {
    timings.forEach(timing => this.requestTimings.push({ ...timing, stage }));
    // Bounded retries and progress fallback usually use <= 6 records. Keep a
    // small ring even when a user repeatedly enables or refreshes danmaku.
    if (this.requestTimings.length > 24) this.requestTimings.splice(0, this.requestTimings.length - 24);
    this.listeners.forEach(listener => listener());
  }
  /** Observation only; no listener notification, so a 1.5s ABR tick cannot
   * re-render player chrome. */
  setAbrObservation(value: unknown): void { this.abrObservation = value; }
  private abrNumber(key: string): number | null {
    if (this.abrObservation === null || typeof this.abrObservation !== "object") return null;
    const value = (this.abrObservation as Record<string, unknown>)[key];
    return typeof value === "number" && Number.isFinite(value) ? value : null;
  }
  firstFrameMs(fromMs?: number): number | null {
    if (this.firstFrameAt === null) return null;
    return fromMs === undefined ? this.firstFrameElapsed : this.firstFrameAt - fromMs;
  }
  stallTotal(): number { return this.stalls; }
  profileSwitches(): PlayerMetricEvent[] { return this.events.filter((e) => e.kind === "profile_switch"); }
  summary(): Record<string, unknown> {
    const readyAt = (kind: string) => this.events.find(event => event.kind === kind)?.elapsedMs ?? null;
    return { sessionStartedAt: this.sessionStartedAt, clockSource: this.clockSource, events: this.events.length,
      firstFrameMs: this.firstFrameMs(), firstFramePosition: this.firstFramePosition,
      startupRequestTimings: this.requestTimings.map(timing => ({ ...timing })),
      seekEvents: this.events.filter(event => ["seek", "seek_frame_advanced", "seek_cancelled"].includes(event.kind)).slice(-12).map(event => ({ ...event })),
      seekStages: this.events.filter(event => ["seek_media_ready", "seek_play_requested", "seek_play_resolved", "seek_frame_observed"].includes(event.kind)).slice(-20).map(event => ({ ...event })),
      pageMeasurementScope: "four-details-regions-and-their-images-and-fonts",
      stalls: this.stalls, profileSwitches: this.switches,
      continuousPlaybackMs: readyAt("continuous_playback"), subtitleTrackLoadedMs: readyAt("subtitle_track_loaded"),
      danmakuEngineReadyMs: readyAt("danmaku_engine_ready"), pageCompleteMs: readyAt("page_complete"),
      metadataReadCompleteMs: readyAt("startup_metadata_complete"), subtitleCatalogCompleteMs: readyAt("startup_subtitles_complete"),
      progressReadSettledMs: readyAt("startup_progress_complete"), startupReadsReadyMs: readyAt("startup_reads_ready"),
      rebufferMs: this.rebufferMs + (this.waitingAt === null ? 0 : Date.now() - this.waitingAt),
      abr: this.abrObservation,
      abrDecisionToRequestMs: this.abrNumber("decisionToRequestMs"),
      abrRequestToPresentedMs: this.abrNumber("requestToPresentedMs"),
      abrTimeToTargetMs: this.abrNumber("decisionToPresentedMs"),
      abrSwitchCount: this.abrNumber("switchCount"),
      abrEffectiveBufferSeconds: this.abrNumber("effectiveBufferSeconds"),
      abrAuthorityMismatches: this.abrNumber("authorityMismatches"),
      lastEvent: this.events.at(-1) || null };
  }
}
declare global { interface Window { __aniplayerMetrics?: PlayerMetrics } }
export function playerMetrics(): PlayerMetrics {
  if (typeof window === "undefined") return new PlayerMetrics();
  return window.__aniplayerMetrics ??= new PlayerMetrics();
}
