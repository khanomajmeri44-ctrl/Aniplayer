import { expect, it } from "vitest";
import { MeasuredRiskEstimator } from "./measuredRisk";

it("uses the p25 of the latest five samples and caps it with the latest and EWMA", () => {
  const risk = new MeasuredRiskEstimator();
  for (const [id, kbps] of [["a", 1000], ["b", 2000], ["c", 3000], ["d", 4000], ["e", 5000]] as const) {
    risk.sample(id, kbps);
  }
  expect(risk.current(4500)).toBe(2000);
  expect(risk.current(1500)).toBe(1500);
  expect(risk.current(null)).toBe(2000);
});

it("deduplicates callbacks and bounds the window to five samples", () => {
  const risk = new MeasuredRiskEstimator();
  risk.sample("a", 1000);
  risk.sample("a", 900);
  expect(risk.size).toBe(1);
  for (const [id, kbps] of [["b", 2000], ["c", 3000], ["d", 4000], ["e", 5000], ["f", 6000]] as const) {
    risk.sample(id, kbps);
  }
  expect(risk.size).toBe(5);
  expect(risk.current(null)).toBe(3000); // p25 of [2000..6000] is3000; latest6000.
});

it("ignores invalid samples and resets on evidence boundaries", () => {
  const risk = new MeasuredRiskEstimator();
  risk.sample("", 1000); risk.sample("a", 0); risk.sample("b", Number.NaN);
  expect(risk.current(1000)).toBeNull();
  risk.sample("c", 2000);
  expect(risk.current(1800)).toBe(1800);
  risk.reset();
  expect(risk.current(1800)).toBeNull();
});
