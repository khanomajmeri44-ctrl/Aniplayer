import { abortableDelay } from "../../lib/abortable";
import { bufferGateAllows, bufferGateCanRequestPlay, videoBufferedAhead } from "../../lib/prebufferGate";
import { bufferedAheadSeconds } from "../../lib/playbackPolicy";
import { boundedPlaybackPosition } from "../../lib/watchRoom";
import type { RoomSyncCommand } from "../../lib/watchRoomSync";

type MediaState = {
  video: HTMLVideoElement | null; sourceStart: number; duration: number; hls: boolean;
  preparing: boolean; weak: boolean; transcodedUntil: number;
};
type Ports = {
  read(): MediaState;
  rebuild(position: number, signal: AbortSignal): Promise<boolean>;
  positioned(position: number): void;
};

const roomThresholds = { normalStart: 2.5, weakStart: 4.5, recover: 8 };
const COORDINATED_POSITION_TOLERANCE = 0.75;
const COORDINATED_RESEEK_THRESHOLD = 1.2;
const MAX_COORDINATED_RESEEKS = 2;

export function canAlignRoomBuffer(video: HTMLVideoElement, localTarget: number, playbackRate: number): boolean {
  return !video.seeking && localTarget - video.currentTime > 2.5
    && bufferedAheadSeconds(video.buffered, localTarget) >= roomThresholds.normalStart * Math.max(1, playbackRate);
}

/** When a late client finishes preparing after the barrier's start_at has
 * already passed, advance directly to the live buffered position before play()
 * so it lands in sync with the host without an immediate post-start seek. */
export function alignLateRoomStart(
  video: HTMLVideoElement, localTarget: number, playbackRate: number,
): boolean {
  if (video.seeking || !Number.isFinite(localTarget) || localTarget < 0) return false;
  if (localTarget - video.currentTime <= 0.5) return false;
  const requiredAhead = 2 * Math.max(1, Number.isFinite(playbackRate) && playbackRate > 0 ? playbackRate : 1);
  if (bufferedAheadSeconds(video.buffered, localTarget) < requiredAhead) return false;
  video.currentTime = localTarget;
  return true;
}

function localTarget(command: RoomSyncCommand, state: MediaState): number {
  return boundedPlaybackPosition(command.position, state.duration, 0.1) - state.sourceStart;
}

export function coordinatedRoomReady(command: RoomSyncCommand, state: MediaState): boolean {
  const video = state.video;
  if (!video || state.preparing || Math.abs(video.currentTime - Math.max(0, localTarget(command, state))) > COORDINATED_POSITION_TOLERANCE) return false;
  const target = localTarget(command, state);
  if (target < -0.05 || (state.hls && Number.isFinite(video.duration) && target > video.duration - 0.05)) return false;
  const gate = bufferGateAllows({
    bufferedAheadSeconds: videoBufferedAhead(video), playbackRate: command.playback_rate, weakNetwork: state.weak,
    contentDurationSeconds: state.duration, contentStartSeconds: state.sourceStart,
    localPlaybackSeconds: video.currentTime,
  }, roomThresholds);
  return bufferGateCanRequestPlay(gate, video);
}

type AssignedRoomSource = { video: HTMLVideoElement; start: number; src: string; reseeks: number };

/** Keep the media paused and only acknowledge after the target is seeked and
 * decodable with contiguous forward media. A rebuilt HLS source uses the
 * room's common source position, not the local client's drifting clock. */
export async function prepareCoordinatedRoomMedia(command: RoomSyncCommand, signal: AbortSignal, ports: Ports): Promise<boolean> {
  let rebuilt = false;
  let assigned: AssignedRoomSource | null = null;
  for (;;) {
    signal.throwIfAborted();
    const state = ports.read();
    const video = state.video;
    if (video && !state.preparing && video.readyState >= 1) {
      const target = boundedPlaybackPosition(command.position, state.duration, 0.1);
      const local = target - state.sourceStart;
      // EVENT manifests may advertise the full episode before the encoder
      // reaches this position. An unencoded seek would keep the barrier held.
      const beyondEncoder = state.hls && state.transcodedUntil > 0 && target > state.transcodedUntil + 2
        && bufferedAheadSeconds(video.buffered, local) <= 0;
      if (local < -0.05 || beyondEncoder || (state.hls && Number.isFinite(video.duration) && local > video.duration - 0.05)) {
        if (rebuilt || !await ports.rebuild(command.position, signal)) return false;
        rebuilt = true;
      } else {
        const position = Math.max(0, local);
        const src = video.getAttribute("src") ?? "";
        if (!assigned || assigned.video !== video || assigned.start !== state.sourceStart || assigned.src !== src) {
          assigned = { video, start: state.sourceStart, src, reseeks: 0 };
          if (Math.abs(video.currentTime - position) > 0.15) video.currentTime = position;
          ports.positioned(target);
        } else if (!video.seeking && assigned.reseeks < MAX_COORDINATED_RESEEKS
          && Math.abs(video.currentTime - position) > COORDINATED_RESEEK_THRESHOLD) {
          assigned.reseeks += 1;
          video.currentTime = position;
          ports.positioned(target);
        }
        if (coordinatedRoomReady(command, state)) return true;
      }
    }
    await abortableDelay(100, signal);
  }
}
