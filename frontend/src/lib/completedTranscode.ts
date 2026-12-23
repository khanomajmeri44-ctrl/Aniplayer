// Allow at most one two-second segment of alignment between the container
// duration and the finalized HLS timeline.
const MAX_FINAL_TAIL_GAP_SECONDS = 2;
const MAX_MUX_PADDING_SECONDS = 0.05;

/** A growing EVENT frontier is not EOF. Only a successful final publication
 * can account for a short container/encoded-tail duration discrepancy. */
export function completedTranscodeEnd(status: {
  status?: string; ready: boolean; transcoded_until?: number;
  source?: { start_time?: number; duration?: number };
}): number | undefined {
  if (status.status !== "ready" || status.ready !== true) return undefined;
  const start = status.source?.start_time ?? 0;
  const duration = status.source?.duration;
  const end = status.transcoded_until;
  if (typeof duration !== "number" || typeof end !== "number"
    || !Number.isFinite(start) || !Number.isFinite(duration) || !Number.isFinite(end)
    || start < 0 || end <= start || duration <= start
    || end > duration + MAX_MUX_PADDING_SECONDS || end < duration - MAX_FINAL_TAIL_GAP_SECONDS) return undefined;
  return Math.min(end, duration);
}

/** Once EOF is independently proven, the decoder's duration may include the
 * final PTS alignment beyond the manifest's rounded segment sum. */
export function completedPlaybackEnd(sourceDuration: number, sourceStart: number,
  completedEnd: number | undefined, mediaDuration: number): number {
  if (completedEnd === undefined) return sourceDuration;
  const presentationEnd = sourceStart + mediaDuration;
  return Math.max(completedEnd, Number.isFinite(presentationEnd)
    ? Math.min(sourceDuration, presentationEnd) : completedEnd);
}
