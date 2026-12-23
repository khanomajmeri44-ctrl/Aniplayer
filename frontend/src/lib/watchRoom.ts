import type { WatchRoomState } from "../types";
import { videoBufferedAhead } from "./prebufferGate";

/** Until a guest has a playing host, no canplay, recovery timer or late
 * promise can start its media. Existing playback has its own stall grace. */
export function guestPlaybackHeld(role: "host" | "guest" | null, state: WatchRoomState | null): boolean {
  return role === "guest" && (!state?.playing || state.buffering);
}

/** Room negotiation may beat metadata and the initial source attachment.
 * Keep the latest authority, but let the startup pipeline own the first source. */
export class GuestStartupGate {
  private ready = false;
  private pending: WatchRoomState | null = null;

  defer(state: WatchRoomState): boolean {
    if (this.ready) return false;
    this.pending = state;
    return true;
  }

  release(): WatchRoomState | null {
    this.ready = true;
    const pending = this.pending;
    this.pending = null;
    return pending;
  }

  discard(): void { this.pending = null; }
  reset(): void { this.ready = false; this.discard(); }
}

/** A seek can first arrive as a buffering/paused state. Remember that intent
 * until it is applied, rather than losing it to the next ordinary heartbeat. */
export class GuestSeekIntent {
  private previous: WatchRoomState | null = null;
  private revision = 0;
  private pending: number | null = null;

  observe(state: WatchRoomState, nowSeconds = Date.now() / 1_000): number | null {
    if (this.previous && Math.abs(expectedRoomPosition(state, nowSeconds)
      - expectedRoomPosition(this.previous, nowSeconds)) > 5) {
      this.pending = ++this.revision;
    }
    this.previous = state;
    return this.pending;
  }

  acknowledge(revision: number | null): void {
    if (revision === this.pending) this.pending = null;
  }

  reset(): void { this.previous = null; this.pending = null; this.revision++; }
}

/** A corrected source must actually play before an ordinary heartbeat can seek
 * it again. A cleared buffer timer alone does not prove playback has resumed. */
export class GuestCorrectionWindow {
  private pending: { state: WatchRoomState; at: number; time: number; frames: number } | null = null;

  begin(state: WatchRoomState, at: number, time: number, frames: number): void {
    this.pending = { state, at, time, frames };
  }

  defer(state: WatchRoomState, sample: {
    now: number; time: number; frames: number; paused: boolean; seeking: boolean; force: boolean;
  }): boolean {
    const pending = this.pending;
    if (!pending) return false;
    const jumped = Math.abs(expectedRoomPosition(state, sample.now / 1_000)
      - expectedRoomPosition(pending.state, sample.now / 1_000)) > 5;
    const advanced = !sample.paused && !sample.seeking
      && sample.time >= pending.time + 1 && sample.frames >= pending.frames + 12;
    if (sample.force || !state.playing || state.buffering || jumped || advanced || sample.now - pending.at >= 15_000) {
      this.reset();
      return false;
    }
    return true;
  }

  reset(): void { this.pending = null; }
}

/** Smoothly converge small guest drift without decoder seeks or audio pops. */
export function computeGuestPlaybackRate(hostRate: number, drift: number): number {
  const safeHostRate = Number.isFinite(hostRate) && hostRate > 0 ? hostRate : 1;
  if (!Number.isFinite(drift) || Math.abs(drift) < 0.12 || Math.abs(drift) > 5) return safeHostRate;
  const factor = Math.max(0.92, Math.min(1.1, 1 + drift * 0.05));
  return safeHostRate * factor;
}

/** Choose the buffer gate phase when resuming a paused guest:
 * a guest paused solely because the host paused or briefly buffered still has
 * healthy buffered media and must resume immediately instead of waiting on an
 * 8-second starvation recovery gate that manufactures drift and rebuild loops. */
export function guestResumePhase(input: {
  started: boolean; ahead: number; locallyStarved: boolean;
}): "first-play" | "resume" | "recover" {
  if (!input.started) return "first-play";
  if (input.locallyStarved || input.ahead < 1.5) return "recover";
  return "resume";
}

/** A host heartbeat must not pause a guest that is already playing. */
export function resumeGuestPlayback(video: { paused: boolean; seeking: boolean }, pendingGate: boolean, schedule: () => void, ready: () => void): void {
  if (pendingGate || video.seeking) return;
  if (video.paused) schedule();
  else ready();
}

export function expectedRoomPosition(state: WatchRoomState, nowSeconds = Date.now() / 1000): number {
  const position = !state.playing || state.buffering ? state.position
    : state.position + Math.max(0, nowSeconds - state.server_time) * state.playback_rate;
  return boundedPlaybackPosition(position, state.duration);
}

/** Use the current media's metadata, never the previous episode or EVENT edge.
 * A transcode start keeps one second of content instead of starting at EOF. */
export function boundedPlaybackPosition(position: number, duration: number, endReserve = 0): number {
  const value = Number.isFinite(position) ? Math.max(0, position) : 0;
  return Number.isFinite(duration) && duration > 0
    ? Math.min(value, Math.max(0, duration - endReserve)) : value;
}

export function needsRoomCorrection(
  localPosition: number,
  state: WatchRoomState,
  nowSeconds = Date.now() / 1000,
  threshold = 0.65,
): boolean {
  return Math.abs(expectedRoomPosition(state, nowSeconds) - localPosition) > threshold;
}

/** EVENT playlist duration and the last server heartbeat are moving lower
 * bounds, not the end of a transcode source. Ordinary catch-up must consume
 * that source's growing buffer instead of restarting at each new host time.
 * Positions and ranges here are all local to the current source. */
export function planGuestTranscodeCorrection(input: {
  current: number; target: number; buffered: ReadonlyArray<readonly [number, number]>;
  hostJump: boolean; force: boolean;
}): { kind: "rebuild" | "continue" } | { kind: "seek"; position: number } {
  const { current, target, buffered, hostJump, force } = input;
  if (target < 0) return { kind: "rebuild" };
  // Keep 3s of already downloaded media after a seek. Do not seek to the
  // playlist/encoded edge and immediately start another recovery gate.
  const reserve = 3;
  if (buffered.some(([start, end]) => target >= start && target + reserve <= end)) {
    return { kind: "seek", position: target };
  }
  if (hostJump || force || target < current) return { kind: "rebuild" };
  const range = buffered.find(([start, end]) => current >= start && current < end);
  const position = range ? Math.min(target, range[1] - reserve) : current;
  if (position > current + 1.5) return { kind: "seek", position };
  // Keep loading/playing; interruption and lease recovery remain owned by the
  // existing recovery controllers. A lack of new data is not a new host seek.
  return { kind: "continue" };
}

/** Do not replace a guest's still-buffering source on every ordinary heartbeat.
 * A real host jump/rejoin can supersede it; stalled gates get another chance
 * after the existing 15s wait budget instead of postponing correction forever. */
export function deferGuestCorrection(input: {
  state: WatchRoomState; previous: WatchRoomState | null;
  pendingGate: boolean; force: boolean; gateWaitMs: number; nowSeconds: number;
}): boolean {
  if (!input.pendingGate || input.force || !input.previous || input.gateWaitMs >= 15_000
    || !input.state.playing || input.state.buffering) return false;
  return Math.abs(expectedRoomPosition(input.state, input.nowSeconds)
    - expectedRoomPosition(input.previous, input.nowSeconds)) <= 5;
}

/** Let a healthy guest consume its own buffer through a short host stall. */
export class GuestHostBufferGrace {
  private started: number | null = null;

  hold(state: WatchRoomState, previous: WatchRoomState | null, sample: {
    now: number; paused: boolean; ahead: number; drift: number; force: boolean;
  }): boolean {
    if (!state.buffering) {
      this.reset();
      return false;
    }
    if (sample.force || sample.paused || sample.ahead < 2 || Math.abs(sample.drift) > 2.5) return false;
    if (this.started === null && previous?.playing && !previous.buffering) this.started = sample.now;
    return this.started !== null && sample.now - this.started < 1_200;
  }

  reset(): void { this.started = null; }
}

/** HLS owns its in-flight requests and recovery. This fallback is only for
 * a direct guest stream that has remained genuinely starved. */
export class GuestDirectStallRecovery {
  private timer: number | null = null;
  private recovered = false;

  schedule(video: HTMLVideoElement, current: () => boolean, recover: () => void): void {
    if (this.timer !== null || this.recovered) return;
    const url = video.getAttribute("src");
    this.timer = window.setTimeout(() => {
      this.timer = null;
      if (!current() || video.getAttribute("src") !== url || video.seeking
        || video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA || videoBufferedAhead(video) >= 1) return;
      this.recovered = true;
      recover();
    }, 6_000);
  }

  reset(): void {
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
    this.recovered = false;
  }
}
