/** Experimental until a real EVENT/VOD A/B proves it improves QoE without
 * increasing oscillation. The mapping and tests remain available. */
export const BUFFER_BUDGET_ENABLED = false;

export type BufferBudgetInput = {
  aheadMediaSeconds: number;
  minKbps: number;
  maxKbps: number;
  constrained: boolean;
};
const RESERVOIR_SECONDS = 6;
const NORMAL_CUSHION_SECONDS = 18;
const CONSTRAINED_CUSHION_SECONDS = 12;

/** Media seconds, not wall-clock seconds: 2x playback consumes them twice as
 * fast. The throughput budget still uses wall-clock delivery. */
export function bufferBudgetKbps(input: BufferBudgetInput): number {
  const min = Number.isFinite(input.minKbps) && input.minKbps > 0 ? input.minKbps : 0;
  const max = Number.isFinite(input.maxKbps) && input.maxKbps > min ? input.maxKbps : min;
  const ahead = Number.isFinite(input.aheadMediaSeconds) ? Math.max(0, input.aheadMediaSeconds) : 0;
  const cushion = input.constrained ? CONSTRAINED_CUSHION_SECONDS : NORMAL_CUSHION_SECONDS;
  const fraction = Math.max(0, Math.min(1, (ahead - RESERVOIR_SECONDS) / cushion));
  return min + fraction * (max - min);
}
