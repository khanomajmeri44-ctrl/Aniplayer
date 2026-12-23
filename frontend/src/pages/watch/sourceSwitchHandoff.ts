import { persistWatchKeepalive } from "../../lib/offlineProgress";
import { localWatchKey } from "../../lib/watchProgress";
/**
 * Same-episode multi-source handoff state.
 *
 * Switching between multiple source files of the same episode must:
 * 1. Keep the user's exact live playback position (never letting the target
 *    source's older server progress or cold-open `> 5s` threshold rewind it);
 * 2. Carry the outgoing server transcode lease key into `replace_keys` so the
 *    server atomically swaps transcode slots instead of letting two ffmpeg
 *    processes race on CPU/GPU or hit slot limits;
 * 3. Survive rapid A -> B -> C source switches while B is still loading;
 * 4. Prevent stale `preferencesRef.episode_sources` from bouncing the route
 *    back to the outgoing source.
 */

import type { VideoMeta } from "./videoTypes";
import { tNow } from "../../i18n";

export type SourceSwitchHandoff = {
  bangumiId: number;
  episode: number;
  episodeKind: "tv" | "sp";
  toFile: number;
  toSourceId: string;
  position: number;
  duration: number;
  autoplay: boolean;
  replaceLeaseKey: string | null;
  createdAt: number;
};

const HANDOFF_TTL_MS = 30_000;

/** Clamp a source-switch handoff position to the target file's duration without
 * applying the cold-open 5-second floor (switching at 00:03 stays at 00:03). */
export function boundedSourceSwitchStart(position: number, targetDuration: number): number {
  const safePos = Number.isFinite(position) ? Math.max(0, position) : 0;
  if (!Number.isFinite(targetDuration) || targetDuration <= 0) return safePos;
  if (targetDuration <= 1) return 0;
  return Math.min(safePos, Math.max(0, targetDuration - 1));
}

export class SourceSwitchHandoffStore {
  private pending: SourceSwitchHandoff | null = null;
  constructor(private readonly now: () => number = () => Date.now()) {}

  begin(input: Omit<SourceSwitchHandoff, "createdAt">): SourceSwitchHandoff {
    const prev = this.pending;
    const sameEpisode = prev !== null
      && prev.bangumiId === input.bangumiId
      && prev.episode === input.episode
      && prev.episodeKind === input.episodeKind
      && this.now() - prev.createdAt <= HANDOFF_TTL_MS;
    const position = input.position > 0
      ? input.position
      : (sameEpisode && prev ? prev.position : Math.max(0, input.position));
    const duration = input.duration > 0
      ? input.duration
      : (sameEpisode && prev ? prev.duration : Math.max(0, input.duration));
    const replaceLeaseKey = input.replaceLeaseKey ?? (sameEpisode && prev ? prev.replaceLeaseKey : null);
    const autoplay = input.autoplay || (sameEpisode && prev ? prev.autoplay : false);
    const next: SourceSwitchHandoff = {
      ...input,
      position: Number.isFinite(position) ? Math.max(0, position) : 0,
      duration: Number.isFinite(duration) ? Math.max(0, duration) : 0,
      autoplay,
      replaceLeaseKey,
      createdAt: this.now(),
    };
    this.pending = next;
    return next;
  }

  consume(
    bangumiId: number,
    episode: number,
    episodeKind: "tv" | "sp",
    file: number,
  ): SourceSwitchHandoff | null {
    const current = this.pending;
    if (!current) return null;
    if (this.now() - current.createdAt > HANDOFF_TTL_MS) {
      this.pending = null;
      return null;
    }
    if (
      current.bangumiId === bangumiId
      && current.episode === episode
      && current.episodeKind === episodeKind
      && current.toFile === file
    ) {
      this.pending = null;
      return current;
    }
    // Switching to a different episode clears any unrelated handoff.
    if (current.bangumiId !== bangumiId || current.episode !== episode || current.episodeKind !== episodeKind) {
      this.pending = null;
    }
    return null;
  }

  clear(): void {
    this.pending = null;
  }
}

export function buildSourceSwitchUrl(
  searchParams: URLSearchParams, targetFile: number, autoplay: boolean, roomId?: string,
): string {
  const next = new URLSearchParams(searchParams);
  next.set("file", String(targetFile));
  if (autoplay) next.set("autoplay", "1");
  else next.delete("autoplay");
  if (roomId !== undefined) {
    if (roomId) next.set("room", roomId);
    else next.delete("room");
  }
  return `/watch?${next.toString()}`;
}

export function selectedRouteVersion(state: unknown): string | undefined {
  if (typeof state !== "object" || state === null || !("sourceVersion" in state)) return undefined;
  return typeof state.sourceVersion === "string" && /^[0-9a-f]{64}$/.test(state.sourceVersion)
    ? state.sourceVersion : undefined;
}

export function sourceStartupRedirect(
  meta: VideoMeta, file: number, requestedVersion: string | undefined, rememberedSource: string | undefined,
) {
  if (requestedVersion && meta.file.source_version !== requestedVersion) {
    throw new Error(tNow("watch.sourceSwitch.sourceChanged"));
  }
  const target = requestedVersion ? meta.file : meta.files?.find(entry => entry.source_id === rememberedSource);
  return target && target.index !== file ? target : undefined;
}

export function resetDetachedVideoSource(video: HTMLVideoElement | null): void {
  if (!video) return;
  video.pause();
  if (video.hasAttribute("src") || video.currentSrc) {
    video.removeAttribute("src");
    video.load();
  }
}

/** Persist the switched-to file's starting progress to localStorage and server
 * (keepalive) so an immediate refresh after switching sources keeps the same spot. */
export function persistSwitchedSourceProgress(accountId: string, isGuest: boolean, handoff: SourceSwitchHandoff): void {
  const { bangumiId, episode, episodeKind, toFile, position, duration } = handoff;
  const safePos = Number.isFinite(position) ? Math.max(0, position) : 0;
  const safeDur = Number.isFinite(duration) ? Math.max(0, duration) : 0;
  try {
    localStorage.setItem(
      localWatchKey(accountId, bangumiId, episode, toFile, episodeKind),
      String(safePos),
    );
  } catch { /* storage unavailable */ }
  if (isGuest || safePos <= 0) return;
  persistWatchKeepalive(accountId, {
    bangumi_id: bangumiId, episode, file: toFile, episode_kind: episodeKind,
    position: safePos, duration: safeDur, revision: Date.now(),
  });
}
