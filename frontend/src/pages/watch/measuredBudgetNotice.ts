import type { FragmentTransfer } from "../../lib/mediaTransfer";

export type MeasuredBudgetNoticeKind = "hd-shortfall-selected" | "hd-shortfall-presented" | "minimum-unsustainable";

type Input = { source: string; rate: number; now: number; ahead: number;
  budgetKbps: number | null; sample: FragmentTransfer | null;
  selectedHeight?: number | null; presentedHeight?: number | null };

/** Presentation evidence only. Callers supply validated completed payloads;
 * this owner never chooses a mode, estimates bandwidth or starts requests.
 * Low-def admission is a notification state, so it must survive an empty HD
 * reserve and refresh whenever presentation height changes. */
export class MeasuredBudgetNotice {
  private identity: string | null = null;
  private pressureActive = false;
  private lowNotice: MeasuredBudgetNoticeKind | null = null;
  private dismissed = false;
  private proofs = new Map<string, number>();
  private lastNow: number;
  private kind: MeasuredBudgetNoticeKind | null = null;
  private readonly hasHd: boolean;

  constructor(private readonly minimumKbps: number, private epoch: number,
    private readonly hdFloorKbps = minimumKbps) {
    this.lastNow = epoch;
    this.hasHd = hdFloorKbps > minimumKbps;
  }

  get currentKind(): MeasuredBudgetNoticeKind | null { return this.kind; }

  get active(): boolean { return (this.lowNotice !== null || this.pressureActive) && !this.dismissed; }

  reset(at: number): void {
    if (Number.isFinite(at)) this.epoch = Math.max(this.epoch, at);
    this.lastNow = this.epoch;
    this.identity = null; this.pressureActive = false; this.lowNotice = null;
    this.dismissed = false; this.proofs.clear(); this.kind = null;
  }

  dismiss(): void { if (this.active) this.dismissed = true; }

  private lowKind(selectedHeight?: number | null, presentedHeight?: number | null): MeasuredBudgetNoticeKind | null {
    if (!this.hasHd) return null;
    const presentedLow = typeof presentedHeight === "number" && Number.isFinite(presentedHeight)
      && presentedHeight > 0 && presentedHeight < 720;
    const selectedLow = typeof selectedHeight === "number" && Number.isFinite(selectedHeight)
      && selectedHeight > 0 && selectedHeight < 720;
    if (presentedLow) return "hd-shortfall-presented";
    if (selectedLow) return "hd-shortfall-selected";
    return null;
  }

  private publish(low: MeasuredBudgetNoticeKind | null): boolean {
    // Only recovering from a low-def presentation (or a real sustainable
    // budget) starts a new dismissal episode; a passive buffer refill does not.
    if (low === null && this.lowNotice !== null) this.dismissed = false;
    this.lowNotice = low;
    this.kind = this.pressureActive ? "minimum-unsustainable" : low;
    return this.active;
  }

  observe({ source, rate, now, ahead, budgetKbps, sample, selectedHeight, presentedHeight }: Input): boolean {
    if (!source || ![rate, now, ahead, this.minimumKbps].every(Number.isFinite)
      || rate <= 0 || ahead < 0 || this.minimumKbps <= 0 || now < this.lastNow || now < this.epoch) {
      this.reset(this.lastNow); return false;
    }
    const identity = `${source}\0${rate}`;
    if (this.identity !== null && this.identity !== identity) this.reset(now);
    this.identity = identity; this.lastNow = now;
    for (const [id, at] of this.proofs) if (now - at > 10000) this.proofs.delete(id);
    const fresh = sample && sample.source === source && sample.rate === rate && typeof sample.id === "string"
      && [sample.at, sample.bytes, sample.downloadSeconds, sample.mediaSeconds].every(Number.isFinite)
      && sample.at >= this.epoch && sample.at <= now && now - sample.at <= 1500
      && sample.bytes >= 32768 && sample.downloadSeconds > 0 && sample.mediaSeconds > 0
      && budgetKbps !== null && Number.isFinite(budgetKbps) && budgetKbps >= 0;
    const low = this.lowKind(selectedHeight, presentedHeight);
    const reserve = ahead / rate;
    if (reserve >= 4) {
      // An ample reserve clears pressure, never the low-def admission state.
      this.pressureActive = false; this.proofs.clear();
      if (fresh && budgetKbps >= this.hdFloorKbps) this.dismissed = false;
      return this.publish(low);
    }
    if (!fresh) {
      if (!this.pressureActive) this.publish(low);
      else if (low === null) this.publish(null);
      return this.active;
    }
    if (budgetKbps >= this.hdFloorKbps) {
      this.proofs.clear(); this.pressureActive = false;
      return this.publish(low);
    }
    if (budgetKbps >= this.minimumKbps) this.pressureActive = false;
    // A just-appended2s fragment includes audio/container padding. Allow half
    // a second so loaded/buffered callback order cannot hide severe pressure.
    if (reserve < 4) {
      if (!this.proofs.has(sample.id)) this.proofs.set(sample.id, sample.at);
      if (this.proofs.size > 128) this.proofs.delete(this.proofs.keys().next().value!);
      const times = [...this.proofs.values()];
      const sustained = times.length >= 2 && Math.max(...times) - Math.min(...times) >= 6000;
      const severe = reserve <= 2.5 && budgetKbps < this.minimumKbps
        && budgetKbps <= this.minimumKbps * 0.65 && sample.downloadSeconds >= 3
        && sample.downloadSeconds * rate >= sample.mediaSeconds * 2;
      if (budgetKbps < this.minimumKbps && (sustained || severe)) this.pressureActive = true;
    }
    return this.publish(low);
  }
}
