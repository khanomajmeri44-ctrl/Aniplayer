export type AbrStage = "startup" | "steady" | "recovering";

export type StartupPhaseObservation = {
  now: number;
  selectedId: string;
  targetId: string;
  nextKbps: number | null;
  budgetKbps: number | null;
  bufferedAheadMediaSeconds: number;
  playbackRate: number;
  stalls: number;
  sampleId: string | null;
  sampleFresh: boolean;
  lastSwitchAt: number;
};
export type StartupPhaseDecision = {
  stage: AbrStage; promote: boolean; proven: boolean; stableSince: number | null; provenBudgetKbps?: number;
};

/** Startup is a separate stage, not another priority in the prefetch enum.
 * Promotions move one frontier step and consume one unused completed sample.
 * Any degradation leaves startup for `recovering`; leaving recovering needs a
 * healthy wall-clock buffer rather than one fast sample. */
export class MeasuredStartupPhase {
  private stage: AbrStage = "startup";
  private stableSince: number | null = null;
  private readonly consumed = new Set<string>();
  private readonly proofs = new Map<string, { at: number; budget: number }>();

  constructor(private readonly startedAt: number) {}

  get currentStage(): AbrStage { return this.stage; }
  get consumedSamples(): number { return this.consumed.size; }

  resetStability(): void { this.stableSince = null; }

  /** A seek/rate/source reset invalidates every prior startup observation:
   * proof timestamps, consumed sample identities and the healthy timer. */
  resetEvidence(): void {
    this.stableSince = null;
    this.proofs.clear();
    this.consumed.clear();
  }

  degrade(): void {
    if (this.stage === "startup") this.stage = "recovering";
    this.stableSince = null;
    this.proofs.clear();
  }

  observe(input: StartupPhaseObservation): StartupPhaseDecision {
    const stage = (): AbrStage => this.stage;
    if (this.stage === "steady") return { stage: "steady", promote: false, proven: false, stableSince: null };
    if (!Number.isFinite(input.now) || input.now - this.startedAt >= 30_000) {
      this.stage = "steady"; this.stableSince = null;
      return { stage: "steady", promote: false, proven: false, stableSince: null };
    }
    const rate = Number.isFinite(input.playbackRate) && input.playbackRate > 0 ? input.playbackRate : 1;
    const wallAhead = input.bufferedAheadMediaSeconds / rate;
    if (input.stalls > 0
      || (input.selectedId !== input.targetId && input.nextKbps === null)) this.degrade();
    if (this.stage === "recovering") {
      if (input.selectedId === input.targetId && wallAhead >= 12) {
        this.stableSince ??= input.now;
        if (input.now - this.stableSince >= 4_000) {
          this.stage = "steady"; this.stableSince = null;
        }
      } else this.stableSince = null;
      return { stage: stage(), promote: false, proven: false, stableSince: this.stableSince };
    }
    if (input.selectedId === input.targetId && wallAhead >= 12) {
      this.stableSince ??= input.now;
      if (input.now - this.stableSince >= 4_000) {
        this.stage = "steady"; this.stableSince = null;
        return { stage: "steady", promote: false, proven: false, stableSince: null };
      }
    } else this.stableSince = null;

    for (const [id, proof] of this.proofs) if (input.now - proof.at > 10_000) this.proofs.delete(id);
    if (input.sampleFresh && input.sampleId !== null && !this.consumed.has(input.sampleId)
      && !this.proofs.has(input.sampleId) && input.budgetKbps !== null && Number.isFinite(input.budgetKbps)) {
      this.proofs.set(input.sampleId, { at: input.now, budget: input.budgetKbps });
      if (this.proofs.size > 2) this.proofs.delete(this.proofs.keys().next().value!);
    }
    const proven = this.proofs.size >= 2;
    const provenBudgetKbps = proven ? Math.min(...[...this.proofs.values()].map(proof => proof.budget)) : undefined;
    const canPromote = this.stage === "startup"
      && input.sampleFresh && input.sampleId !== null && !this.consumed.has(input.sampleId)
      && input.selectedId !== input.targetId
      && Number.isFinite(input.nextKbps) && Number.isFinite(input.budgetKbps)
      && (input.budgetKbps as number) >= (input.nextKbps as number)
      && wallAhead >= 8
      && input.now - input.lastSwitchAt >= 2_000
      && input.stalls === 0;
    if (!canPromote) return { stage: this.stage, promote: false, proven, stableSince: this.stableSince };

    this.consumed.add(input.sampleId as string);
    if (this.consumed.size > 128) this.consumed.delete(this.consumed.values().next().value!);
    this.stableSince = null;
    return { stage: this.stage, promote: true, proven, provenBudgetKbps, stableSince: null };
  }
}
