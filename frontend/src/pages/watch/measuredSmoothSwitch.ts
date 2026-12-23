import type { HlsInstanceLike } from "../../lib/hlsAbr";

export type SmoothSwitchInput = {
  hls: HlsInstanceLike; time: number; rate: number; ahead: number;
  hasPlayed: boolean; paused: boolean; loading: boolean;
  targetKbps: number; budgetKbps: number | null;
};

/** Per-attachment owner. A proved requested upgrade can replace lower future
 * data even while an older higher-quality fragment is still playing. */
export class MeasuredSmoothSwitch {
  private target = -1;
  private pending = false;

  request(index: number, upgraded: boolean): void {
    if (this.target !== index) {
      this.target = index;
      this.pending = upgraded;
    } else if (upgraded) this.pending = true;
  }

  reset(): void { this.target = -1; this.pending = false; }

  apply(input: SmoothSwitchInput): boolean {
    const { hls, time, rate, ahead, budgetKbps, targetKbps } = input;
    if (!this.pending || !input.hasPlayed || input.paused || input.loading || !hls.autoLevelEnabled
      || !Number.isFinite(hls.nextLevel) || hls.nextAutoLevel !== this.target || !Number.isSafeInteger(this.target) || this.target < 0
      || ![time, rate, ahead, targetKbps].every(Number.isFinite) || time < 0 || rate <= 0 || targetKbps <= 0
      || budgetKbps === null || !Number.isFinite(budgetKbps) || budgetKbps < targetKbps * 2) return false;
    const reserve = 12 * Math.max(1, rate);
    if (ahead < reserve) return false;
    const details = hls.levels?.[this.target]?.details;
    // A growing target may lag the old variant. Keep the old buffer until a
    // complete target explicitly covers the replacement window without gaps.
    if (details?.live !== false) return false;
    let frontier = time;
    for (const fragment of details.fragments) {
      if (!fragment || !Number.isFinite(fragment.start) || !Number.isFinite(fragment.duration)
        || fragment.duration <= 0) return false;
      const end = fragment.start + fragment.duration;
      if (end <= frontier) continue;
      // EXT-X-GAP (or a fragment marked damaged by HLS) has a timeline
      // duration but no usable media. It cannot protect a buffer replacement.
      if (fragment.gap || fragment.start > frontier + 0.05) return false;
      frontier = end;
      if (frontier >= time + reserve) {
        // Unlike currentLevel, this public selector preserves the currently
        // playing fragment. -1 leaves manualLevel disabled and uses the
        // already-requested nextAutoLevel. hls.js owns abort/flush/refill.
        hls.nextLevel = -1;
        this.pending = false;
        return true;
      }
    }
    return false;
  }
}
