import { AUTO_MAX_BUFFER_LENGTH, AUTO_MAX_MAX_BUFFER_LENGTH } from "../../lib/playbackHls";

export type PrefetchMode = "normal" | "protective";
export const PREFETCH_LIMITS = Object.freeze({
  startup: AUTO_MAX_BUFFER_LENGTH,
  steady: AUTO_MAX_MAX_BUFFER_LENGTH,
  protective: 60,
  lowDefWallSeconds: 18,
  floor: 12,
  extra: 6,
  healthMs: 60_000,
  healthyBufferSeconds: 20,
});

export type PrefetchObservation = {
  now: number;
  saveData: boolean;
  stallsIn30s: number;
  sampleFresh: boolean;
  inflightSlow: boolean;
  riskKbps: number | null;
  targetKbps: number | null;
  rate: number;
  actualBufferSeconds: number;
  paused: boolean;
  hidden: boolean;
  sourceHasPlayed: boolean;
  lowDefFallback?: boolean;
};
export type PrefetchDecision = {
  mode: PrefetchMode;
  cap: number;
  maxMaxBufferLength: number;
  healthySince: number | null;
  changed: boolean;
};

/** Stateful prefetch window. It never chooses a rendition or requests media.
 * Weak evidence enters protective mode immediately; leaving it requires
 * 60s of continuous fresh, unpaused, visible, healthy delivery. */
export class MeasuredPrefetchPolicy {
  private mode: PrefetchMode = "normal";
  private cap: number = PREFETCH_LIMITS.startup;
  private healthySince: number | null = null;
  private byteBasedHeadroom: number = PREFETCH_LIMITS.extra;

  get currentMode(): PrefetchMode { return this.mode; }
  get currentCap(): number { return this.cap; }
  get healthStartedAt(): number | null { return this.healthySince; }

  reset(): void {
    this.mode = "normal";
    this.cap = PREFETCH_LIMITS.startup;
    this.healthySince = null;
    this.byteBasedHeadroom = PREFETCH_LIMITS.extra;
  }

  /** Seek/rate/source changes invalidate continuous healthy delivery without
   * discarding an already accepted protective mode. */
  resetHealth(): void { this.healthySince = null; }

  observe(input: PrefetchObservation): PrefetchDecision {
    const previousMode = this.mode, previousCap = this.cap, previousHeadroom = this.byteBasedHeadroom;
    if (![input.now, input.stallsIn30s, input.rate, input.actualBufferSeconds].every(Number.isFinite)
      || input.rate <= 0 || input.actualBufferSeconds < 0) {
      return this.decision(false);
    }
    const validTarget = Number.isFinite(input.targetKbps) && (input.targetKbps ?? 0) > 0;
    const evidenceFresh = input.sampleFresh && Number.isFinite(input.riskKbps) && (input.riskKbps ?? 0) > 0;
    const weakEvidence = validTarget && evidenceFresh
      && (input.riskKbps as number) < (input.targetKbps as number) * input.rate;
    // An in-flight transfer already slower than the current target is earlier
    // evidence than its completion sample; protect the buffer immediately.
    const protect = input.saveData || input.stallsIn30s >= 1 || weakEvidence || input.inflightSlow === true;

    if (protect) {
      this.mode = "protective";
      this.healthySince = null;
      this.cap = PREFETCH_LIMITS.protective;
    } else if (this.mode === "protective") {
      if (input.paused || input.hidden || !evidenceFresh) {
        this.healthySince = null;
        this.cap = PREFETCH_LIMITS.protective;
      } else {
        this.healthySince ??= input.now;
        if (input.now - this.healthySince >= PREFETCH_LIMITS.healthMs
          && input.actualBufferSeconds >= PREFETCH_LIMITS.healthyBufferSeconds
          && input.stallsIn30s === 0) {
          this.mode = "normal";
          this.healthySince = null;
          this.cap = PREFETCH_LIMITS.steady;
        } else {
          this.cap = PREFETCH_LIMITS.protective;
        }
      }
    } else {
      this.cap = input.sourceHasPlayed ? PREFETCH_LIMITS.steady : PREFETCH_LIMITS.startup;
    }
    // Once a temporary low-def rung is sustainably delivered, avoid filling
    // a long runway with it. Let consumption make room for a later HD upgrade
    // without evicting any existing buffer. Weak or stale delivery retains its
    // normal protective policy.
    this.byteBasedHeadroom = PREFETCH_LIMITS.extra;
    if (input.lowDefFallback && input.sourceHasPlayed && !input.paused && !input.hidden && !protect
      && evidenceFresh && validTarget && (input.riskKbps as number) >= (input.targetKbps as number) * input.rate * 1.5) {
      this.cap = Math.min(this.cap, PREFETCH_LIMITS.lowDefWallSeconds * Math.max(1, input.rate));
      // hls.js can grow to maxMaxBufferLength based on bytes, especially on low rungs.
      this.byteBasedHeadroom = 0;
    }
    this.cap = Math.max(this.cap, PREFETCH_LIMITS.floor);
    return this.decision(this.mode !== previousMode || this.cap !== previousCap || this.byteBasedHeadroom !== previousHeadroom);
  }

  private decision(changed: boolean): PrefetchDecision {
    return { mode: this.mode, cap: this.cap,
      maxMaxBufferLength: this.cap + this.byteBasedHeadroom,
      healthySince: this.healthySince, changed };
  }
}
