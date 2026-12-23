import { expect, it } from "vitest";
import { MeasuredStartupPhase, type StartupPhaseObservation } from "./measuredPhase";

function observation(overrides: Partial<StartupPhaseObservation> = {}): StartupPhaseObservation {
  return { now: 0, selectedId: "low", targetId: "high", nextKbps: 2000, budgetKbps: 3000,
    bufferedAheadMediaSeconds: 16, playbackRate: 1, stalls: 0, sampleId: "sample-a", sampleFresh: true,
    lastSwitchAt: Number.NEGATIVE_INFINITY, ...overrides };
}

it("promotes one frontier step and consumes each sample once", () => {
  const phase = new MeasuredStartupPhase(0);
  expect(phase.observe(observation())).toMatchObject({ stage: "startup", promote: true });
  expect(phase.consumedSamples).toBe(1);
  expect(phase.observe(observation({ now: 1000 }))).toMatchObject({ promote: false });
  expect(phase.observe(observation({ now: 1000, sampleId: "sample-b" }))).toMatchObject({ promote: true });
});

it("requires an 8s media buffer, affordable next step and 2s dwell", () => {
  const phase = new MeasuredStartupPhase(0);
  expect(phase.observe(observation({ bufferedAheadMediaSeconds: 7 }))).toMatchObject({ promote: false });
  expect(phase.observe(observation({ now: 1000, budgetKbps: 1999 }))).toMatchObject({ promote: false });
  expect(phase.observe(observation({ now: 2000, sampleId: "sample-c" }))).toMatchObject({ promote: true });
});

it("exits startup after30s or4s of a stable target with12s buffer", () => {
  const timedOut = new MeasuredStartupPhase(0);
  expect(timedOut.observe(observation({ now: 30_000 })).stage).toBe("steady");
  const stable = new MeasuredStartupPhase(0);
  expect(stable.observe(observation({ now: 1000, selectedId: "high", targetId: "high" })).stage).toBe("startup");
  expect(stable.observe(observation({ now: 5000, selectedId: "high", targetId: "high" })).stage).toBe("steady");
});

it("resetEvidence clears proof window, consumed samples and the healthy timer", () => {
  const phase = new MeasuredStartupPhase(0);
  expect(phase.observe(observation())).toMatchObject({ promote: true, proven: false });
  expect(phase.observe(observation({ now: 1000, sampleId: "sample-b" })))
    .toMatchObject({ promote: true, proven: true });
  expect(phase.consumedSamples).toBe(2);
  phase.resetEvidence();
  expect(phase.consumedSamples).toBe(0);
  expect(phase.observe(observation({ now: 2000, sampleId: "sample-new" })))
    .toMatchObject({ promote: true, proven: false });
});

it("resetStability keeps the stage but clears the healthy timer", () => {
  const phase = new MeasuredStartupPhase(0);
  phase.observe(observation({ now: 1000, selectedId: "high", targetId: "high" }));
  phase.resetStability();
  expect(phase.currentStage).toBe("startup");
  expect(phase.observe(observation({ now: 6000, selectedId: "high", targetId: "high" })).stage).toBe("startup");
});
