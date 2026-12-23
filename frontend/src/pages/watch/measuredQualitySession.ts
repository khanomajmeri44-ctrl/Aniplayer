import { bindMeasuredLevels, chooseMeasuredRendition, measuredFrontier, parseMeasuredRecipe,
  type MeasuredLevelLike, type MeasuredRecipe, type MeasuredRendition } from "../../lib/qualityEnvelope";
import { MeasuredStartupPhase, type AbrStage } from "./measuredPhase";
import { BUFFER_BUDGET_ENABLED, bufferBudgetKbps } from "./measuredBufferMap";

type PayloadProof = { at: number; bytes?: number; downloadSeconds?: number; mediaSeconds?: number };
type Proof = PayloadProof & { id: string; source: string; rate: number };
export type MeasuredQualityInput = {
  source: string; rate: number; now: number; throughputKbps: number | null;
  bufferedAhead: number; stalls: number; sample: Proof | null;
};
export type MeasuredQualityDecision = {
  kind: "hold" | "switch" | "insufficient"; index: number; point: MeasuredRendition;
  budgetKbps: number | null;
};
type Attachment = { recipe: unknown; levels: readonly (MeasuredLevelLike & { maxBitrate?: number; bitrate?: number })[];
  manifestUrl: string; origin: string; startedAt: number; sourceHeight?: number; initialBudgetKbps?: number };
type PressureWindow = { index: number; proofs: Map<string, { at: number; slow: boolean }> };
type UpgradeProof = { at: number; budget: number; bytes: number; playableWallSeconds: number };
const PROOF_WINDOW_MS = 10_000;
const SUSTAINED_DELIVERY_MS = 6000;

/** Pure session decisions. The caller alone owns HLS, media, leases and UI. */
export class MeasuredQualitySession {
  readonly initialLevel: number;
  private selected: number;
  private identity: string | null = null;
  private epoch: number;
  private lastNow: number;
  private lastSwitch = Number.NEGATIVE_INFINITY;
  private seen = new Set<string>();
  private pressure: PressureWindow | null = null;
  private upgrades = new Map<string, UpgradeProof>();
  private target: number | null = null;
  private readonly startup: MeasuredStartupPhase;
  private readonly hdPoints: readonly MeasuredRendition[];
  private readonly hdFloorKbps: number | null;

  private constructor(readonly recipe: MeasuredRecipe,
    private readonly levels: ReadonlyMap<number, MeasuredRendition>, private readonly peakKbps: ReadonlyMap<string, number>,
    startedAt: number, initialBudgetKbps?: number) {
    const frontier = measuredFrontier(recipe.renditions);
    this.hdPoints = frontier.filter(point => point.height >= 720);
    this.hdFloorKbps = this.hdPoints.length
      ? Math.min(...this.hdPoints.map(point => point.measured_kbps)) : null;
    const hint = initialBudgetKbps !== undefined && Number.isFinite(initialBudgetKbps) && initialBudgetKbps > 0
      ? initialBudgetKbps : undefined;
    const hdRecipe = { ...recipe, renditions: this.hdPoints };
    let initial: MeasuredRendition | null;
    if (this.hdFloorKbps !== null && (hint === undefined || hint >= this.hdFloorKbps)) {
      // A v2 ladder with emergency low-def points still cold-starts in HD;
      // only an explicit budget below the HD floor may request low-def first.
      initial = hint === undefined ? this.hdPoints[0] : chooseMeasuredRendition(hdRecipe, hint);
      initial ??= this.hdPoints[0];
    } else {
      initial = (hint === undefined ? null : chooseMeasuredRendition(recipe, hint)) ?? frontier[0];
    }
    this.initialLevel = this.indexFor(initial.id);
    this.selected = this.initialLevel;
    this.epoch = this.lastNow = startedAt;
    this.startup = new MeasuredStartupPhase(startedAt);
  }

  static attach(input: Attachment): MeasuredQualitySession | null {
    const recipe = parseMeasuredRecipe(input.recipe, input.sourceHeight);
    if (!recipe || !Number.isFinite(input.startedAt)) return null;
    const levels = bindMeasuredLevels(recipe, input.levels, input.manifestUrl, input.origin);
    if (!levels) return null;
    const peaks = new Map<string, number>();
    for (const [index, point] of levels) {
      const peak = input.levels[index].maxBitrate ?? input.levels[index].bitrate;
      if (typeof peak === "number" && Number.isFinite(peak) && peak > 0) peaks.set(point.id, peak / 1000);
    }
    return new MeasuredQualitySession(recipe, levels, peaks, input.startedAt, input.initialBudgetKbps);
  }

  private indexFor(id: string): number {
    return [...this.levels].find(([, point]) => point.id === id)![0];
  }

  resetEvidence(at = this.lastNow): void {
    this.seen.clear(); this.pressure = null; this.upgrades.clear(); this.identity = null;
    this.startup.resetEvidence();
    this.epoch = Number.isFinite(at) ? Math.max(at, this.epoch) : this.lastNow;
  }

  get stage(): AbrStage { return this.startup.currentStage; }

  get requestedLevel(): number { return this.selected; }
  get requestedRendition(): MeasuredRendition { return this.levels.get(this.selected)!; }
  /** Latest budget-supported target; differs from requestedLevel mid-ramp. */
  get targetLevel(): number | null { return this.target; }

  confirmedRendition(level: number, decoderHeight: number): MeasuredRendition | null {
    const point = this.levels.get(level);
    return point && point.height === decoderHeight ? point : null;
  }

  private observeContext({ source, rate, now }: Pick<MeasuredQualityInput, "source" | "rate" | "now">): boolean {
    if (!source || !Number.isFinite(rate) || rate <= 0 || !Number.isFinite(now) || now < this.lastNow) return false;
    const identity = `${source}\0${rate}`;
    if (this.identity !== identity) {
      if (this.identity !== null) this.resetEvidence(this.lastNow);
      this.identity = identity;
    }
    this.lastNow = now;
    return true;
  }

  /** Native ABR gives a temporary delivery-cost ceiling, never measured bandwidth. */
  emergencyCeiling(input: { source: string; rate: number; now: number; level: number }): MeasuredQualityDecision | null {
    const ceiling = this.levels.get(input.level);
    if (!ceiling || !this.observeContext(input)) return null;
    const current = this.requestedRendition;
    const limit = Math.min(ceiling.measured_kbps, current.measured_kbps);
    const pool = current.height >= 720 && this.hdFloorKbps !== null && limit >= this.hdFloorKbps
      ? { ...this.recipe, renditions: this.hdPoints } : this.recipe;
    const point = chooseMeasuredRendition(pool, limit) ?? measuredFrontier(pool.renditions)[0];
    if (!point || point.measured_kbps >= current.measured_kbps) return null;
    this.selected = this.indexFor(point.id);
    this.target = this.selected;
    this.resetEvidence(input.now);
    this.startup.degrade();
    this.lastSwitch = input.now;
    return { kind: "switch", index: this.selected, point, budgetKbps: null };
  }

  /** A provisional delivery ceiling may abandon an expensive unfinished load,
   * but only when a cheaper real encode is expected to save substantial bytes. */
  supplyCeiling(input: { source: string; rate: number; now: number; level: number;
    ceilingKbps: number; remainingBytes: number; mediaSeconds: number }): MeasuredQualityDecision | null {
    const loading = this.levels.get(input.level);
    if (!loading || ![input.ceilingKbps, input.remainingBytes, input.mediaSeconds].every(Number.isFinite)
      || input.ceilingKbps < 0 || input.remainingBytes <= 0 || input.mediaSeconds <= 0) return null;
    const current = this.requestedRendition;
    const keepHd = current.height >= 720 && this.hdFloorKbps !== null
      && input.ceilingKbps >= this.hdFloorKbps;
    const eligible = this.recipe.renditions.filter(point => {
      const peak = this.peakKbps.get(point.id);
      return (!keepHd || point.height >= 720) && peak !== undefined
        && point.measured_kbps <= current.measured_kbps
        && point.measured_kbps <= loading.measured_kbps * 0.8
        && Math.max(point.measured_kbps * 1.25, peak) * 125 * input.mediaSeconds <= input.remainingBytes * 0.8;
    });
    const point = chooseMeasuredRendition({ ...this.recipe, renditions: eligible }, input.ceilingKbps)
      ?? measuredFrontier(eligible)[0];
    if (!point || !this.observeContext(input)) return null;
    const index = this.indexFor(point.id), kind = index === this.selected ? "hold" : "switch";
    this.selected = index;
    this.target = index;
    this.resetEvidence(input.now);
    if (point.height < current.height) this.startup.degrade();
    this.lastSwitch = input.now;
    return { kind, index, point, budgetKbps: null };
  }

  private affordable(budget: number): MeasuredRendition | null {
    // A budget that can carry the cheapest HD encode keeps the HD preference.
    const pool = this.hdFloorKbps !== null && budget >= this.hdFloorKbps
      ? { ...this.recipe, renditions: this.hdPoints } : this.recipe;
    return chooseMeasuredRendition(pool, budget);
  }

  private provenUpgrade(now: number, wallAhead: number): MeasuredRendition | null {
    for (const [id, proof] of this.upgrades) if (now - proof.at > PROOF_WINDOW_MS) this.upgrades.delete(id);
    // Every completed payload in the shortest qualifying window must carry
    // the selected point. A higher momentary target does not erase proof for
    // a cheaper point, and two fast bursts around a slow one cannot prove HD.
    const proofs = [...this.upgrades.values()];
    const latest = proofs.at(-1);
    if (!latest) return null;
    let budget = latest.budget;
    for (let i = proofs.length - 2; i >= 0; i--) {
      budget = Math.min(budget, proofs[i].budget);
      if (latest.at - proofs[i].at >= SUSTAINED_DELIVERY_MS) return this.affordable(budget);
    }
    // A fast refill can download the rest of a VOD before six wall seconds
    // elapse. With a large reserve, let multiple substantial payloads prove
    // recovery sooner, but require additional headroom for that promotion.
    let burstStart = Math.max(0, proofs.length - 4);
    while (burstStart > 0 && latest.at - proofs[burstStart].at < 750) burstStart--;
    const burst = proofs.slice(burstStart);
    if (!Number.isFinite(wallAhead) || wallAhead < 16 || burst.length < 4
      || latest.at - burst[0].at < 750 || burst.some(proof => proof.playableWallSeconds <= 0)
      || burst.reduce((sum, proof) => sum + proof.bytes, 0) < 384 * 1024
      || burst.reduce((sum, proof) => sum + proof.playableWallSeconds, 0) < 6) return null;
    return this.affordable(Math.min(...burst.map(proof => proof.budget)) / 1.5);
  }

  evaluate(input: MeasuredQualityInput): MeasuredQualityDecision {
    const result = (kind: MeasuredQualityDecision["kind"], budgetKbps: number | null): MeasuredQualityDecision =>
      ({ kind, index: this.selected, point: this.levels.get(this.selected)!, budgetKbps });
    const { source, rate, now, sample } = input;
    if (!this.observeContext(input)) return result("hold", null);
    const current = this.levels.get(this.selected)!;
    const fresh = sample && sample.source === source && sample.rate === rate && typeof sample.id === "string"
      && Number.isFinite(sample.at) && sample.at >= this.epoch && sample.at <= now && now - sample.at <= 10_000;
    if (!fresh || input.throughputKbps === null || !Number.isFinite(input.throughputKbps) || input.throughputKbps <= 0) {
      this.startup.observe({ now, selectedId: current.id, targetId: current.id, nextKbps: null,
        budgetKbps: null, bufferedAheadMediaSeconds: input.bufferedAhead, playbackRate: rate,
        stalls: input.stalls, sampleId: null, sampleFresh: false, lastSwitchAt: this.lastSwitch });
      this.pressure = null; this.upgrades.clear();
      return result("hold", null);
    }
    const frontier = measuredFrontier(this.recipe.renditions);
    const wallAhead = input.bufferedAhead / rate;
    const throughputBudget = input.throughputKbps * 0.75 / rate;
    let budget = throughputBudget;
    if (BUFFER_BUDGET_ENABLED && this.startup.currentStage !== "startup") {
      budget = Math.min(throughputBudget, bufferBudgetKbps({ aheadMediaSeconds: input.bufferedAhead,
        minKbps: frontier[0].measured_kbps,
        maxKbps: Math.max(...frontier.map(point => point.measured_kbps)),
        constrained: input.stalls >= 2 || wallAhead <= 2 }));
    }
    const sustainable = this.affordable(budget);
    const target = sustainable ?? frontier[0];
    const targetIndex = this.indexFor(target.id);
    this.target = targetIndex;
    if (this.startup.currentStage === "startup") {
      const currentFrontier = frontier.findIndex(point => point.id === current.id);
      const targetFrontier = frontier.findIndex(point => point.id === target.id);
      const next = currentFrontier >= 0 && targetFrontier > currentFrontier
        ? frontier[currentFrontier + 1] : null;
      const ramp = this.startup.observe({ now, selectedId: current.id, targetId: target.id,
        nextKbps: next?.measured_kbps ?? null, budgetKbps: budget,
        bufferedAheadMediaSeconds: input.bufferedAhead, playbackRate: rate, stalls: input.stalls,
        sampleId: fresh ? sample.id : null, sampleFresh: Boolean(fresh), lastSwitchAt: this.lastSwitch });
      const jump = (ramp.provenBudgetKbps ?? 0) >= target.measured_kbps && wallAhead >= 8
        && targetFrontier > currentFrontier ? target : null;
      const promoted = jump ?? next;
      if (ramp.promote && promoted) {
        this.selected = this.indexFor(promoted.id);
        this.lastSwitch = now;
        this.pressure = null;
        return { kind: "switch", index: this.selected, point: promoted, budgetKbps: budget };
      }
      if (ramp.stage === "startup" && target.quality >= current.quality) {
        this.pressure = null;
        return result(sustainable ? "hold" : "insufficient", budget);
      }
    }
    const newProof = !this.seen.has(sample.id);
    if (newProof) {
      this.seen.add(sample.id);
      if (this.seen.size > 128) this.seen.delete(this.seen.values().next().value!);
    }
    if (target.quality > current.quality) {
      this.pressure = null;
      if (input.stalls > 0) {
        this.upgrades.clear();
        return result("hold", budget);
      }
      if (newProof) {
        const { bytes = 0, mediaSeconds = 0, downloadSeconds = 0 } = sample;
        const wallSeconds = mediaSeconds / rate;
        const substantial = Number.isFinite(bytes) && bytes >= 32 * 1024
          && Number.isFinite(wallSeconds) && wallSeconds > 0
          && Number.isFinite(downloadSeconds) && downloadSeconds > 0 && downloadSeconds * 2 <= wallSeconds;
        this.upgrades.set(sample.id, { at: sample.at, budget, bytes: substantial ? bytes : 0,
          playableWallSeconds: substantial ? wallSeconds : 0 });
        if (this.upgrades.size > 128) this.upgrades.delete(this.upgrades.keys().next().value!);
      }
      const proven = this.provenUpgrade(now, wallAhead);
      if (!proven || proven.quality <= current.quality) return result("hold", budget);
      const lowDefRecovery = current.height < 720 && proven.height >= 720;
      if (wallAhead < (lowDefRecovery ? 8 : 12)
        || !Number.isFinite(wallAhead)
        || now - this.lastSwitch < (lowDefRecovery ? 10_000 : 15_000)) return result("hold", budget);
      this.selected = this.indexFor(proven.id);
      this.lastSwitch = now;
      this.upgrades.clear();
      return result("switch", budget);
    }

    this.upgrades.clear();
    if (targetIndex === this.selected) {
      this.pressure = null;
      return result(sustainable ? "hold" : "insufficient", budget);
    }
    if (this.pressure?.index !== targetIndex) this.pressure = { index: targetIndex, proofs: new Map() };
    const proofs = this.pressure.proofs;
    for (const [id, proof] of proofs) if (now - proof.at > PROOF_WINDOW_MS) proofs.delete(id);
    const payloadSeconds = sample.downloadSeconds ?? 0;
    const slowPayload = typeof sample.bytes === "number" && Number.isFinite(sample.bytes) && sample.bytes >= 32 * 1024
      && Number.isFinite(payloadSeconds) && payloadSeconds >= 1
      && typeof sample.mediaSeconds === "number" && Number.isFinite(sample.mediaSeconds) && sample.mediaSeconds > 0
      && payloadSeconds * rate >= sample.mediaSeconds * 1.25;
    if (newProof) {
      proofs.set(sample.id, { at: sample.at, slow: slowPayload });
      if (proofs.size > 128) proofs.delete(proofs.keys().next().value!);
    }
    const recent = [...proofs.values()];
    const times = recent.map(proof => proof.at);
    const sustained = times.length >= 2 && Math.max(...times) - Math.min(...times) >= SUSTAINED_DELIVERY_MS;
    const samePressure = newProof && recent.length >= 2 && recent.at(-2)!.slow;
    const draining = samePressure && input.throughputKbps < current.measured_kbps * rate
      && wallAhead <= Math.min(8, payloadSeconds + 2);
    const urgent = slowPayload && now - sample.at <= 1500 && Number.isFinite(wallAhead)
      && wallAhead >= 0 && (wallAhead <= 2 || draining);
    if (!sustained && !urgent && input.stalls < 2) return result("hold", budget);
    this.startup.degrade();
    this.selected = targetIndex;
    this.lastSwitch = now;
    this.pressure = null;
    return result(sustainable ? "switch" : "insufficient", budget);
  }
}
