import { describe, expect, it } from "vitest";
import { PlayerTimeline, SourceActionPosition, absolutePlaybackPosition, playbackDuration } from "./playerTimeline";

describe("whole-content duration", () => {
  it.each([
    [1421.013333, 2.002, true, 1421.013333],
    [1421.013333, 846, true, 1421.013333],
    [0, 2.002, true, 0],
    [NaN, Infinity, true, 0],
    [-1, 2.002, false, 2.002],
    [0, Infinity, false, 0],
    [0, NaN, false, 0],
  ])("resolves known=%s native=%s hls=%s as %s", (known, native, isHls, expected) => {
    expect(playbackDuration(known, native, isHls)).toBe(expected);
  });
});

describe("player timeline presentation", () => {
  it("publishes precise source-relative time only to timeline subscribers", () => {
    const timeline = new PlayerTimeline();
    const displayed: number[] = [];
    const unsubscribe = timeline.subscribe(() => displayed.push(timeline.getSnapshot().position));
    timeline.update(123.456, 1400);
    timeline.update(123.456, 1400);
    timeline.update(123.712, 1400);
    expect(displayed).toEqual([123.456, 123.712]);
    unsubscribe();
    for (let index = 0; index < 1000; index++) timeline.update(124 + index / 4, 1400);
    expect(displayed).toHaveLength(2);
    expect(timeline.getSnapshot()).toEqual({ position: 373.75, duration: 1400 });
  });
  it("actions use the live absolute media time instead of the last rendered clock", () => {
    expect(absolutePlaybackPosition({ currentTime: 3.75 }, 120, 122)).toBe(123.75);
    expect(absolutePlaybackPosition(null, 120, 122)).toBe(122);
    expect(absolutePlaybackPosition({ currentTime: Number.NaN }, 120, 122)).toBe(122);
  });
  it("preparing a new source retains the requested position rather than combining the old media clock with its new origin", () => {
    expect(absolutePlaybackPosition({ currentTime: 30 }, 200, 200, false)).toBe(200);
  });
  it("publishes duration changes and resets the outgoing media position", () => {
    const timeline = new PlayerTimeline();
    timeline.update(900, 1400);
    timeline.update(0, 0);
    expect(timeline.getSnapshot()).toEqual({ position: 0, duration: 0 });
  });
});


describe("source transition action position", () => {
  it("keeps the pending absolute resume position when HLS switches to an unloaded direct source before React synchronizes loading", () => {
    const clock = new SourceActionPosition();
    clock.begin(400);
    // Direct source has reset currentTime and origin, but loadedmetadata has
    // not yet applied resumeAt=400 and the old ready/loading flag is stale.
    expect(clock.read({ currentTime: 0 }, 0, 400, true)).toBe(400);
    clock.applied();
    expect(clock.read({ currentTime: 400 }, 0, 400, true)).toBe(400);
    expect(clock.read({ currentTime: 401.25 }, 0, 400, true)).toBe(401.25);
  });
  it("preserves a pending reset to zero and replaces a superseded transition", () => {
    const clock = new SourceActionPosition();
    clock.begin(400);
    clock.begin(0);
    expect(clock.read({ currentTime: 400 }, 0, 400, true)).toBe(0);
    clock.begin(125);
    expect(clock.read({ currentTime: 0 }, 0, 400, true)).toBe(125);
    clock.applied();
    expect(clock.read({ currentTime: 130 }, 0, 125, true)).toBe(130);
  });
});


it("retains the last confirmed playback position through decoder resets and replaces it on explicit seek", () => {
  const clock = new SourceActionPosition();
  clock.begin(606.613642);
  clock.confirm(607);
  clock.applied();
  expect(clock.recovery(0)).toBe(607);
  clock.begin(300);
  expect(clock.recovery(0)).toBe(300);
  clock.confirm(300.1);
  clock.applied();
  expect(clock.recovery(0)).toBe(300.1);
  clock.begin(0);
  clock.applied();
  expect(clock.recovery(607)).toBe(0);
  // A new media identity cannot reuse the outgoing episode's confirmation.
  const next = new SourceActionPosition();
  next.begin(0);
  expect(next.recovery(607)).toBe(0);
  expect(clock.recovery(0)).toBe(0);
});
