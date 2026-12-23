import { expect, it } from "vitest";
import { ABR_TRACE_EVENT_LIMIT } from "./measuredAbrConfig";
import { MeasuredAbrTrace, type AbrTickInput } from "./measuredAbrTrace";

function tick(at: number, overrides: Partial<AbrTickInput> = {}): AbrTickInput {
  return { at, wallAt: at, source: "media-A", aheadMediaSeconds: 0.5, aheadWallSeconds: 0.5,
    rate: 1, stalls: 0, riskKbps: null, budgetKbps: null, selectedIndex: 1, selectedId: "low",
    targetIndex: 1, targetId: "low", targetHeight: 1080, targetKbps: 1200, kind: "hold",
    requestedLevel: 1, appliedLevel: 1, maxBufferLength: 30, actualBufferSeconds: 0.5,
    sourceHasPlayed: true, phaseTag: "steady", prefetchMode: "normal", ...overrides };
}

it("correlates a decision, request and presentation through the trace summary", () => {
  const trace = new MeasuredAbrTrace();
  trace.beginAttachment({ at: 0, wallAt: 0, attachmentId: 4, epoch: 2, recipeId: "recipe" });
  trace.observeTick(tick(1000, { kind: "start" }));
  trace.observeRequest({ at: 1500, wallAt: 1500, attachmentId: 4, epoch: 2,
    level: 1, fragSn: 3, partIndex: null, attempt: 0, start: true });
  trace.observeRequest({ at: 2000, wallAt: 2000, attachmentId: 4, epoch: 2,
    level: 1, fragSn: 3, partIndex: null, attempt: 0, start: false, end: true });
  trace.observePresented({ at: 4000, wallAt: 4000, attachmentId: 4, epoch: 2,
    level: 1, decoderHeight: 1080, fragSn: 3, evidence: "frag-changed", appliedLevel: 1 });
  const summary = trace.summary(4000);
  expect(summary.decisions).toBe(1);
  expect(summary.presented).toBe(1);
  expect(summary.decisionToRequestMs).toBe(500);
  expect(summary.requestToPresentedMs).toBe(2500);
  expect(summary.decisionToPresentedMs).toBe(3000);
  expect(summary.attachmentId).toBe(4);
  expect(summary.recipeId).toBe("recipe");
  expect(summary.effectiveBufferSeconds).toBe(0.5);
  expect(summary.maxBufferLength).toBe(30);
  expect(summary.lastTick?.selectedId).toBe("low");
  expect(JSON.parse(trace.toJSONL().split("\n")[0])).toMatchObject({ type: "attachment", attachmentId: 4 });
});

it("keeps one decision when only budget and throughput observations change", () => {
  const trace = new MeasuredAbrTrace();
  trace.beginAttachment({ at: 0, wallAt: 0, attachmentId: 1, epoch: 1, recipeId: "recipe" });
  trace.observeTick(tick(1000, { kind: "start", budgetKbps: 1000, riskKbps: 1200 }));
  trace.observeTick(tick(2000, { kind: "hold", budgetKbps: 1300, riskKbps: 1500 }));
  trace.observeTick(tick(3000, { kind: "hold", budgetKbps: 800, riskKbps: 900 }));
  const summary = trace.summary(3000);
  expect(summary.decisions).toBe(1);
  expect(summary.lastDecision?.decisionId).toBe(1);
  expect(summary.lastDecision?.decisionAt).toBe(1000);
  expect(summary.lastTick?.budgetKbps).toBe(800);
});

it("updates the attachment recipe without changing the target decision", () => {
  const trace = new MeasuredAbrTrace();
  trace.beginAttachment({ at: 0, wallAt: 0, attachmentId: 1, epoch: 1, recipeId: "" });
  trace.observeTick(tick(1000, { kind: "start" }));
  trace.setRecipeId("measured-recipe");
  const summary = trace.summary(2000);
  expect(summary.recipeId).toBe("measured-recipe");
  expect(summary.decisions).toBe(1);
  expect(summary.pending).toBe(1);
});

it("keeps lifecycle epochs aligned with subsequent requests and presentations", () => {
  const trace = new MeasuredAbrTrace();
  trace.beginAttachment({ at: 0, wallAt: 0, attachmentId: 1, epoch: 1, recipeId: "recipe" });
  trace.observeTick(tick(1000, { kind: "start" }));
  trace.lifecycle("seek", 1500, 2);
  trace.observeTick(tick(2000, { kind: "start" }));
  trace.observeRequest({ at: 2200, wallAt: 2200, attachmentId: 1, epoch: 2,
    level: 1, fragSn: 1, partIndex: null, attempt: 0, start: true });
  trace.observeRequest({ at: 2300, wallAt: 2300, attachmentId: 1, epoch: 2,
    level: 1, fragSn: 1, partIndex: null, attempt: 0, start: false, end: true });
  trace.observePresented({ at: 3000, wallAt: 3000, attachmentId: 1, epoch: 2,
    level: 1, decoderHeight: 1080, fragSn: 1, evidence: "frag-changed", appliedLevel: 1 });
  const summary = trace.summary(3000);
  expect(summary.epoch).toBe(2);
  expect(summary.lastTick?.epoch).toBe(2);
  expect(summary.presented).toBe(1);
  expect(summary.decisionToRequestMs).toBe(200);
  expect(summary.requestToPresentedMs).toBe(800);
});

it("resets timeline counters for a new attachment but keeps the event log", () => {
  const trace = new MeasuredAbrTrace();
  trace.beginAttachment({ at: 0, wallAt: 0, attachmentId: 1, epoch: 1, recipeId: "recipe" });
  trace.observeTick(tick(1000, { kind: "start" }));
  trace.observeRequest({ at: 1200, wallAt: 1200, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 1, partIndex: null, attempt: 0, start: true });
  trace.observeRequest({ at: 1300, wallAt: 1300, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 1, partIndex: null, attempt: 0, start: false, end: true });
  trace.observePresented({ at: 2000, wallAt: 2000, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 1080, fragSn: 1 });
  trace.observeTick(tick(3000, { selectedId: "high", selectedIndex: 0, targetId: "high", targetIndex: 0, kind: "switch" }));
  expect(trace.summary(3000).decisions).toBe(2);
  trace.beginAttachment({ at: 4000, wallAt: 4000, attachmentId: 2, epoch: 2, recipeId: "next" });
  const summary = trace.summary(5000);
  expect(summary.attachmentId).toBe(2);
  expect(summary.epoch).toBe(2);
  expect(summary.decisions).toBe(0);
  expect(summary.presented).toBe(0);
  expect(summary.switchCount).toBe(0);
  expect(summary.lastPresented).toBeNull();
  expect(trace.toJSONL()).toContain('"type":"attachment"');
});

it("never presents an in-flight request or a mismatched old fragment", () => {
  const trace = new MeasuredAbrTrace();
  trace.beginAttachment({ at: 0, wallAt: 0, attachmentId: 1, epoch: 1, recipeId: "recipe" });
  trace.observeTick(tick(1000, { kind: "switch", selectedIndex: 1, selectedId: "high",
    targetIndex: 1, targetId: "high", targetHeight: 720, targetKbps: 1500 }));
  trace.observeRequest({ at: 1100, wallAt: 1100, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 5, partIndex: null, attempt: 0, start: true });
  expect(trace.observePresented({ at: 1200, wallAt: 1200, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 720, fragSn: 2, evidence: "frag-changed", appliedLevel: 1 })).toBeNull();
  expect(trace.observePresented({ at: 1200, wallAt: 1200, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 720, fragSn: null, evidence: "frag-changed", appliedLevel: 1 })).toBeNull();
  expect(trace.summary(1200).presented).toBe(0);
});

it("associates a presentation with an early completed fragment beyond the exported request window", () => {
  const trace = new MeasuredAbrTrace();
  trace.beginAttachment({ at: 0, wallAt: 0, attachmentId: 1, epoch: 1, recipeId: "recipe" });
  trace.observeTick(tick(1000, { kind: "switch", selectedIndex: 1, selectedId: "high",
    targetIndex: 1, targetId: "high", targetHeight: 720, targetKbps: 1500 }));
  for (let sn = 1; sn <= 15; sn += 1) {
    trace.observeRequest({ at: 1000 + sn * 10, wallAt: 1000 + sn * 10, attachmentId: 1, epoch: 1,
      level: 1, fragSn: sn, partIndex: null, attempt: 0, start: true });
    trace.observeRequest({ at: 1005 + sn * 10, wallAt: 1005 + sn * 10, attachmentId: 1, epoch: 1,
      level: 1, fragSn: sn, partIndex: null, attempt: 0, start: false, end: true });
  }
  expect(trace.summary(1200).lastDecision?.requests.map(row => row.fragSn)).toEqual([8, 9, 10, 11, 12, 13, 14, 15]);
  const presented = trace.observePresented({ at: 1200, wallAt: 1200, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 720, fragSn: 1, evidence: "frag-changed", appliedLevel: 1 });
  expect(presented?.state).toBe("presented");
  expect(presented?.presentationRequestAt).toBe(1010);
  expect(presented?.presentationEvidence).toBe("frag-changed");
});

it("does not let a newer in-flight request become the fragSn-null presentation", () => {
  const trace = new MeasuredAbrTrace();
  trace.beginAttachment({ at: 0, wallAt: 0, attachmentId: 1, epoch: 1, recipeId: "recipe" });
  trace.observeTick(tick(1000, { kind: "switch", selectedIndex: 1, selectedId: "high",
    targetIndex: 1, targetId: "high", targetHeight: 720, targetKbps: 1500 }));
  trace.observeRequest({ at: 1010, wallAt: 1010, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 1, partIndex: null, attempt: 0, start: true });
  trace.observeRequest({ at: 1015, wallAt: 1015, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 1, partIndex: null, attempt: 0, start: false, end: true });
  trace.observeRequest({ at: 1100, wallAt: 1100, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 2, partIndex: null, attempt: 0, start: true });
  expect(trace.observePresented({ at: 1200, wallAt: 1200, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 720, fragSn: null, evidence: "frag-changed", appliedLevel: 1 })?.presentedAt).toBe(1200);
  // The completed sn=1 is the association; sn=2 stays in flight.
  expect(trace.summary(1200).lastPresented?.presentationRequestAt).toBe(1010);
});

it("completes a cross-height presentation on decoder resize with frag-changed evidence", () => {
  const trace = new MeasuredAbrTrace();
  trace.beginAttachment({ at: 0, wallAt: 0, attachmentId: 1, epoch: 1, recipeId: "recipe" });
  trace.observeTick(tick(1000, { kind: "switch", selectedIndex: 1, selectedId: "high",
    targetIndex: 1, targetId: "high", targetHeight: 720, targetKbps: 1500 }));
  trace.observeRequest({ at: 1100, wallAt: 1100, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 3, partIndex: null, attempt: 0, start: true });
  trace.observeRequest({ at: 1150, wallAt: 1150, attachmentId: 1, epoch: 1,
    level: 1, fragSn: 3, partIndex: null, attempt: 0, start: false, end: true });
  expect(trace.observePresented({ at: 1200, wallAt: 1200, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 1080, fragSn: 3, evidence: "frag-changed", appliedLevel: 1 })).toBeNull();
  const presented = trace.observePresented({ at: 1300, wallAt: 1300, attachmentId: 1, epoch: 1,
    level: 1, decoderHeight: 720, fragSn: 3, evidence: "frag-changed", appliedLevel: 1 });
  expect(presented?.state).toBe("presented");
  expect(presented?.presentationEvidence).toBe("frag-changed");
});

it("bounds the event ring and resets on clear", () => {
  const trace = new MeasuredAbrTrace();
  trace.beginAttachment({ at: 0, wallAt: 0, attachmentId: 1, epoch: 1, recipeId: "recipe" });
  for (let index = 0; index < ABR_TRACE_EVENT_LIMIT + 10; index += 1) {
    trace.observeTick(tick(index + 1, { kind: index === 0 ? "start" : "hold" }));
  }
  const lines = trace.toJSONL().split("\n");
  expect(lines).toHaveLength(ABR_TRACE_EVENT_LIMIT);
  expect(JSON.parse(lines.at(-1)!).type).toBe("tick");
  trace.clear();
  expect(trace.toJSONL()).toBe("");
  expect(trace.summary().attachmentId).toBeNull();
});
