import { bufferedAheadSeconds } from "./playbackPolicy";
import { PresentationWatchdog, presentationNudgeTarget, type PresentationAction } from "./presentationWatchdog";

export type DirectPresentationState = {
  /** Stable across native reload; null while a different source owns media. */
  source: string | null;
  time: number;
  frames: number | null;
  absolutePosition: number;
  buffered: TimeRanges;
  readyState: number;
  intent: boolean;
  terminal: boolean;
  paused: boolean;
  seeking: boolean;
  controlledSeeking: boolean;
  loading: boolean;
  online: boolean;
  ended: boolean;
  visible: boolean;
  guest: boolean;
  presented: boolean;
  bufferGate: boolean;
};
type DirectPresentationSignals = {
  nudge: (localPosition: number) => void;
  reload: (absolutePosition: number) => void;
  giveUp: () => void;
  record?: (action: Exclude<PresentationAction, "none">, absolutePosition: number) => void;
};
type DirectPresentationOptions = {
  stallMs?: number;
  stableMs?: number;
  intervalMs?: number;
  now?: () => number;
  schedule?: (callback: () => void, intervalMs: number) => () => void;
};

/** One source/fault owns one nudge and one reload. Reloading the media element
 * changes decoder state, not this controller or its recovery allowance. */
export class DirectPresentationRecovery {
  private watchdog: PresentationWatchdog;
  private source: string | null = null;
  private detached = false;
  private readonly cancelTimer: () => void;

  constructor(private readonly read: () => DirectPresentationState,
    private readonly signals: DirectPresentationSignals,
    private readonly options: DirectPresentationOptions = {}) {
    this.watchdog = this.newWatchdog();
    const schedule = options.schedule ?? ((callback, intervalMs) => {
      const timer = setInterval(callback, intervalMs);
      return () => clearInterval(timer);
    });
    this.cancelTimer = schedule(() => this.sample(), options.intervalMs ?? 500);
  }

  private newWatchdog(): PresentationWatchdog {
    return new PresentationWatchdog({ stallMs: this.options.stallMs ?? 2000, stableMs: this.options.stableMs ?? 30_000 });
  }
  get isGivenUp(): boolean { return this.watchdog.isGivenUp; }
  detach(): void {
    if (this.detached) return;
    this.detached = true;
    this.cancelTimer();
  }
  private sample(): void {
    if (this.detached) return;
    const state = this.read();
    if (state.source !== this.source) {
      this.source = state.source;
      this.watchdog = this.newWatchdog();
    }
    const eligible = state.source !== null && state.intent && !state.terminal && !state.paused
      && !state.seeking && !state.controlledSeeking && !state.loading && state.online && !state.ended
      && state.visible && !state.guest && state.presented && !state.bufferGate
      && state.readyState >= 3 && Number.isFinite(state.time) && Number.isFinite(state.absolutePosition)
      && bufferedAheadSeconds(state.buffered, state.time) >= 1;
    const action = this.watchdog.sample({ now: this.options.now?.() ?? Date.now(), eligible, time: state.time, frames: state.frames });
    if (action === "none") return;
    this.signals.record?.(action, state.absolutePosition);
    if (action === "nudge") {
      const target = presentationNudgeTarget(state.time, state.buffered);
      if (target !== null) this.signals.nudge(target);
    } else if (action === "reattach") this.signals.reload(state.absolutePosition);
    else this.signals.giveUp();
  }

  /** Only an explicit retry starts another allowance after bounded give-up. */
  userRetry(): boolean {
    if (this.detached || !this.watchdog.isGivenUp) return false;
    const state = this.read();
    if (!state.source || state.guest || !state.intent || !state.online || !Number.isFinite(state.absolutePosition)) return false;
    this.source = state.source;
    this.watchdog = this.newWatchdog();
    this.signals.reload(state.absolutePosition);
    return true;
  }
}
