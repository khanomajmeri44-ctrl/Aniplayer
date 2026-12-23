import { useCallback, useRef } from "react";
import { EpisodeStartupAttempt, startupResumePosition, type StartupStageObserver } from "../../lib/episodeStartup";
import { pendingMediaKey, pendingProgressFor } from "../../lib/offlineProgress";
import { playerMetrics } from "../../lib/playerMetrics";
import { watchMediaKey, type WatchProgress } from "../../lib/watchProgress";

type StartupIdentity = {
  identity: string;
  account: string;
  bangumiId: number;
  episode: number;
  file: number;
  /** SP 与正片共用集号: kind 决定服务端候选组与进度键后缀。 */
  kind?: "tv" | "sp";
  sourceVersion?: string;
  progressKey: string;
  /** Same-browser peers may report a further live position for this media. */
  peerPosition?: () => Promise<number | null>;
};

/** A live peer may be ahead of the last persisted server/local position. */
export function mergePeerResume(base: number, peer: number | null): number {
  return base > 0 && peer !== null && Number.isFinite(peer) ? Math.max(base, peer) : base;
}

/** Owns the attempt and resume authority shared by prewarm, startup and every
 * first-source retry. Page still owns media, prepare cancellation and leases. */
export function useWatchStartupReads<M, S>({ identity, account, bangumiId, episode, file, kind, progressKey,
  peerPosition, sourceVersion }: StartupIdentity) {
  const sharedRef = useRef<{ identity: string; attempt: EpisodeStartupAttempt<M, S> } | null>(null);
  const attempt = useCallback(() => {
    let shared = sharedRef.current;
    if (!shared || shared.identity !== identity || shared.attempt.aborted) {
      shared = { identity, attempt: new EpisodeStartupAttempt<M, S>({ bangumiId, episode, file, kind, sourceVersion },
        retry => playerMetrics().record("metadata_retry", retry)) };
      sharedRef.current = shared;
    }
    return shared.attempt;
  }, [identity, bangumiId, episode, file, kind, sourceVersion]);
  const consume = useCallback((signal: AbortSignal, onStage?: StartupStageObserver) => attempt().consume(signal, onStage), [attempt]);
  const readPosition = useCallback((progress: Record<string, WatchProgress>) => {
    const remote = progress[watchMediaKey(bangumiId, episode, file, kind)];
    const pending = pendingProgressFor(pendingMediaKey(account, bangumiId, episode, file, kind), account);
    let local = 0;
    try { local = Number(localStorage.getItem(progressKey) || 0); } catch { /* storage unavailable */ }
    return startupResumePosition(remote, pending, local);
  }, [account, bangumiId, episode, file, kind, progressKey]);
  const beforePrepare = useCallback(async (position: number, assignedSource: boolean, signal: AbortSignal) => {
    if (assignedSource) return position;
    const base = readPosition(await attempt().progressForPlayback(signal));
    if (base <= 0 || !peerPosition) return base;
    return mergePeerResume(base, await peerPosition());
  }, [attempt, peerPosition, readPosition]);
  return { consume, readPosition, beforePrepare };
}
