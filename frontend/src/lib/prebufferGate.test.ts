import { describe, expect, it } from "vitest";
import {
  bufferGateAllows,
  bufferGateCanRequestPlay,
  BUFFER_GATE_THRESHOLDS,
  shouldAttemptPlay,
  type BufferGateContext,
} from "./prebufferGate";

function memoryContext(overrides: Partial<BufferGateContext> = {}): BufferGateContext {
  return {
    bufferedAheadSeconds: 10,
    playbackRate: 1,
    contentDurationSeconds: 240,
    contentStartSeconds: 0,
    localPlaybackSeconds: 10,
    ...overrides,
  };
}

describe("play request admission", () => {
  it.each([[0, false], [1, false], [2, true], [3, true], [4, true]])(
    "requires a current frame at readyState %s without waiting for future data",
    (readyState, allowed) => {
      expect(bufferGateCanRequestPlay({ allowed: true }, { readyState: Number(readyState), seeking: false })).toBe(allowed);
    },
  );

  it("does not bypass an insufficient buffer or an unfinished media seek", () => {
    expect(bufferGateCanRequestPlay({ allowed: false }, { readyState: 4, seeking: false })).toBe(false);
    expect(bufferGateCanRequestPlay({ allowed: true }, { readyState: 2, seeking: true })).toBe(false);
  });
});

describe("缓冲门槛", () => {
  it("常规起播需 2 秒连续缓冲", () => {
    expect(bufferGateAllows(memoryContext({ bufferedAheadSeconds: 1 })).allowed).toBe(false);
    expect(bufferGateAllows(memoryContext({ bufferedAheadSeconds: 2 })).allowed).toBe(true);
  });

  it("弱网门槛 6 秒，恢复 8 秒", () => {
    expect(bufferGateAllows(memoryContext({ weakNetwork: true, bufferedAheadSeconds: 5 })).allowed).toBe(false);
    expect(bufferGateAllows(memoryContext({ weakNetwork: true, bufferedAheadSeconds: 6 })).allowed).toBe(true);
    expect(bufferGateAllows(memoryContext({ recovering: true, bufferedAheadSeconds: 7 })).allowed).toBe(false);
    expect(bufferGateAllows(memoryContext({ recovering: true, bufferedAheadSeconds: 8 })).allowed).toBe(true);
    expect(BUFFER_GATE_THRESHOLDS).toMatchObject({ normalStart: 2, weakStart: 6, recover: 8 });
  });

  it("倍速按速率放大门槛", () => {
    expect(bufferGateAllows(memoryContext({ playbackRate: 2, bufferedAheadSeconds: 3 })).allowed).toBe(false);
    expect(bufferGateAllows(memoryContext({ playbackRate: 2, bufferedAheadSeconds: 4 })).allowed).toBe(true);
  });

  it("真实片尾：所需缓冲缩小到剩余量且必须有可播数据（审查探针回归）", () => {
    // 前向缓冲 0 时不得以 tail-short 放行（旧缺陷：无条件放行）。
    const probe = memoryContext({ contentDurationSeconds: 100, localPlaybackSeconds: 98, bufferedAheadSeconds: 0, recovering: true });
    expect(bufferGateAllows(probe).allowed).toBe(false);
    // 有 1s 可播但剩余 2s：门槛缩小到 2s，仍不足 → 不放行。
    expect(bufferGateAllows({ ...probe, bufferedAheadSeconds: 1 }).allowed).toBe(false);
    // 缓冲覆盖到片尾 → 放行，门槛为剩余量。
    const full = bufferGateAllows({ ...probe, bufferedAheadSeconds: 2 });
    expect(full.allowed).toBe(true);
    expect(full.reason).toBe("tail-short");
    expect(full.requiredSeconds).toBe(2);
  });

  it("编码前沿不当片尾（审查探针回归：900s 源/前沿 10s/位置 8s/ahead 2s）", () => {
    // 页面参数转换链路：源 900s、转码起点 0、前沿 10s（编码中）。
    // recovering 门槛 8s > ahead 2s → 不放行（旧缺陷 tail-short 放行）。
    const ctx = memoryContext({
      contentDurationSeconds: 900,
      contentStartSeconds: 0,
      localPlaybackSeconds: 8,
      bufferedAheadSeconds: 2,
      encodedFrontierSeconds: 10,
      recovering: true,
    });
    const verdict = bufferGateAllows(ctx);
    expect(verdict.allowed).toBe(false);
    expect(verdict.reason).toBe("encoding-ongoing");
    // 前沿推进到 12s 后：剩余可缓冲 4s 仍 < 8s 门槛 → 继续等。
    const ctx2 = memoryContext({
      contentDurationSeconds: 900,
      contentStartSeconds: 0,
      localPlaybackSeconds: 8,
      bufferedAheadSeconds: 2,
      encodedFrontierSeconds: 12,
      recovering: true,
    });
    expect(bufferGateAllows(ctx2).allowed).toBe(false);
  });

  it("非零起点转码：坐标统一换算（源 240s、起点 75s、局部 20s）", () => {
    // 绝对位置 95，距片尾 145 → 非尾段，按 8s 恢复门槛。
    const ctx = memoryContext({
      contentDurationSeconds: 240,
      contentStartSeconds: 75,
      localPlaybackSeconds: 20,
      bufferedAheadSeconds: 3,
      recovering: true,
    });
    // remainingKnown = 240 - (75+20) = 145 > 8 → 常规门槛。
    expect(bufferGateAllows(ctx).allowed).toBe(false);
    expect(bufferGateAllows(ctx).requiredSeconds).toBe(8);
    // 接近真实片尾：绝对位置 239，局部 = 239-75 = 164。
    const nearEnd = memoryContext({
      contentDurationSeconds: 240,
      contentStartSeconds: 75,
      localPlaybackSeconds: 164,
      bufferedAheadSeconds: 1,
      recovering: true,
    });
    const verdict = bufferGateAllows(nearEnd);
    expect(verdict.allowed).toBe(true);
    expect(verdict.reason).toBe("tail-short");
    expect(verdict.requiredSeconds).toBe(1);
  });

  it("从 0 起转码：起点 0 时局部与绝对一致", () => {
    const ctx = memoryContext({
      contentDurationSeconds: 240,
      contentStartSeconds: 0,
      localPlaybackSeconds: 238,
      bufferedAheadSeconds: 2,
      recovering: true,
    });
    const verdict = bufferGateAllows(ctx);
    expect(verdict.allowed).toBe(true);
    expect(verdict.reason).toBe("tail-short");
    expect(verdict.requiredSeconds).toBe(2);
  });

  it("尾段分片取整容差：源 90s/末分片 89.9s 的片尾 seek 不再空等（浏览器探针回归）", () => {
    // 真实场景（probe C）：源 90.0s，HLS 末分片只到 89.9s；seek 到 88.5s
    // 后剩余 1.5s 是可达缓冲的上限只有 1.4s——精确比较永远差 0.1s，
    // 只能等 15s max-wait。容差 0.5s 后应立即以 tail-short 放行。
    const ctx = memoryContext({
      contentDurationSeconds: 90,
      contentStartSeconds: 0,
      localPlaybackSeconds: 88.5,
      bufferedAheadSeconds: 1.4,
    });
    const verdict = bufferGateAllows(ctx);
    expect(verdict.allowed).toBe(true);
    expect(verdict.reason).toBe("tail-short");
    expect(verdict.requiredSeconds).toBe(1.5);
    // 容差不豁免"必须有真实数据"：ahead=0 仍然不放行。
    expect(bufferGateAllows({ ...ctx, bufferedAheadSeconds: 0 }).allowed).toBe(false);
  });

  it("max-wait 降级：至少 1 秒可播数据", () => {
    const base = memoryContext({ bufferedAheadSeconds: 1.2, waitedMs: 15_000, maxWaitMs: 15_000 });
    const verdict = bufferGateAllows(base);
    expect(verdict.allowed).toBe(true);
    expect(verdict.reason).toBe("max-wait");
    expect(bufferGateAllows({ ...base, bufferedAheadSeconds: 0.4 }).allowed).toBe(false);
  });

  it("用户暂停不被自动恢复覆盖", () => {
    expect(shouldAttemptPlay({ intent: true, userPaused: true, gateAllowed: true })).toBe(false);
    expect(shouldAttemptPlay({ intent: true, userPaused: false, gateAllowed: true })).toBe(true);
    expect(shouldAttemptPlay({ intent: false, userPaused: false, gateAllowed: true })).toBe(false);
  });
});

it("allows only the bounded MPEG timestamp alignment gap, including while encoding", () => {
  for (const frontier of [undefined, 30]) {
    const context = memoryContext({ weakNetwork: true, encodedFrontierSeconds: frontier });
    expect(bufferGateAllows({ ...context, bufferedAheadSeconds: 5.973 }).allowed).toBe(true);
    expect(bufferGateAllows({ ...context, bufferedAheadSeconds: 5.94 }).allowed).toBe(false);
    expect(bufferGateAllows({ ...context, bufferedAheadSeconds: 2 }).allowed).toBe(false);
    expect(bufferGateAllows({ ...context, bufferedAheadSeconds: 0 }).allowed).toBe(false);
    expect(bufferGateAllows({ ...context, bufferedAheadSeconds: 11.94, playbackRate: 2 }).allowed).toBe(false);
  }
});

it('uses the bounded wait fallback during ongoing encoding without mistaking its frontier for the episode end', () => {
  const context = memoryContext({ contentDurationSeconds: 1400, contentStartSeconds: 142,
    localPlaybackSeconds: 64, encodedFrontierSeconds: 346, recovering: true,
    bufferedAheadSeconds: 2.7, waitedMs: 14999, maxWaitMs: 15000 });
  expect(bufferGateAllows(context)).toMatchObject({ allowed: false, reason: 'encoding-ongoing', requiredSeconds: 8 });
  expect(bufferGateAllows({ ...context, waitedMs: 15000 })).toEqual({ allowed: true, reason: 'max-wait', requiredSeconds: 8 });
  expect(bufferGateAllows({ ...context, waitedMs: 60000, bufferedAheadSeconds: 0.9 }).allowed).toBe(false);
  expect(bufferGateAllows({ ...context, waitedMs: 60000, bufferedAheadSeconds: 0 }).allowed).toBe(false);
  expect(bufferGateAllows({ ...context, waitedMs: 60000, maxWaitMs: undefined }).allowed).toBe(false);
});
