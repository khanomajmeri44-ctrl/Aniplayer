import { useCallback, useEffect, useRef } from "react";
import { completedTranscodeEnd } from "../../lib/completedTranscode";
import { transcodeLeaseAlive, type ActiveTranscode } from "../../lib/playerRuntime";
import { videoBufferedAhead } from "../../lib/prebufferGate";
import type { TranscodeStatus } from "./videoTypes";
import { tNow } from "../../i18n";

const PREMATURE_END_MARGIN_SECONDS = 5;
const EARLY_FINALIZED_MARGIN_SECONDS = 2;
const HEARTBEAT_PROACTIVE_WINDOW_SECONDS = 12;
const HEARTBEAT_LOW_BUFFER_SECONDS = 4;

/**
 * True when a transcode status indicates the server session died (stopped,
 * failed, or idle without ready) OR finalized with ENDLIST well before the
 * source's actual duration (e.g. SIGTERM flushed #EXT-X-ENDLIST mid-stream).
 */
export function transcodeStatusEndedEarly(
  status: TranscodeStatus,
  sourceDuration?: number,
): boolean {
  if (!transcodeLeaseAlive(status)) return true;
  if (status.status !== "ready" || status.ready !== true) return false;
  const rawDuration = status.source?.duration ?? sourceDuration;
  if (typeof rawDuration !== "number" || !Number.isFinite(rawDuration) || rawDuration <= EARLY_FINALIZED_MARGIN_SECONDS) {
    return false;
  }
  const normalized: TranscodeStatus = status.source?.duration !== undefined
    ? status
    : { ...status, source: { ...status.source, duration: rawDuration } };
  if (completedTranscodeEnd(normalized) !== undefined) return false;
  const frontier = Number(status.transcoded_until);
  return Number.isFinite(frontier) && frontier < rawDuration - EARLY_FINALIZED_MARGIN_SECONDS;
}

/**
 * True when <video> fired `ended` on an active server HLS transcode well before
 * the real episode duration without server-verified EOF proof.
 */
export function shouldRecoverEndedTranscode(input: {
  active: boolean;
  isHls: boolean;
  localCurrentTime: number;
  sourceStart: number;
  mediaDuration: number;
  frontier: number;
  duration: number;
  completedEnd?: number;
  terminal: boolean;
  guest: boolean;
}): boolean {
  if (!input.active || !input.isHls || input.terminal || input.guest) return false;
  if (input.completedEnd !== undefined) return false;
  if (!Number.isFinite(input.duration) || input.duration <= PREMATURE_END_MARGIN_SECONDS) return false;
  if (!Number.isFinite(input.localCurrentTime) || input.localCurrentTime <= 0) return false;
  const currentPosition = input.sourceStart + input.localCurrentTime;
  if (!Number.isFinite(currentPosition) || currentPosition >= input.duration - PREMATURE_END_MARGIN_SECONDS) return false;
  const truncatedMedia =
    Number.isFinite(input.mediaDuration)
    && input.mediaDuration > 0
    && input.sourceStart + input.mediaDuration < input.duration - PREMATURE_END_MARGIN_SECONDS;
  const truncatedFrontier =
    Number.isFinite(input.frontier)
    && input.frontier > 0
    && input.frontier < input.duration - PREMATURE_END_MARGIN_SECONDS
    && currentPosition >= input.frontier - 3;
  return truncatedMedia || truncatedFrontier;
}

/**
 * Decide whether a heartbeat snapshot showing a dead or early-finalized lease
 * should proactively rebuild playback before the player stalls at the dead edge.
 */
export function shouldHeartbeatRecoverLease(input: {
  status: TranscodeStatus;
  lease: ActiveTranscode;
  position: number;
  duration: number;
  bufferedAhead: number;
  playingIntent: boolean;
  loading: boolean;
  seeking: boolean;
  ended: boolean;
  terminal: boolean;
  hostPaused: boolean;
}): boolean {
  if (input.lease.completedEnd !== undefined) return false;
  if (!input.playingIntent || input.loading || input.seeking || input.ended || input.terminal || input.hostPaused) {
    return false;
  }
  if (!transcodeStatusEndedEarly(input.status, input.duration)) return false;
  const frontier = Number(input.status.transcoded_until || 0);
  if (!Number.isFinite(frontier) || frontier <= 0) return true;
  if (Number.isFinite(input.bufferedAhead) && input.bufferedAhead < HEARTBEAT_LOW_BUFFER_SECONDS) return true;
  return Number.isFinite(input.position) && input.position >= frontier - HEARTBEAT_PROACTIVE_WINDOW_SECONDS;
}

/**
 * Bounded per-position recovery budget so a genuinely broken/truncated source
 * cannot infinite-loop automatic rebuilds at the same timestamp.
 */
export class PrematureEndRecoveryBudget {
  private attempts = 0;
  private lastPosition = -Infinity;
  private readonly maxAttempts: number;
  private readonly windowSeconds: number;

  constructor(maxAttempts = 2, windowSeconds = 10) {
    this.maxAttempts = maxAttempts;
    this.windowSeconds = windowSeconds;
  }

  consume(position: number): boolean {
    const safePos = Number.isFinite(position) ? position : 0;
    if (Math.abs(safePos - this.lastPosition) > this.windowSeconds) {
      this.attempts = 0;
    }
    if (this.attempts >= this.maxAttempts) return false;
    this.attempts += 1;
    this.lastPosition = safePos;
    return true;
  }

  reset(): void {
    this.attempts = 0;
    this.lastPosition = -Infinity;
  }
}

export function handleWatchMediaEnded(
  localCurrentTime: number,
  mediaDuration: number,
  ports: {
    activeLease: ActiveTranscode | null;
    isHls: boolean;
    sourceStart: number;
    frontier: number;
    metaDuration: number;
    stateDuration: number;
    terminal: boolean;
    guest: boolean;
    budget: PrematureEndRecoveryBudget;
    record: (kind: string, value?: number, detail?: string) => void;
    updateIntent: (value: boolean) => void;
    setPlaying: (value: boolean) => void;
    setError: (reason: unknown) => void;
    setLoading: (value: boolean) => void;
    confirmPosition: (value: number) => void;
    persistProgress: (position: number, duration: number) => void;
    finishEpisode: (save: () => void) => void;
    recover: (position: number) => Promise<unknown>;
  },
): void {
  const actualPosition = ports.sourceStart + (Number.isFinite(localCurrentTime) ? localCurrentTime : 0);
  if (
    shouldRecoverEndedTranscode({
      active: Boolean(ports.activeLease),
      isHls: ports.isHls,
      localCurrentTime,
      sourceStart: ports.sourceStart,
      mediaDuration,
      frontier: ports.frontier,
      duration: ports.metaDuration,
      completedEnd: ports.activeLease?.completedEnd,
      terminal: ports.terminal,
      guest: ports.guest,
    })
  ) {
    if (ports.budget.consume(actualPosition)) {
      ports.record("premature_transcode_end_recover", actualPosition, ports.activeLease?.key.slice(0, 8));
      ports.updateIntent(true);
      void ports.recover(actualPosition).catch((reason) => {
        ports.setError(reason instanceof Error ? reason : String(reason));
        ports.setLoading(false);
      });
      return;
    }
    ports.record("premature_transcode_end_exhausted", actualPosition, ports.activeLease?.key.slice(0, 8));
    ports.updateIntent(false);
    ports.setPlaying(false);
    ports.setLoading(false);
    ports.setError(tNow("watch.leaseHealth.endedEarly"));
    return;
  }
  ports.finishEpisode(() => {
    ports.updateIntent(false);
    ports.setPlaying(false);
    const end = ports.metaDuration || actualPosition;
    ports.confirmPosition(end);
    ports.persistProgress(end, ports.metaDuration || ports.stateDuration);
  });
}

export type WatchLeaseHealthPorts = {
  video: () => HTMLVideoElement | null;
  lease: () => ActiveTranscode | null;
  attempt: () => number;
  isHls: () => boolean;
  sourceStart: () => number;
  frontier: () => number;
  metaDuration: () => number;
  stateDuration: () => number;
  intent: () => boolean;
  loading: () => boolean;
  seeking: () => boolean;
  terminal: () => boolean;
  guest: () => boolean;
  hostPaused: () => boolean;
  position: () => number;
  record: (kind: string, value?: number, detail?: string) => void;
  updateIntent: (value: boolean) => void;
  setPlaying: (value: boolean) => void;
  setError: (reason: unknown) => void;
  setLoading: (value: boolean) => void;
  confirmPosition: (value: number) => void;
  persistProgress: (position: number, duration: number) => void;
  finishEpisode: (save: () => void) => void;
  recover: (position: number) => Promise<unknown>;
};

/**
 * Owns premature-EOF and heartbeat dead-lease recovery for a single WatchPage
 * media identity so truncated HLS sessions rebuild instead of stalling or
 * falsely ending the episode.
 */
export function useWatchTranscodeLeaseHealth(identity: string, ports: WatchLeaseHealthPorts) {
  const live = useRef(ports);
  useEffect(() => { live.current = ports; });
  const budgetRef = useRef(new PrematureEndRecoveryBudget());
  useEffect(() => { budgetRef.current.reset(); }, [identity]);

  const onLeaseLost = useCallback((status: TranscodeStatus, lease: ActiveTranscode, attempt: number) => {
    const p = live.current;
    const video = p.video();
    if (!video || p.lease() !== lease || p.attempt() !== attempt || p.guest()) return;
    const pos = p.position();
    if (
      !shouldHeartbeatRecoverLease({
        status,
        lease,
        position: pos,
        duration: p.metaDuration(),
        bufferedAhead: videoBufferedAhead(video),
        playingIntent: p.intent(),
        loading: p.loading(),
        seeking: p.seeking() || video.seeking,
        ended: video.ended,
        terminal: p.terminal(),
        hostPaused: p.hostPaused(),
      })
    ) {
      return;
    }
    if (!budgetRef.current.consume(pos)) return;
    p.record("heartbeat_lease_lost_recover", pos, `${lease.key.slice(0, 8)}:${status.status || "dead"}`);
    void p.recover(pos).catch((reason) => {
      p.setError(reason instanceof Error ? reason : String(reason));
      p.setLoading(false);
    });
  }, []);

  const onMediaEnded = useCallback((localCurrentTime: number, mediaDuration: number) => {
    const p = live.current;
    handleWatchMediaEnded(localCurrentTime, mediaDuration, {
      activeLease: p.lease(),
      isHls: p.isHls(),
      sourceStart: p.sourceStart(),
      frontier: p.frontier(),
      metaDuration: p.metaDuration(),
      stateDuration: p.stateDuration(),
      terminal: p.terminal(),
      guest: p.guest(),
      budget: budgetRef.current,
      record: p.record,
      updateIntent: p.updateIntent,
      setPlaying: p.setPlaying,
      setError: p.setError,
      setLoading: p.setLoading,
      confirmPosition: p.confirmPosition,
      persistProgress: p.persistProgress,
      finishEpisode: p.finishEpisode,
      recover: p.recover,
    });
  }, []);

  return { onLeaseLost, onMediaEnded };
}
