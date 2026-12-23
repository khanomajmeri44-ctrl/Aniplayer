import type { fragmentTransfer } from "../../lib/mediaTransfer";

type Observation = Parameters<typeof fragmentTransfer>[0];
type Stats = NonNullable<Observation["stats"]> & { total?: number };
export type MediaLoadObservation = Observation & {
  stats?: Stats;
  frag?: NonNullable<Observation["frag"]> & { stats?: Stats };
  part?: (NonNullable<Observation["part"]> & { stats?: Stats }) | null;
};
export type LoadContext = { source: string; rate: number; now: number; timeOrigin: number };
export type InflightMediaLoad = {
  token: object; data: MediaLoadObservation; level: number;
  loaded: number; total: number; mediaSeconds: number; firstAt: number;
};

/** Request correlation only. An aborted load is never a bandwidth sample. */
export class MeasuredLoadGuard {
  private source: string | null = null;
  private proofRate: number | null = null;
  private request: MediaLoadObservation | null = null;
  private emergencyPending = false;
  private proofEpoch: number;
  constructor(private epoch: number) { this.proofEpoch = epoch; }

  /** Rate changes invalidate capacity proof without discarding native safety. */
  fenceProofs(now: number): void {
    if (Number.isFinite(now)) this.proofEpoch = Math.max(this.proofEpoch, now);
  }

  reset(now: number): void {
    this.request = null; this.source = null; this.proofRate = null; this.emergencyPending = false;
    if (Number.isFinite(now)) this.epoch = Math.max(this.epoch, now);
    this.fenceProofs(this.epoch);
  }

  private sync(context: LoadContext): boolean {
    if (!context.source || ![context.now, context.rate, context.timeOrigin].every(Number.isFinite)
      || context.now < this.epoch || context.rate <= 0 || context.timeOrigin < 0) return false;
    if (this.source !== null && this.source !== context.source) this.reset(context.now);
    this.source = context.source;
    // A response may beat the queued DOM ratechange event. Fence proof on the
    // first observed rate transition while keeping request/emergency ownership.
    if (this.proofRate !== null && this.proofRate !== context.rate) this.fenceProofs(context.now);
    this.proofRate = context.rate;
    return true;
  }

  private main(data: MediaLoadObservation): boolean {
    return data.frag?.type === "main" && typeof data.frag.sn === "number" && Number.isSafeInteger(data.frag.sn)
      && data.frag.sn >= 0 && Boolean(data.stats && data.stats.loading);
  }

  private started(data: MediaLoadObservation, context: LoadContext, epoch = this.epoch): boolean {
    const start = data.stats?.loading?.start;
    return typeof start === "number" && Number.isFinite(start) && start >= 0
      && context.timeOrigin + start + 5 >= epoch && context.timeOrigin + start <= context.now + 5;
  }

  private matches(data: MediaLoadObservation, context: LoadContext): boolean {
    return this.main(data) && this.started(data, context) && this.request !== null
      && this.request.frag === data.frag
      && (this.request.part?.stats ?? this.request.frag?.stats ?? this.request.stats) === data.stats
      && (this.request.part ?? null) === (data.part ?? null);
  }

  loading(data: MediaLoadObservation, context: LoadContext): void {
    if (!this.sync(context) || !this.main(data)) return;
    // A key promise can defer loader.load() past FRAG_LOADING. Read the current
    // public frag/part.stats in matches(), after HLS assigns loader.stats.
    if (data.stats?.loading?.start !== 0 && !this.started(data, context)) return;
    this.request = data;
  }

  emergency(data: MediaLoadObservation, context: LoadContext): boolean {
    if (!this.sync(context) || !this.matches(data, context)) return false;
    this.request = null; this.emergencyPending = true;
    return true;
  }

  complete(data: MediaLoadObservation, context: LoadContext): boolean {
    if (!this.sync(context) || !this.matches(data, context) || data.stats?.aborted) return false;
    const end = data.stats?.loading?.end, start = data.stats?.loading?.start;
    if (typeof end !== "number" || !Number.isFinite(end) || typeof start !== "number" || end <= start
      || typeof data.stats?.loaded !== "number" || !Number.isFinite(data.stats.loaded) || data.stats.loaded <= 0
      || context.timeOrigin + end > context.now + 5) return false;
    this.request = null; this.emergencyPending = false;
    return true;
  }

  /** Completion time alone cannot make a pre-seek transfer current evidence. */
  acceptsProofStart(data: MediaLoadObservation, context: LoadContext): boolean {
    return this.sync(context) && this.main(data) && this.started(data, context, this.proofEpoch);
  }

  inflight(context: LoadContext): InflightMediaLoad | null {
    if (!this.sync(context) || !this.request) return null;
    const data = { ...this.request, stats: this.request.part?.stats ?? this.request.frag?.stats ?? this.request.stats };
    if (!this.matches(data, context) || data.stats?.aborted || (data.stats?.retry ?? 0) > 0) return null;
    const { loaded, total, loading } = data.stats ?? {};
    const first = loading?.first, start = loading?.start, level = data.frag?.level;
    const duration = data.part?.duration ?? data.frag?.duration;
    if (loading?.end !== 0 || typeof first !== "number" || typeof start !== "number" || first < start || first <= 0
      || typeof level !== "number" || !Number.isSafeInteger(level) || level < 0
      || typeof duration !== "number" || duration <= 0 || typeof loaded !== "number" || loaded <= 0
      || typeof total !== "number" || total <= loaded
      || ![first, duration, loaded, total].every(Number.isFinite) || context.timeOrigin + first > context.now) return null;
    return { token: data.stats!, data, level, loaded, total, mediaSeconds: duration, firstAt: context.timeOrigin + first };
  }

  pending(context: LoadContext): boolean { return this.sync(context) && this.emergencyPending; }
}
