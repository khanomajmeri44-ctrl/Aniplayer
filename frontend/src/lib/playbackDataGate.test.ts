import { afterEach, describe, expect, it, vi } from "vitest";
import { PlaybackDataGate } from "./playbackDataGate";

afterEach(() => vi.useRealTimers());
describe("secondary playback data", () => {
  it("does not compete with preparation and opens when frames advance", () => {
    vi.useFakeTimers();
    let loads = 0;
    const gate = new PlaybackDataGate(() => { loads++; });
    vi.advanceTimersByTime(1000);
    expect(loads).toBe(0);
    gate.prepared(true);
    expect(loads).toBe(0);
    gate.advanced();
    expect(loads).toBe(0);
    vi.advanceTimersByTime(1500);
    expect(loads).toBe(1);
    gate.advanced();
    vi.runAllTimers();
    expect(loads).toBe(1);
  });
  it("keeps excluded comments out of a slow autoplay startup even after preparation and the old fallback deadline", () => {
    vi.useFakeTimers();
    let loads = 0;
    const gate = new PlaybackDataGate(() => { loads++; });
    gate.prepared(true);
    vi.advanceTimersByTime(31_000);
    expect(loads).toBe(0);
    gate.advanced();
    vi.advanceTimersByTime(1000);
    gate.advanced(); // Subsequent frame notifications must not restart the grace period.
    vi.advanceTimersByTime(500);
    expect(loads).toBe(1);
  });

  it("allows explicit comment interest during a slow startup without waiting for playback", () => {
    vi.useFakeTimers();
    let loads = 0;
    const gate = new PlaybackDataGate(() => { loads++; });
    gate.prepared(true);
    gate.demand();
    expect(loads).toBe(1);
    gate.cancel(); vi.runAllTimers();
    expect(loads).toBe(1);
  });
  it("loads details when a paused source is prepared", () => {
    vi.useFakeTimers();
    let loads = 0;
    const gate = new PlaybackDataGate(() => { loads++; });
    gate.prepared(false);
    vi.advanceTimersByTime(350);
    expect(loads).toBe(1);
  });
  it("bounds detail waiting if playback never advances", () => {
    vi.useFakeTimers();
    let loads = 0;
    new PlaybackDataGate(() => { loads++; });
    vi.advanceTimersByTime(10_000);
    expect(loads).toBe(1);
  });
  it("user demand can load details before playback, but canceled episodes cannot load", () => {
    vi.useFakeTimers();
    let loads = 0;
    const first = new PlaybackDataGate(() => { loads++; });
    first.cancel();
    first.demand();
    const second = new PlaybackDataGate(() => { loads++; });
    second.demand();
    vi.runAllTimers();
    expect(loads).toBe(1);
  });
});
