import type { InflightMediaLoad } from "./measuredLoadGuard";

type Input = { load: InflightMediaLoad | null; source: string; rate: number; now: number; ahead: number };
type Observation = { token: object; source: string; rate: number; at: number; bytes: number };

/** Partial progress can only propose a temporary safety ceiling. It is never
 * completed throughput proof, a network hint, or permission to upgrade. */
export class MeasuredSupplyPressure {
  private previous: Observation | null = null;
  private riskAt: number | null = null;
  private lastAction = Number.NEGATIVE_INFINITY;

  reset(): void { this.previous = null; this.riskAt = null; }
  committed(now: number): void { this.reset(); this.lastAction = now; }

  observe({ load, source, rate, now, ahead }: Input): number | null {
    if (!load || !source || ![rate, now, ahead].every(Number.isFinite) || rate <= 0 || ahead < 0) {
      this.reset(); return null;
    }
    const current = { token: load.token, source, rate, at: now, bytes: load.loaded }, previous = this.previous;
    if (!previous || previous.token !== load.token || previous.source !== source || previous.rate !== rate
      || now < previous.at || now - previous.at > 4500 || load.loaded < previous.bytes) {
      this.previous = current; this.riskAt = null; return null;
    }
    if (now - previous.at < 1500) return null;
    this.previous = current;
    const payloadMs = now - load.firstAt, remaining = load.total - load.loaded;
    const recentKbps = (load.loaded - previous.bytes) * 8 / (now - previous.at);
    const deliveryKbps = Math.min(load.loaded * 8 / Math.max(payloadMs, 1), recentKbps);
    const remainingSeconds = deliveryKbps > 0 ? remaining * 8 / deliveryKbps / 1000 : Infinity;
    if (load.loaded < 32768 || remaining <= 32768 || payloadMs < 3000 || payloadMs * rate < load.mediaSeconds * 1250
      || remainingSeconds <= ahead / rate + 1 || now - this.lastAction < 15000) {
      this.riskAt = null; return null;
    }
    this.riskAt ??= now;
    return now - this.riskAt >= 1500 ? deliveryKbps * 0.75 / rate : null;
  }
}
