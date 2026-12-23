import { describe, expect, it } from "vitest";
import { gateStarvationStep, initialGateStarvation, type GateStarvationInput, type GateStarvationState } from "./prebufferGate";

const T0 = 1_000_000;

function run(state: GateStarvationState, times: number[], overrides: Partial<GateStarvationInput> = {}): string[] {
  return times.map((now) => gateStarvationStep(state, { ahead: 0, coversPosition: true, seeking: false, now, ...overrides }));
}

describe("缓冲门槛饥饿看门狗", () => {
  it("缓冲增长时保持沉默并重置计时", () => {
    const state = initialGateStarvation();
    expect(gateStarvationStep(state, { ahead: 0, coversPosition: true, seeking: false, now: T0 })).toBe("none");
    expect(gateStarvationStep(state, { ahead: 1, coversPosition: true, seeking: false, now: T0 + 1_000 })).toBe("none");
    expect(gateStarvationStep(state, { ahead: 2, coversPosition: true, seeking: false, now: T0 + 2_000 })).toBe("none");
    expect(state.sinceAt).toBe(T0 + 2_000);
    expect(state.escalatedAt).toBe(0);
  });

  it("内容未覆盖播放位置时不武装（编码追赶/直传路径）", () => {
    const state = initialGateStarvation();
    const actions = run(state, [T0, T0 + 5_000, T0 + 20_000, T0 + 60_000], { coversPosition: false });
    expect(actions).toEqual(["none", "none", "none", "none"]);
    expect(state.sinceAt).toBe(0);
  });

  it("seek 过程中不武装", () => {
    const state = initialGateStarvation();
    const actions = run(state, [T0, T0 + 5_000, T0 + 20_000, T0 + 60_000], { seeking: true });
    expect(actions).toEqual(["none", "none", "none", "none"]);
    expect(state.sinceAt).toBe(0);
  });

  it("does not restart or rebuild an outstanding media transfer with an unchanged buffer", () => {
    const state = initialGateStarvation();
    expect(run(state, [T0, T0 + 6_000, T0 + 18_000, T0 + 60_000], { requestPending: true }))
      .toEqual(["none", "none", "none", "none"]);
    expect(state.rebuilds).toBe(0);
    // Once transport has settled, a genuinely idle engine still gets recovery.
    expect(run(state, [T0 + 61_000, T0 + 67_000, T0 + 79_000]))
      .toEqual(["none", "start-load", "rebuild"]);
  });

  it("连续饥饿 6 秒先 startLoad 复活，复活期间不重复", () => {
    const state = initialGateStarvation();
    const actions = run(state, [T0, T0 + 2_000, T0 + 5_500, T0 + 6_000, T0 + 8_000, T0 + 17_500]);
    // 18s 且距 startLoad ≥12s 才重建: 17.5s 处尚未到。
    expect(actions).toEqual(["none", "none", "none", "start-load", "none", "none"]);
  });

  it("复活无效则 18 秒后重建，重建后重新走阶梯，至多两次", () => {
    const state = initialGateStarvation();
    // 首轮: 0s 武装, 6s startLoad, 18s 重建。
    expect(run(state, [T0, T0 + 6_000, T0 + 18_000])).toEqual(["none", "start-load", "rebuild"]);
    expect(state.rebuilds).toBe(1);
    // 重建即重置饥饿窗口: 6s 后再次 startLoad, 18s 饥饿且距上次升级
    // ≥12s 第二次重建。
    expect(run(state, [T0 + 24_000, T0 + 30_000, T0 + 42_000])).toEqual(["start-load", "none", "rebuild"]);
    expect(state.rebuilds).toBe(2);
    // 第三轮: startLoad 仍会尝试(廉价且幂等), 但重建已封顶。
    expect(run(state, [T0 + 48_000, T0 + 54_000, T0 + 66_000, T0 + 120_000])).toEqual(["start-load", "none", "none", "none"]);
    expect(state.rebuilds).toBe(2);
  });

  it("缓冲恢复增长后重置饥饿窗口", () => {
    const state = initialGateStarvation();
    expect(gateStarvationStep(state, { ahead: 0, coversPosition: true, seeking: false, now: T0 })).toBe("none");
    expect(gateStarvationStep(state, { ahead: 0, coversPosition: true, seeking: false, now: T0 + 6_000 })).toBe("start-load");
    // 缓冲来了: 归零饥饿窗口, 清除 startLoad 标记。
    expect(gateStarvationStep(state, { ahead: 1.5, coversPosition: true, seeking: false, now: T0 + 7_000 })).toBe("none");
    expect(state.sinceAt).toBe(T0 + 7_000);
    expect(state.escalatedAt).toBe(0);
    // 再次饥饿要重新等满 6 秒。
    expect(gateStarvationStep(state, { ahead: 1.5, coversPosition: true, seeking: false, now: T0 + 12_000 })).toBe("none");
    expect(gateStarvationStep(state, { ahead: 1.5, coversPosition: true, seeking: false, now: T0 + 13_000 })).toBe("start-load");
  });
});
