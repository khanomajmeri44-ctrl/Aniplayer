import { describe, expect, it } from "vitest";
import type { HlsInstanceLike } from "../../lib/hlsAbr";
import { MeasuredSmoothSwitch, type SmoothSwitchInput } from "./measuredSmoothSwitch";

function fixture() {
  const writes: number[] = [];
  const hls = { autoLevelEnabled: true, currentLevel: 1, nextAutoLevel: 0, startLevel: 1, autoLevelCapping: -1,
    levels: [{ height: 720, details: { live: false, fragments: Array.from({ length: 50 }, (_, sn) => ({ start: sn * 2, duration: 2 })) } }, { height: 1080 }],
  } as HlsInstanceLike;
  Object.defineProperty(hls, "nextLevel", { get: () => 1, set: (value: number) => { writes.push(value); hls.autoLevelEnabled = value === -1; } });
  const input: SmoothSwitchInput = { hls, time: 20, rate: 1, ahead: 80, hasPlayed: true, loading: false,
    paused: false, targetKbps: 2400, budgetKbps: 10000 };
  return { writes, hls, input };
}

describe("owned measured smooth-switch request", () => {
  it("uses the public smooth automatic selector once after a proved requested-quality upgrade", () => {
    const f = fixture(), owner = new MeasuredSmoothSwitch();
    owner.request(0, true);
    expect(owner.apply(f.input)).toBe(true);
    expect(f.writes).toEqual([-1]); expect(f.hls.autoLevelEnabled).toBe(true);
    expect(f.hls.currentLevel).toBe(1); expect(f.input.time).toBe(20);
    owner.request(0, false); expect(owner.apply(f.input)).toBe(false); expect(f.writes).toEqual([-1]);
  });

  it.each([{ paused: true }, { loading: true }, { hasPlayed: false }, { budgetKbps: 4799 },
    { budgetKbps: null }, { ahead: 11.9 }, { rate: 2, ahead: 23.9 }, { rate: 0 }, { time: Number.NaN }])(
    "preserves buffers when runtime admission is unsafe %j", patch => {
      const f = fixture(), owner = new MeasuredSmoothSwitch(); owner.request(0, true);
      expect(owner.apply({ ...f.input, ...patch })).toBe(false); expect(f.writes).toEqual([]);
    });

  it("requires an explicitly complete target and a contiguous actual fragment window", () => {
    for (const details of [undefined, { live: true, fragments: [{ start: 0, duration: 100 }] },
      { live: false, fragments: [{ start: 20, duration: 4 }, { start: 26, duration: 20 }] },
      { live: false, fragments: [{ start: 20, duration: 11 }] }]) {
      const f = fixture(), owner = new MeasuredSmoothSwitch(); owner.request(0, true);
      f.hls.levels![0].details = details;
      expect(owner.apply(f.input)).toBe(false); expect(f.writes).toEqual([]);
    }
  });

  it("cancels on a downgrade or seek reset and permits a later proved upgrade", () => {
    const f = fixture(), owner = new MeasuredSmoothSwitch();
    owner.request(0, true); owner.request(1, false); expect(owner.apply(f.input)).toBe(false);
    owner.request(0, true); owner.reset(); expect(owner.apply(f.input)).toBe(false);
    owner.request(0, false); expect(owner.apply(f.input)).toBe(false);
    owner.request(1, false); owner.request(0, true); expect(owner.apply(f.input)).toBe(true);
  });

  it("keeps a pending upgrade until its complete target becomes available", () => {
    const f = fixture(), owner = new MeasuredSmoothSwitch(); owner.request(0, true);
    const details = f.hls.levels![0].details; f.hls.levels![0].details = undefined;
    expect(owner.apply(f.input)).toBe(false); owner.request(0, false);
    f.hls.levels![0].details = details; expect(owner.apply(f.input)).toBe(true);
  });

  it.each([[9, true], [10, false], [15, false], [16, true]])(
    "counts no media from gap-marked target fragment %s (safe=%s)", (sn, safe) => {
      const f = fixture(), owner = new MeasuredSmoothSwitch(); owner.request(0, true);
      Object.assign(f.hls.levels![0].details!.fragments[sn]!, { gap: true });
      expect(owner.apply(f.input)).toBe(safe);
      expect(f.writes).toEqual(safe ? [-1] : []);
    });
});


it("does not flush while the engine has chosen a different recovery target", () => {
  const f = fixture(), owner = new MeasuredSmoothSwitch(); owner.request(0, true);
  f.hls.nextAutoLevel = 1;
  expect(owner.apply(f.input)).toBe(false); expect(f.writes).toEqual([]);
});
