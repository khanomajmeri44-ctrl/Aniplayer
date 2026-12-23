export type PresentationSample = {
  now: number;
  eligible: boolean;
  time: number;
  frames: number | null;
};
export type PresentationAction = "none" | "nudge" | "reattach" | "give-up";

/** A buffered media element can stop presenting without emitting waiting/fatal.
 * Each fault permits one small buffered seek and one media reattach, then stops.
 * Only sustained time AND frame advancement restore that allowance. */
export class PresentationWatchdog {
  private previous: PresentationSample | null = null;
  private stalledSince: number | null = null;
  private stableSince: number | null = null;
  private attempts = 0;
  private givenUp = false;

  constructor(private readonly options: { stallMs?: number; stableMs?: number } = {}) {}
  get isGivenUp(): boolean { return this.givenUp; }

  sample(current: PresentationSample): PresentationAction {
    const previous = this.previous;
    this.previous = current;
    if (this.givenUp) return "none";
    if (!current.eligible || !previous?.eligible || current.now - previous.now > 3_000) {
      this.stalledSince = null;
      this.stableSince = null;
      return "none";
    }
    const progressed = current.time > previous.time + .01 && (current.frames === null || previous.frames === null || current.frames > previous.frames);
    if (progressed) {
      this.stalledSince = null;
      this.stableSince ??= previous.now;
      if (current.now - this.stableSince >= (this.options.stableMs ?? 30_000)) this.attempts = 0;
      return "none";
    }
    this.stableSince = null;
    this.stalledSince ??= previous.now;
    if (current.now - this.stalledSince < (this.options.stallMs ?? 6_000)) return "none";
    this.stalledSince = current.now;
    this.attempts++;
    if (this.attempts === 1) return "nudge";
    if (this.attempts === 2) return "reattach";
    this.givenUp = true;
    return "give-up";
  }
}

/** Never seek past a buffered boundary or skip a large part of the episode. */
export function presentationNudgeTarget(time: number, buffered: TimeRanges): number | null {
  for (let i = 0; i < buffered.length; i++) {
    if (time >= buffered.start(i) && time + .2 < buffered.end(i)) return time + .1;
  }
  return null;
}
