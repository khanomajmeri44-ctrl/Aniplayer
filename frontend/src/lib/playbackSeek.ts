import { videoBufferedAhead } from "./prebufferGate";
import { seekAheadOfTranscodeFrontier } from "./playerRuntime";

export type PlaybackSeekPorts = {
  video(this: void): HTMLVideoElement | null;
  guest(this: void): boolean;
  intent(this: void): boolean;
  sourceStart(this: void): number;
  duration(this: void): number;
  sourcePreparing(this: void): boolean;
  frontier(this: void): number;
  transcoding(this: void): boolean;
  clientBuffer?(this: void): boolean;
  setIntent(this: void, value: boolean): void;
  restart(this: void, value: number): Promise<boolean | void>;
  catchingUp(this: void): void;
  clearLoading(this: void): void;
  autoplay(this: void): void;
  suspendAutoplay(this: void): void;
  playBuffered(this: void): Promise<void>;
  denied(this: void): void;
  selected?(this: void, target: number): void;
  record(this: void, kind: string, value?: number, detail?: string): void;
};
type PendingSeek = {
  target: number; started: number; mode: string;
  previous: { time: number; at: number } | null;
  mediaReady: boolean; frameObserved: boolean; playPending: boolean;
};

/** Owns user seeks through actual advancing frames, including source restart.
 * Preview completion and play()/canplay are not recovery measurements. */
export class PlaybackSeek {
  private pending: PendingSeek | null = null;
  private sequence = 0;
  private startingRestart = false;
  constructor(private readonly ports: PlaybackSeekPorts, private readonly now = () => performance.now()) {}

  async seek(target: number, resume = true): Promise<void> {
    const p = this.ports;
    if (p.guest()) { p.denied(); return; }
    const video = p.video();
    if (!video || !Number.isFinite(target)) return;
    this.cancel("superseded");
    p.selected?.(target);
    const sequence = this.sequence;
    const local = target - p.sourceStart();
    // A seek can arrive while a replacement source is still being prepared.
    // Local currentTime belongs to the outgoing media, so it cannot carry the
    // request; supersede the prepare and restart at the requested position.
    const preparing = p.sourcePreparing();
    let buffered = false, targetAhead = 0;
    for (let i = 0; i < video.buffered.length; i++) {
      if (local >= video.buffered.start(i) && local < video.buffered.end(i)) {
        buffered = true; targetAhead = video.buffered.end(i) - local;
      }
    }
    const frontier = p.transcoding() ? p.frontier() : 0;
    // EVENT/MSE may expose Infinity or a duration ahead of its published media.
    // Keep a near-frontier seek in place, but rebuild distant seeks at their target.
    const beyondFrontier = !buffered && Number.isFinite(frontier) && frontier > 0 && target > frontier + 2;
    const restart = preparing || local < 0 || beyondFrontier || (!buffered && p.clientBuffer?.())
      || (Number.isFinite(video.duration) && local > video.duration);
    const primeBuffered = resume && buffered && !restart && video.readyState >= 2
      && targetAhead >= this.requiredAhead(video, target);
    const pending: PendingSeek = { target, started: this.now(), mode: restart ? "source-restart" : buffered ? "buffered" : "unbuffered", previous: null,
      mediaReady: false, frameObserved: false, playPending: false };
    this.pending = resume ? pending : null;
    p.record("seek", target, `${pending.mode};resume=${resume}`);
    // Do not advance the source-attempt token here: a plain seek keeps the
    // same HLS/MSE attachment, and adaptive callbacks compare that token to
    // stay current. A real source change advances it in its own owner.
    p.setIntent(resume);
    video.pause();
    if (restart) {
      try { if (await this.restart(target) === false && sequence === this.sequence) this.cancel("restart-declined"); }
      catch (error) { if (sequence === this.sequence) this.cancel("failed"); throw error; }
      return;
    }
    try {
      video.currentTime = local;
      if (seekAheadOfTranscodeFrontier(target, frontier)) p.catchingUp();
      p.clearLoading();
      if (resume) {
        // Cached target data was checked before currentTime invalidates native
        // readyState. Start decoding during the seek instead of leaving it
        // paused until seeked. Actual recovery still requires advancing frames.
        if (primeBuffered) this.requestBuffered(pending, sequence);
        this.recheck();
      }
    } catch (error) {
      if (sequence !== this.sequence) return;
      try { if (await this.restart(target) === false && sequence === this.sequence) this.cancel("restart-declined"); }
      catch (restartError) {
        if (sequence === this.sequence) this.cancel("failed");
        throw restartError ?? error;
      }
    }
  }

  phase<T extends string>(fallback: T): T | "seek" {
    return this.pending && this.ports.intent() && !this.ports.guest() ? "seek" : fallback;
  }

  recheck(): boolean {
    if (!this.pending || !this.ports.intent() || this.ports.guest()) return false;
    if (this.ports.sourcePreparing()) return true;
    const video = this.ports.video();
    if (!video?.seeking) {
      const sequence = this.sequence;
      const pending = this.pending;
      const ahead = video ? videoBufferedAhead(video) : 0;
      if (video && video.readyState >= 2 && ahead > 0 && !pending.mediaReady
          && Math.abs(this.ports.sourceStart() + video.currentTime - pending.target) <= 0.25) {
        pending.mediaReady = true;
        this.stage("seek_media_ready", pending, `readyState=${video.readyState};ahead=${ahead.toFixed(3)}`);
      }
      if (pending.playPending) return true;
      // A completed local seek can decode its target frame while paused at
      // HAVE_CURRENT_DATA. Known continuous data ahead is sufficient to ask
      // play() now; advancing-frame acceptance still requires future data.
      if (video && this.pending.mode === "buffered" && video.readyState >= 2
          && ahead >= this.requiredAhead(video, this.ports.sourceStart() + video.currentTime)) {
        this.requestBuffered(pending, sequence);
      } else this.ports.autoplay();
    }
    return true;
  }

  frame(mediaTime: number, observation = "presented-frame"): void {
    const pending = this.pending, video = this.ports.video();
    if (!pending || !video) return;
    if (!this.ports.intent() || this.ports.guest()) { this.cancel("intent"); return; }
    const now = this.now(), absolute = this.ports.sourceStart() + mediaTime;
    if (this.ports.sourcePreparing() || video.paused || video.seeking || video.readyState < 3
        || Math.abs(mediaTime - video.currentTime) > 0.5
        || absolute < pending.target - 0.25
        || absolute > pending.target + 2 + (now - pending.started) / 1000 * (video.playbackRate || 1)) {
      pending.previous = null; return;
    }
    const previous = pending.previous;
    if (!pending.mediaReady) {
      pending.mediaReady = true;
      // A primed decoder need not re-enter the paused readiness callback.
      // This is an observed upper bound, not an invented seeked timestamp.
      this.stage("seek_media_ready", pending, `readyState=${video.readyState};observation=${observation};upper-bound=true`);
    }
    if (!pending.frameObserved) {
      pending.frameObserved = true;
      this.stage("seek_frame_observed", pending, `position=${absolute};observation=${observation}`);
    }
    pending.previous = { time: mediaTime, at: now };
    if (previous && mediaTime > previous.time + 0.001 && now - previous.at <= 1500) {
      this.pending = null;
      this.ports.record("seek_frame_advanced", Math.max(0, now - pending.started), `${pending.mode};target=${pending.target};position=${absolute};observation=${observation}`);
    }
  }

  cancel(reason = "preview"): void {
    this.sequence++;
    this.ports.suspendAutoplay();
    if (this.pending) this.ports.record("seek_cancelled", this.pending.target, reason);
    this.pending = null;
  }

  sourceChanging(): void {
    if (!this.startingRestart) this.cancel("source-change");
    else if (this.pending) {
      this.pending.mode = "source-restart"; this.pending.previous = null;
      this.pending.mediaReady = false; this.pending.frameObserved = false;
    }
  }

  private stage(kind: string, pending: PendingSeek, detail = ""): void {
    this.ports.record(kind, Math.max(0, this.now() - pending.started),
      `${pending.mode};target=${pending.target}${detail ? `;${detail}` : ""}`);
  }

  private requiredAhead(video: HTMLVideoElement, absolutePosition: number): number {
    const duration = this.ports.duration();
    const atRealTail = duration > 0 && (!this.ports.transcoding() || this.ports.frontier() >= duration - 0.5);
    const required = 0.25 * (video.playbackRate || 1);
    return atRealTail ? Math.min(required, Math.max(0.05, duration - absolutePosition)) : required;
  }

  private requestBuffered(pending: PendingSeek, sequence: number): void {
    if (pending.playPending) return;
    this.ports.suspendAutoplay();
    pending.playPending = true;
    this.stage("seek_play_requested", pending);
    void this.ports.playBuffered().then(() => {
      pending.playPending = false;
      if (sequence === this.sequence && this.pending === pending) this.stage("seek_play_resolved", pending);
    }, () => {
      pending.playPending = false;
      if (sequence === this.sequence && this.pending && this.ports.intent() && !this.ports.guest()) this.ports.autoplay();
    });
  }

  private restart(target: number): Promise<boolean | void> {
    // The supplied start port enters source assembly synchronously. Preserve
    // only this call, never other changes arriving while its request awaits.
    this.startingRestart = true;
    try { return this.ports.restart(target); }
    finally { this.startingRestart = false; }
  }
}
