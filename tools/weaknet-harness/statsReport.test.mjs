import { test } from "node:test";
import assert from "node:assert/strict";
import { statsKinds, statsReport } from "./statsReport.mjs";

test("an interrupted 115/122 run keeps seven missing slots and never reports completion", () => {
  const planned = statsReport([], 20, statsKinds).missingSamples;
  const rows = planned.slice(0, 115).map((r) => ({ ...r, ok: true }));
  const report = statsReport(rows, 20, statsKinds);
  assert.equal(report.plannedCount, 122);
  assert.equal(report.missingSamples.length, 7);
  assert.equal(report.completeSuite, false);
  assert.equal(report.recordedCount, 115);
});
test("a successful subset is not a full suite; duplicates cannot replace missing samples", () => {
  const rows = [{ kind: "continuous-10min", profile: "1.5M", sample: 1, ok: true }];
  assert.equal(statsReport(rows, 20, ["continuous-10min"]).completedPlan, true);
  assert.equal(statsReport(rows, 20, ["continuous-10min"]).completeSuite, false);
  assert.equal(statsReport([...rows, ...rows], 20, ["continuous-10min"]).completedPlan, false);
});

test("the 0.8M recovery preflight plans exactly twenty slots without claiming the full suite", () => {
  const plan = statsReport([], 20, ["recovery"], { profileIds: ["0.8M"] });
  assert.equal(plan.plannedCount, 20);
  assert.equal(plan.missingSamples.length, 20);
  const complete = statsReport(plan.missingSamples.map((row) => ({ ...row, ok: true })), 20, ["recovery"], { profileIds: ["0.8M"] });
  assert.equal(complete.completedPlan, true);
  assert.equal(complete.completeSuite, false);
  assert.equal(complete.failedCount, 0);
});
