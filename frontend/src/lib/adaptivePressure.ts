type Evidence = { id: string; source: string; rate: number; at: number };
type Input = { source: string; rate: number; at: number; sample: Evidence | null; pressure: boolean; stalls: number };

/** Distinct recent transfers, not repeated polling of one fragment, prove pressure. */
export class AdaptivePressure {
  private source = "";
  private rate = 0;
  private since: number | null = null;
  private samples = new Map<string, number>();
  reset(): void { this.source = ""; this.rate = 0; this.since = null; this.samples.clear(); }
  allow(input: Input): boolean {
    if (input.source !== this.source || input.rate !== this.rate) {
      this.reset(); this.source = input.source; this.rate = input.rate;
    }
    if (!input.pressure) { this.since = null; this.samples.clear(); return false; }
    if (input.stalls >= 2) return true;
    const sample = input.sample;
    if (!sample || sample.source !== input.source || sample.rate !== input.rate
      || input.at < sample.at || input.at - sample.at > 10_000) {
      this.since = null; this.samples.clear(); return false;
    }
    this.since ??= input.at;
    this.samples.set(sample.id, sample.at);
    for (const [id, at] of this.samples) if (input.at - at > 10_000) this.samples.delete(id);
    return input.at - this.since >= 6000 && this.samples.size >= 2;
  }
}
