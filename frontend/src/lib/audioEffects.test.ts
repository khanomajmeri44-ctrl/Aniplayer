import { describe, expect, it } from "vitest";
import { AUDIO_PRESETS, DEFAULT_AUDIO_EFFECTS, EQ_BANDS, dbToLinear, isDefaultAudioEffects, normalizeAudioEffects } from "./audioEffects";

describe("EQ 参数计算", () => {
  it("10 段频点固定且有序", () => {
    expect([...EQ_BANDS]).toEqual([31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]);
    expect(AUDIO_PRESETS.every((preset) => preset.eq.length === EQ_BANDS.length)).toBe(true);
  });

  it("dB → 线性增益换算", () => {
    expect(dbToLinear(0)).toBeCloseTo(1);
    expect(dbToLinear(6)).toBeCloseTo(1.9953, 3);
    expect(dbToLinear(-6)).toBeCloseTo(0.5012, 3);
    expect(dbToLinear(20)).toBeCloseTo(10, 3);
  });

  it("默认/判定/夹取", () => {
    expect(DEFAULT_AUDIO_EFFECTS.eq).toHaveLength(10);
    expect(isDefaultAudioEffects({ gain: 1, eq: Array(10).fill(0) })).toBe(true);
    expect(isDefaultAudioEffects({ gain: 1.4, eq: Array(10).fill(0) })).toBe(false);
    expect(isDefaultAudioEffects({ gain: 1, eq: [0.1, ...Array(9).fill(0)] })).toBe(false);
    const clamped = normalizeAudioEffects({ gain: 99, eq: [999, -999, "x", ...Array(7).fill(0)] });
    expect(clamped.gain).toBe(2);
    expect(clamped.eq[0]).toBe(12);
    expect(clamped.eq[1]).toBe(-12);
    expect(clamped.eq[2]).toBe(0);
    expect(normalizeAudioEffects(null)).toEqual({ gain: 1, eq: Array(10).fill(0) });
  });

  it("预设: 原声全零, 人声抬中频, 低音抬低频, 夜间压两端", () => {
    const byId = Object.fromEntries(AUDIO_PRESETS.map((preset) => [preset.id, preset.eq])) as Record<string, number[]>;
    expect(byId.original.every((value) => value === 0)).toBe(true);
    expect(byId.vocal[4]).toBeGreaterThan(0);
    expect(byId.bass[0]).toBeGreaterThan(byId.bass[5]);
    expect(byId.night[0]).toBeLessThan(0);
    expect(byId.night[9]).toBeLessThan(0);
  });
});
