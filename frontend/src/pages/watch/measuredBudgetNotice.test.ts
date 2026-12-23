import { expect, it } from "vitest";
import { MeasuredBudgetNotice } from "./measuredBudgetNotice";
import type { FragmentTransfer } from "../../lib/mediaTransfer";

function input(now = 7000, patch: Partial<{ source: string; rate: number; now: number; ahead: number; budgetKbps: number | null; sample: FragmentTransfer | null }> = {}) {
  return { source: "blob:one", rate: 1, now, ahead: 0.5, budgetKbps: 600,
    sample: { source: "blob:one", rate: 1, at: now, id: String(now), bytes: 64000,
      downloadSeconds: 4, mediaSeconds: 2, waitSeconds: 0 }, ...patch };
}

it("warns on a substantial severe completed supply deficit with little buffer", () => {
  expect(new MeasuredBudgetNotice(1200, 100).observe(input())).toBe(true);
});

it("requires two distinct proofs across6s for ordinary pressure", () => {
  const notice = new MeasuredBudgetNotice(1200, 100);
  expect(notice.observe(input(7000, { budgetKbps: 1000 }))).toBe(false);
  expect(notice.observe(input(13000, { budgetKbps: 1000, sample: input(7000).sample }))).toBe(false);
  expect(notice.observe(input(13000, { budgetKbps: 1000 }))).toBe(true);
});

it.each([
  { label: "ample buffer", patch: { ahead: 20 } },
  { label: "invalid buffer", patch: { ahead: Number.NaN } },
  { label: "no completed payload", patch: { sample: null } },
  { label: "no measured budget", patch: { budgetKbps: null } },
  { label: "sustainable budget", patch: { budgetKbps: 1200 } },
  { label: "stale callback", patch: { now: 9000 } },
  { label: "other source", patch: { source: "blob:two" } },
  { label: "other rate", patch: { rate: 2 } },
])("does not invent a warning for $label", ({ patch }) => {
  expect(new MeasuredBudgetNotice(1200, 100).observe(input(7000, patch))).toBe(false);
});

it("bounds weak evidence to its current10s window", () => {
  const notice = new MeasuredBudgetNotice(1200, 100);
  notice.observe(input(7000, { budgetKbps: 1000 }));
  expect(notice.observe(input(18000, { budgetKbps: 1000 }))).toBe(false);
});

it("scales buffer reserve and payload demand at the actual playback rate", () => {
  expect(new MeasuredBudgetNotice(1200, 100).observe(input(7000, { ahead: 3 }))).toBe(false);
  const next = input(7000, { ahead: 3, rate: 2 }); next.sample!.rate = 2;
  expect(new MeasuredBudgetNotice(1200, 100).observe(next)).toBe(true);
});

it("dismisses this episode of pressure, then allows a new warning after real recovery", () => {
  const notice = new MeasuredBudgetNotice(1200, 100);
  expect(notice.observe(input())).toBe(true); notice.dismiss();
  expect(notice.observe(input(8000))).toBe(false);
  expect(notice.observe(input(9000, { sample: null, budgetKbps: null, ahead: 5 }))).toBe(false);
  expect(notice.observe(input(10000))).toBe(false); //Buffer alone does not prove a new network episode.
  expect(notice.observe(input(11000, { budgetKbps: 2000, ahead: 5 }))).toBe(false);
  expect(notice.observe(input(18000))).toBe(true);
});

it("does not retain a warning across seek, source or playback-rate epochs", () => {
  const notice = new MeasuredBudgetNotice(1200, 100);
  expect(notice.observe(input())).toBe(true); notice.reset(9000);
  expect(notice.observe(input(10000, { sample: input(8000).sample }))).toBe(false);
  expect(notice.observe(input(11000))).toBe(true);
  expect(notice.observe(input(12000, { source: "blob:two", sample: null }))).toBe(false);
  const changed = input(13000, { source: "blob:two" }); changed.sample!.source = "blob:two";
  expect(notice.observe(changed)).toBe(true);
  expect(notice.observe(input(14000, { source: "blob:two", rate: 2, sample: null }))).toBe(false);
});

it("separates HD shortfall selected, presented and minimum-unsustainable states", () => {
  const selected = new MeasuredBudgetNotice(500, 100, 1200);
  // The low-def admission state is visible immediately, even with HD reserve.
  expect(selected.observe({ ...input(7000, { budgetKbps: 700 }), selectedHeight: 480, presentedHeight: 720 })).toBe(true);
  expect(selected.currentKind).toBe("hd-shortfall-selected");
  expect(selected.observe({ ...input(13000, { budgetKbps: 700, ahead: 6 }), selectedHeight: 480, presentedHeight: 720 })).toBe(true);
  expect(selected.currentKind).toBe("hd-shortfall-selected");
  const presented = new MeasuredBudgetNotice(500, 100, 1200);
  presented.observe({ ...input(7000, { budgetKbps: 700 }), selectedHeight: 480, presentedHeight: 720 });
  presented.observe({ ...input(13000, { budgetKbps: 700, ahead: 6 }), selectedHeight: 480, presentedHeight: 480 });
  expect(presented.currentKind).toBe("hd-shortfall-presented");
  const below = new MeasuredBudgetNotice(500, 100, 1200);
  below.observe({ ...input(7000, { budgetKbps: 400 }), selectedHeight: 480, presentedHeight: 480 });
  below.observe({ ...input(13000, { budgetKbps: 400 }), selectedHeight: 480, presentedHeight: 480 });
  expect(below.currentKind).toBe("minimum-unsustainable");
});

it("never reports an HD shortfall when the selected and presented heights are HD", () => {
  const notice = new MeasuredBudgetNotice(500, 100, 1200);
  expect(notice.observe({ ...input(7000, { budgetKbps: 700 }), selectedHeight: 1080, presentedHeight: 1080 })).toBe(false);
  expect(notice.currentKind).toBeNull();
});

it("allows the completed two-second fragment's container padding without depending on callback order", () => {
  expect(new MeasuredBudgetNotice(1200, 100).observe(input(7000, { ahead: 2.023333 }))).toBe(true);
  expect(new MeasuredBudgetNotice(1200, 100).observe(input(7000, { ahead: 2.5001 }))).toBe(false);
});
