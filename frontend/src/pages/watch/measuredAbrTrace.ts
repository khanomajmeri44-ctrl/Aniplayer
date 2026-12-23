import { ABR_TRACE_EVENT_LIMIT } from "./measuredAbrConfig";
import type { PrefetchMode } from "./measuredPrefetch";
import { DecisionTimeline, type AbrDecisionRecord, type AbrPresentationEvidence,
  type AbrRequestObservation, type AbrTargetObservation, type AbrTimelineSummary } from "./measuredDecisionReplay";

export type AbrPhaseTag = "startup" | "steady" | "recovering" | "weak";
export type AbrTick = {
  at: number; wallAt: number; attachmentId: number; epoch: number; recipeId: string;
  decisionId: number | null; decisionAgeMs: number | null;
  source: string; aheadMediaSeconds: number; aheadWallSeconds: number; rate: number;
  stalls: number; riskKbps: number | null; budgetKbps: number | null;
  selectedIndex: number; selectedId: string; targetIndex: number; targetId: string;
  targetHeight: number; targetKbps: number; kind: string;
  requestedLevel: number; appliedLevel: number; maxBufferLength: number | null;
  actualBufferSeconds: number; sourceHasPlayed: boolean; phaseTag: AbrPhaseTag;
  prefetchMode: PrefetchMode;
};
export type AbrTickInput = Omit<AbrTick, "decisionId" | "decisionAgeMs" | "attachmentId" | "epoch" | "recipeId">;
export type AbrTraceEvent =
  | { type: "attachment"; at: number; wallAt: number; attachmentId: number; epoch: number; recipeId: string }
  | { type: "tick"; tick: AbrTick }
  | { type: "request"; at: number; wallAt: number; attachmentId: number; epoch: number;
      decisionId: number | null; level: number; fragSn: number | null; partIndex: number | null;
      attempt: number; phase: "start" | "end" }
  | { type: "presented"; at: number; wallAt: number; attachmentId: number; epoch: number;
      decisionId: number | null; level: number; fragSn: number | null; decoderHeight: number;
      evidence: AbrPresentationEvidence; appliedLevel: number | null }
  | { type: "level"; at: number; level: number; decisionId: number | null }
  | { type: "lifecycle"; at: number; kind: string; decisionId: number | null }
  | { type: "end"; at: number; reason: string; terminal: "cancelled" | "not-observed"; decisionId: number | null };
export type MeasuredAbrSummary = AbrTimelineSummary & {
  attachmentId: number | null; epoch: number; recipeId: string;
  effectiveBufferSeconds: number | null; maxBufferLength: number | null;
  requestedLevel: number | null; appliedLevel: number | null; lastTick: AbrTick | null;
};
export type AbrAttachmentInput = { at: number; wallAt: number; attachmentId: number; epoch: number; recipeId: string };
export type AbrRequestInput = Omit<AbrRequestObservation, "at" | "wallAt"> & { at: number; wallAt: number };
export type AbrPresentationInput = {
  at: number; wallAt: number; level: number; decoderHeight: number;
  fragSn: number | null; evidence?: AbrPresentationEvidence; appliedLevel?: number | null;
};

function copyTick(tick: AbrTick | null): AbrTick | null { return tick === null ? null : { ...tick }; }

/** Bounded observation ring plus the pure decision timeline. It has no
 * selection, request, buffer or media side effects. */
export class MeasuredAbrTrace {
  private timeline = new DecisionTimeline();
  private events: AbrTraceEvent[] = [];
  private lastTick: AbrTick | null = null;
  private attachmentId: number | null = null;
  private epoch = 0;
  private recipeId = "";

  beginAttachment(input: AbrAttachmentInput): void {
    const previous = this.timeline.currentDecision;
    this.timeline.lifecycle("attachment");
    if (previous) this.push({ type: "lifecycle", at: input.at, kind: "attachment", decisionId: previous.decisionId });
    // Each attachment owns independent summary counters; the closed decision
    // above is already recorded in the bounded event log.
    this.timeline.reset();
    this.attachmentId = input.attachmentId;
    this.epoch = input.epoch;
    this.recipeId = input.recipeId;
    this.lastTick = null;
    this.push({ type: "attachment", at: input.at, wallAt: input.wallAt,
      attachmentId: input.attachmentId, epoch: input.epoch, recipeId: input.recipeId });
  }

  setRecipeId(recipeId: string): void {
    this.recipeId = recipeId;
    const last = this.events.at(-1);
    if (last?.type === "attachment" && last.attachmentId === this.attachmentId) last.recipeId = recipeId;
  }

  observeTick(input: AbrTickInput): AbrTick | null {
    if (this.attachmentId === null) return null;
    const target: AbrTargetObservation = {
      at: input.at, wallAt: input.wallAt, attachmentId: this.attachmentId, epoch: this.epoch,
      recipeId: this.recipeId, renditionId: input.selectedId, level: input.selectedIndex,
      height: input.targetHeight, kbps: input.targetKbps, kind: input.kind,
    };
    const decision = this.timeline.observeTarget(target);
    const tick: AbrTick = { ...input, attachmentId: this.attachmentId, epoch: this.epoch,
      recipeId: this.recipeId, decisionId: decision?.decisionId ?? null,
      decisionAgeMs: decision ? Math.max(0, input.at - decision.decisionAt) : null };
    this.lastTick = tick;
    this.push({ type: "tick", tick });
    return tick;
  }

  observeRequest(input: AbrRequestInput & { attachmentId: number; epoch: number }): AbrDecisionRecord | null {
    const decision = this.timeline.observeRequest(input);
    this.push({ type: "request", at: input.at, wallAt: input.wallAt,
      attachmentId: input.attachmentId, epoch: input.epoch, decisionId: decision?.decisionId ?? null,
      level: input.level, fragSn: input.fragSn, partIndex: input.partIndex,
      attempt: input.attempt, phase: input.start ? "start" : "end" });
    return decision;
  }

  observePresented(input: AbrPresentationInput & { attachmentId: number; epoch: number }): AbrDecisionRecord | null {
    const decision = this.timeline.observePresented({ ...input,
      evidence: input.evidence ?? "frag-changed" });
    this.push({ type: "presented", at: input.at, wallAt: input.wallAt,
      attachmentId: input.attachmentId, epoch: input.epoch, decisionId: decision?.decisionId ?? null,
      level: input.level, fragSn: input.fragSn, decoderHeight: input.decoderHeight,
      evidence: input.evidence ?? "frag-changed", appliedLevel: input.appliedLevel ?? null });
    return decision;
  }

  observeLevelSwitched(input: { at: number; level: number }): void {
    this.timeline.observeLevelSwitch(input.level);
    this.push({ type: "level", at: input.at, level: input.level,
      decisionId: this.timeline.currentDecision?.decisionId ?? null });
  }

  lifecycle(kind: string, at: number, epoch?: number): void {
    const decisionId = this.timeline.currentDecision?.decisionId ?? null;
    this.timeline.lifecycle(kind);
    if (epoch !== undefined && Number.isSafeInteger(epoch) && epoch > this.epoch) this.epoch = epoch;
    this.push({ type: "lifecycle", at, kind, decisionId });
  }

  endAttachment(reason: string, terminal: "cancelled" | "not-observed", at: number): void {
    const decisionId = this.timeline.currentDecision?.decisionId ?? null;
    this.timeline.endAttachment(reason, terminal);
    this.push({ type: "end", at, reason, terminal, decisionId });
  }

  summary(now = Number.NaN): MeasuredAbrSummary {
    const base = this.timeline.summary(now);
    return { ...base, attachmentId: this.attachmentId, epoch: this.epoch, recipeId: this.recipeId,
      effectiveBufferSeconds: this.lastTick?.actualBufferSeconds ?? null,
      maxBufferLength: this.lastTick?.maxBufferLength ?? null,
      requestedLevel: this.lastTick?.requestedLevel ?? null,
      appliedLevel: this.lastTick?.appliedLevel ?? null,
      lastTick: copyTick(this.lastTick) };
  }

  toJSONL(): string { return this.events.map(event => JSON.stringify(event)).join("\n"); }

  get lastTickSnapshot(): AbrTick | null { return copyTick(this.lastTick); }

  clear(): void {
    this.timeline.reset(); this.events = []; this.lastTick = null;
    this.attachmentId = null; this.epoch = 0; this.recipeId = "";
  }

  private push(event: AbrTraceEvent): void {
    this.events.push(event);
    if (this.events.length > ABR_TRACE_EVENT_LIMIT) {
      this.events.splice(0, this.events.length - ABR_TRACE_EVENT_LIMIT);
    }
  }
}
