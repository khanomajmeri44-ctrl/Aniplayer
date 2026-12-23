import { expect, it } from "vitest";
import { DecisionTimeline, type AbrTargetObservation } from "./measuredDecisionReplay";

function target(overrides: Partial<AbrTargetObservation> = {}): AbrTargetObservation {
  return { at: 1000, wallAt: 1000, attachmentId: 1, epoch: 1, recipeId: "recipe",
    renditionId: "low", level: 1, height: 1080, kbps: 1200, kind: "start", ...overrides };
}

it("keeps the original decisionId and decisionAt across budget changes until presentation", () => {
  const timeline = new DecisionTimeline();
  const first = timeline.observeTarget(target());
  expect(first?.decisionId).toBe(1);
  const changedBudget = timeline.observeTarget(target({ at: 2000, kbps: 1300, kind: "hold" }));
  expect(changedBudget?.decisionId).toBe(1);
  expect(changedBudget?.decisionAt).toBe(1000);
  timeline.observeRequest({ at: 2500, wallAt: 2500, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 7, partIndex: null, attempt: 0, start: true });
  timeline.observeRequest({ at: 2600, wallAt: 2600, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 7, partIndex: null, attempt: 0, start: false, end: true });
  timeline.observePresented({ at: 31000, wallAt: 31000, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 1080, fragSn: 7, evidence: "frag-changed", appliedLevel: 1 });
  const summary = timeline.summary(31000);
  expect(summary.decisions).toBe(1);
  expect(summary.presented).toBe(1);
  expect(summary.decisionToRequestMs).toBe(1500);
  expect(summary.requestToPresentedMs).toBe(28500);
  expect(summary.decisionToPresentedMs).toBe(30000);
});

it("supersedes an unobserved target instead of recording zero latency", () => {
  const timeline = new DecisionTimeline();
  timeline.observeTarget(target());
  timeline.observeTarget(target({ at: 2000, renditionId: "high", level: 0, height: 720, kbps: 2400, kind: "switch" }));
  const summary = timeline.summary(3000);
  expect(summary.decisions).toBe(2);
  expect(summary.superseded).toBe(1);
  expect(summary.pending).toBe(1);
  expect(summary.decisionToPresentedMs).toBeNull();
  expect(summary.lastDecision?.renditionId).toBe("high");
  expect(summary.switchCount).toBe(1);
});

it("uses the request that led to presentation, not a retried request, for request latency", () => {
  const timeline = new DecisionTimeline();
  timeline.observeTarget(target({ kind: "start" }));
  timeline.observeRequest({ at: 1500, wallAt: 1500, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 1, partIndex: null, attempt: 0, start: true });
  timeline.observeRequest({ at: 1500, wallAt: 1500, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 1, partIndex: null, attempt: 0, start: false, end: true });
  timeline.observeRequest({ at: 3000, wallAt: 3000, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 2, partIndex: null, attempt: 1, start: true });
  timeline.observeRequest({ at: 3500, wallAt: 3500, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 2, partIndex: null, attempt: 1, start: false, end: true });
  timeline.observePresented({ at: 4000, wallAt: 4000, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 1080, fragSn: 2 });
  const summary = timeline.summary(4000);
  expect(summary.decisionToRequestMs).toBe(500);
  expect(summary.requestToPresentedMs).toBe(1000);
  expect(summary.decisionToPresentedMs).toBe(3000);
});

it("does not present a decoder-height mismatch or a same-height different level", () => {
  const timeline = new DecisionTimeline();
  timeline.observeTarget(target({ renditionId: "high", level: 0, height: 720, kind: "start" }));
  timeline.observeRequest({ at: 1100, wallAt: 1100, attachmentId: 1, epoch: 1,
    level: 0, fragSn: 1, partIndex: null, attempt: 0, start: true });
  timeline.observeRequest({ at: 1150, wallAt: 1150, attachmentId: 1, epoch: 1,
    level: 0, fragSn: 1, partIndex: null, attempt: 0, start: false, end: true });
  expect(timeline.observePresented({ at: 2000, wallAt: 2000, attachmentId: 1, epoch: 1,
    level: 0, decoderHeight: 1080, fragSn: 1 })).toBeNull();
  expect(timeline.summary(2000).presented).toBe(0);
  expect(timeline.observePresented({ at: 3000, wallAt: 3000, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 720, fragSn: 1 })).toBeNull();
  expect(timeline.summary(3000).presented).toBe(0);
  timeline.observePresented({ at: 4000, wallAt: 4000, attachmentId: 1, epoch: 1,
    level: 0, decoderHeight: 720, fragSn: 1 });
  expect(timeline.summary(4000).presented).toBe(1);
});

it("marks pending age without inventing a presented latency", () => {
  const timeline = new DecisionTimeline();
  timeline.observeTarget(target({ kind: "start" }));
  const summary = timeline.summary(31000);
  expect(summary.pending).toBe(1);
  expect(summary.pendingAgeMs).toBe(30000);
  expect(summary.decisionToPresentedMs).toBeNull();
});

it("cancels on seek and records unattached targets as not observed", () => {
  const timeline = new DecisionTimeline();
  timeline.observeTarget(target({ kind: "start" }));
  timeline.lifecycle("seek");
  expect(timeline.summary(2000).cancelled).toBe(1);
  timeline.observeTarget(target({ at: 3000, kind: "start" }));
  timeline.endAttachment("unmount", "not-observed");
  const summary = timeline.summary(4000);
  expect(summary.cancelled).toBe(1);
  expect(summary.notObserved).toBe(1);
  expect(summary.decisionToPresentedMs).toBeNull();
});

it("does not count the same target after seek or rate lifecycle as a switch", () => {
  const timeline = new DecisionTimeline();
  timeline.observeTarget(target({ kind: "start" }));
  timeline.lifecycle("seek");
  timeline.observeTarget(target({ at: 3000, kind: "start" }));
  expect(timeline.summary(4000).switchCount).toBe(0);
  timeline.lifecycle("rate");
  timeline.observeTarget(target({ at: 5000, kind: "start" }));
  expect(timeline.summary(6000).switchCount).toBe(0);
  timeline.observeTarget(target({ at: 7000, renditionId: "high", level: 0, kind: "switch" }));
  expect(timeline.summary(7000).switchCount).toBe(1);
});

it("never invents a presentation without a request or with a mismatched fragSn", () => {
  const timeline = new DecisionTimeline();
  timeline.observeTarget(target());
  expect(timeline.observePresented({ at: 2000, wallAt: 2000, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 1080, fragSn: 1 })).toBeNull();
  timeline.observeRequest({ at: 2500, wallAt: 2500, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 5, partIndex: null, attempt: 0, start: true });
  timeline.observeRequest({ at: 2600, wallAt: 2600, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 5, partIndex: null, attempt: 0, start: false, end: true });
  expect(timeline.observePresented({ at: 3000, wallAt: 3000, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 1080, fragSn: 1 })).toBeNull();
  expect(timeline.summary(3000).presented).toBe(0);
  expect(timeline.observePresented({ at: 4000, wallAt: 4000, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 1080, fragSn: 5 })).not.toBeNull();
  expect(timeline.summary(4000).presented).toBe(1);
});

it("counts authority mismatches only while a request is pending", () => {
  const timeline = new DecisionTimeline();
  timeline.observeTarget(target({ kind: "start" }));
  timeline.observeLevelSwitch(1);
  expect(timeline.summary(1000).authorityMismatches).toBe(0);
  timeline.observeRequest({ at: 1100, wallAt: 1100, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 1, partIndex: null, attempt: 0, start: true });
  timeline.observeLevelSwitch(0);
  timeline.observeLevelSwitch(1);
  expect(timeline.summary(2000).authorityMismatches).toBe(1);
});
