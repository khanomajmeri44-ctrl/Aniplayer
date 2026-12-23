import { expect, it, vi } from "vitest";
import { AdaptivePressure } from "./adaptivePressure";
import { StallWindow } from "./playbackPolicy";

const input = (at: number, id: string, extra = {}) => ({ source: "A", rate: 1, at,
  sample: { id, at, source: "A", rate: 1 }, pressure: true, stalls: 0, ...extra });

it("one slow fragment cannot be counted again by a timer", () => {
  const gate = new AdaptivePressure();
  const first = input(1000, "one");
  expect(gate.allow(first)).toBe(false);
  expect(gate.allow({ ...first, at: 8000 })).toBe(false);
});

it("requires sustained pressure and two distinct recent transfers", () => {
  const gate = new AdaptivePressure();
  expect(gate.allow(input(1000, "one"))).toBe(false);
  expect(gate.allow(input(3000, "two"))).toBe(false);
  expect(gate.allow(input(8000, "three"))).toBe(true);
});

it("source or rate changes cannot inherit pressure or old samples", () => {
  const gate = new AdaptivePressure();
  gate.allow(input(1000, "one"));
  gate.allow(input(3000, "two"));
  expect(gate.allow(input(8000, "three", { source: "B" }))).toBe(false);
  expect(gate.allow(input(16000, "four", { source: "B", rate: 2 }))).toBe(false);
});

it("stale evidence and a resolved buffer do not trigger a later downgrade", () => {
  const gate = new AdaptivePressure();
  const one = input(1000, "one");
  gate.allow(one);
  gate.allow(input(3000, "two"));
  expect(gate.allow({ ...one, at: 20000 })).toBe(false);
  gate.allow(input(21000, "three", { pressure: false }));
  expect(gate.allow(input(28000, "four"))).toBe(false);
});

it("two real current-source stalls allow bounded recovery without fabricated bandwidth", () => {
  const gate = new AdaptivePressure();
  expect(gate.allow({ ...input(1000, "unused"), sample: null, stalls: 2 })).toBe(true);
});

it("stall evidence belongs to the source and actual playback rate that produced it", () => {
  vi.useFakeTimers(); vi.setSystemTime(1000);
  try {
    const stalls = new StallWindow();
    stalls.record(Date.now(), "A", 1);
    stalls.record(Date.now(), "A", 1);
    expect(stalls.countFor("A", 1)).toBe(2);
    expect(stalls.countFor("B", 1)).toBe(0);
    expect(stalls.countFor("A", 2)).toBe(0);
    vi.advanceTimersByTime(30001);
    expect(stalls.countFor("A", 1)).toBe(0);
  } finally { vi.useRealTimers(); }
});
