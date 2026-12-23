import { expect, it } from "vitest";
import { MeasuredPrefetchPolicy, PREFETCH_LIMITS, type PrefetchObservation } from "./measuredPrefetch";

function observation(overrides: Partial<PrefetchObservation> = {}): PrefetchObservation {
  return { now: 1000, saveData: false, stallsIn30s: 0, sampleFresh: true, inflightSlow: false,
    riskKbps: 10_000, targetKbps: 1200, rate: 1, actualBufferSeconds: 30,
    paused: false, hidden: false, sourceHasPlayed: true, ...overrides };
}

it("starts bounded and raises only on weak evidence", () => {
  const policy = new MeasuredPrefetchPolicy();
  const startup = policy.observe(observation({ sourceHasPlayed: false }));
  expect(startup).toMatchObject({ mode: "normal", cap: 24, maxMaxBufferLength: 30 });
  const steady = policy.observe(observation({ now: 2000 }));
  expect(steady).toMatchObject({ mode: "normal", cap: 30, maxMaxBufferLength: 36 });
  const weak = policy.observe(observation({ now: 3000, stallsIn30s: 1 }));
  expect(weak).toMatchObject({ mode: "protective", cap: 60, maxMaxBufferLength: 66 });
});

it("does not treat an unknown or stale throughput as weak evidence", () => {
  const policy = new MeasuredPrefetchPolicy();
  policy.observe(observation({ sourceHasPlayed: false }));
  const unknown = policy.observe(observation({ now: 2000, sampleFresh: false, riskKbps: null }));
  expect(unknown.mode).toBe("normal");
  expect(unknown.cap).toBe(30);
});

it("keeps saveData protective and never enters and exits in the same round", () => {
  const policy = new MeasuredPrefetchPolicy();
  policy.observe(observation({ sourceHasPlayed: false }));
  const protectedRound = policy.observe(observation({ now: 2000, saveData: true }));
  expect(protectedRound).toMatchObject({ mode: "protective", cap: 60 });
  const healthyButStillSaveData = policy.observe(observation({ now: 120_000, saveData: true }));
  expect(healthyButStillSaveData.mode).toBe("protective");
  expect(healthyButStillSaveData.cap).toBe(60);
});

it("requires 60s of fresh, unpaused, visible, buffered health to leave protective", () => {
  const policy = new MeasuredPrefetchPolicy();
  policy.observe(observation({ sourceHasPlayed: false }));
  policy.observe(observation({ now: 2000, stallsIn30s: 1 }));
  expect(policy.observe(observation({ now: 62_000, actualBufferSeconds: 20 })).mode).toBe("protective");
  expect(policy.observe(observation({ now: 122_000, actualBufferSeconds: 20 })).mode).toBe("normal");
  expect(policy.currentCap).toBe(30);
});

it("resets health on pause, hidden, stale samples and lifecycle changes", () => {
  const policy = new MeasuredPrefetchPolicy();
  policy.observe(observation({ sourceHasPlayed: false }));
  policy.observe(observation({ now: 2000, stallsIn30s: 1 }));
  policy.observe(observation({ now: 62_000, actualBufferSeconds: 20 }));
  policy.observe(observation({ now: 70_000, actualBufferSeconds: 20, paused: true }));
  expect(policy.healthStartedAt).toBeNull();
  expect(policy.observe(observation({ now: 140_000, actualBufferSeconds: 20 })).mode).toBe("protective");
  policy.resetHealth();
  expect(policy.healthStartedAt).toBeNull();
  expect(policy.currentMode).toBe("protective");
});

it("never lowers the configured cap below the floor and reset returns startup", () => {
  const policy = new MeasuredPrefetchPolicy();
  policy.observe(observation({ sourceHasPlayed: false }));
  expect(PREFETCH_LIMITS.floor).toBe(12);
  policy.reset();
  const resumed = policy.observe(observation({ now: 2000, sourceHasPlayed: false }));
  expect(resumed.cap).toBe(PREFETCH_LIMITS.startup);
  expect(resumed.maxMaxBufferLength).toBe(PREFETCH_LIMITS.startup + PREFETCH_LIMITS.extra);
});

it("keeps low-def emergency prefetch short when completed delivery can refill it safely", () => {
  const policy = new MeasuredPrefetchPolicy();
  policy.observe(observation({ stallsIn30s: 1 }));
  const fallback = { lowDefFallback: true, riskKbps: 900, targetKbps: 600 };
  expect(policy.observe(observation(fallback))).toMatchObject({ mode: "protective", cap: 18, maxMaxBufferLength: 18 });
  expect(policy.observe(observation({ ...fallback, sampleFresh: false })).cap).toBe(60);
  expect(policy.observe(observation({ ...fallback, riskKbps: 700 })).cap).toBe(60);
  expect(policy.observe(observation({ ...fallback, saveData: true })).cap).toBe(60);
  expect(policy.observe(observation({ ...fallback, lowDefFallback: false })).cap).toBe(60);
});
