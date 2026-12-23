import { bufferGateAllows } from "./prebufferGate";
import { completedTranscodeEnd } from "./completedTranscode";

/** Both remux and bucketed transcode playlists expose a source-relative
 * timeline. Choose the needed segment before downloading media at zero. */
export function hlsStartupPosition(absolutePosition: number, sourceStart: number): number {
  return Number.isFinite(absolutePosition) && Number.isFinite(sourceStart)
    ? Math.max(0, absolutePosition - sourceStart) : 0;
}

/** A decoded poster frame and play() do not establish continuous playback. */
export class SourcePlaybackProgress {
  private previousTime: number | null = null;
  private previousFrameAt: number | null = null;
  private runStartedAt: number | null = null;
  continuousMs = 0;
  started = false;
  reset(): void { this.previousTime = null; this.previousFrameAt = null; this.runStartedAt = null; this.continuousMs = 0; this.started = false; }
  frame(time: number, paused: boolean, seeking: boolean, now = performance.now()): boolean {
    if (paused || seeking || !Number.isFinite(time)) {
      this.previousTime = null; this.previousFrameAt = null; this.runStartedAt = null; this.continuousMs = 0;
      return false;
    }
    const advanced = this.previousTime !== null && time > this.previousTime;
    // Require fresh frame observations throughout the run. A suspended tab or
    // unchanged decoded picture cannot establish thirty seconds of playback.
    if (!advanced || this.previousFrameAt === null || now - this.previousFrameAt > 1500) {
      this.runStartedAt = now;
      this.continuousMs = 0;
    } else this.continuousMs = Math.max(0, now - (this.runStartedAt ?? now));
    this.previousTime = time;
    this.previousFrameAt = now;
    if (!advanced || this.started) return false;
    this.started = true;
    return true;
  }
}

type TranscodePublication = {
  status?: string;
  ready: boolean;
  transcoded_until?: number;
  source?: { start_time?: number; duration?: number };
};

/** Leave up to one second of playable tail when saved progress is near or
 * beyond a validated final HLS end. Use the same target for buffering and seek. */
export function transcodeStartupPosition(status: TranscodePublication, requestedPosition: number): number {
  const start = Number(status.source?.start_time || 0);
  const end = completedTranscodeEnd(status);
  const latestPosition = end === undefined ? Infinity : end - 1;
  return Math.max(start, Math.min(requestedPosition, latestPosition));
}

/** Attach growing EVENT HLS only when its published media covers the existing
 * start gate. Attaching a one-segment manifest otherwise incurs a full playlist
 * reload interval before the second segment can even be requested. */
export function preparedStartupMedia(
  status: TranscodePublication, requestedPosition: number, weakNetwork: boolean, playbackRate = 1,
): boolean {
  if (!status.ready) return false;
  // Older compatible servers may not report the frontier. Their ready contract
  // still works; the real media gate remains authoritative after attachment.
  if (status.transcoded_until === undefined) return true;
  const start = Number(status.source?.start_time || 0);
  const duration = Number(status.source?.duration || 0);
  const boundedPosition = duration > 0 ? Math.min(requestedPosition, Math.max(0, duration - 1)) : requestedPosition;
  const position = transcodeStartupPosition(status, boundedPosition);
  const frontier = Number(status.transcoded_until);
  return bufferGateAllows({
    bufferedAheadSeconds: Math.max(0, frontier - position),
    playbackRate,
    contentDurationSeconds: completedTranscodeEnd(status) ?? duration,
    contentStartSeconds: start,
    localPlaybackSeconds: position - start,
    encodedFrontierSeconds: frontier - start,
    weakNetwork,
  }).allowed;
}
