/** Experimental until a real EVENT/VOD A/B proves it does not delay the
 * minimum-budget notice. The estimator and tests remain available. */
export const RISK_ESTIMATOR_ENABLED = false;

export type RiskSample = { id: string; kbps: number };

/** Risk-aware throughput input. It never selects a rendition and never
 * replaces the existing EWMA sample for legacy decisions. */
export class MeasuredRiskEstimator {
  private samples: RiskSample[] = [];
  private readonly ids = new Set<string>();
  private latest: RiskSample | null = null;

  sample(id: string, kbps: number): void {
    if (!id || !Number.isFinite(kbps) || kbps <= 0 || this.ids.has(id)) return;
    const row = { id, kbps };
    this.ids.add(id);
    this.samples.push(row);
    this.latest = row;
    if (this.samples.length > 5) {
      const removed = this.samples.shift();
      if (removed) this.ids.delete(removed.id);
    }
  }

  current(ewmaKbps: number | null): number | null {
    if (!this.latest) return null;
    const sorted = this.samples.map(row => row.kbps).sort((left, right) => left - right);
    const p25 = sorted[Math.floor((sorted.length - 1) * 0.25)];
    const smoothed = Number.isFinite(ewmaKbps) && (ewmaKbps ?? 0) > 0 ? ewmaKbps as number : Number.POSITIVE_INFINITY;
    return Math.min(smoothed, p25, this.latest.kbps);
  }

  reset(): void {
    this.samples = [];
    this.ids.clear();
    this.latest = null;
  }

  get size(): number { return this.samples.length; }
}
