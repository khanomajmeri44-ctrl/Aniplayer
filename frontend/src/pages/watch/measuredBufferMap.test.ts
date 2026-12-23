import { expect, it } from "vitest";
import { BUFFER_BUDGET_ENABLED, bufferBudgetKbps } from "./measuredBufferMap";

it("maps the media buffer reservoir and cushion to the measured bitrate range", () => {
  expect(bufferBudgetKbps({ aheadMediaSeconds: 6, minKbps: 1000, maxKbps: 4000, constrained: false })).toBe(1000);
  expect(bufferBudgetKbps({ aheadMediaSeconds: 15, minKbps: 1000, maxKbps: 4000, constrained: false })).toBe(2500);
  expect(bufferBudgetKbps({ aheadMediaSeconds: 24, minKbps: 1000, maxKbps: 4000, constrained: false })).toBe(4000);
  expect(bufferBudgetKbps({ aheadMediaSeconds: 40, minKbps: 1000, maxKbps: 4000, constrained: false })).toBe(4000);
});

it("uses the constrained cushion and safe bounds", () => {
  expect(bufferBudgetKbps({ aheadMediaSeconds: 12, minKbps: 1000, maxKbps: 4000, constrained: true })).toBe(2500);
  expect(bufferBudgetKbps({ aheadMediaSeconds: 12, minKbps: 1000, maxKbps: 4000, constrained: false })).toBe(2000);
  expect(bufferBudgetKbps({ aheadMediaSeconds: 0, minKbps: 5000, maxKbps: 1000, constrained: false })).toBe(5000);
  expect(bufferBudgetKbps({ aheadMediaSeconds: 0, minKbps: Number.NaN, maxKbps: 1000, constrained: false })).toBe(0);
});

it("stays an explicit experiment until real traces decide", () => {
  expect(BUFFER_BUDGET_ENABLED).toBe(false);
});
