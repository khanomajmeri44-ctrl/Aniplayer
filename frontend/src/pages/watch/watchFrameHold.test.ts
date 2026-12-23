import { expect, it } from "vitest";
import { acceptsReplacementFrame } from "./watchFrameHold";

const pending = { target: 50, beganAt: 100, waitsForSource: true, oldSource: "old" };
const frame = { time: 50.03, presentedAt: 101, ready: true, source: "new", seeking: false };

it("holds the picture through source changes until the destination picture is presented", () => {
  expect(acceptsReplacementFrame(pending, { ...frame, source: "old" })).toBe(false);
  expect(acceptsReplacementFrame(pending, { ...frame, time: 0 })).toBe(false);
  expect(acceptsReplacementFrame(pending, frame)).toBe(true);
});

it("ignores queued pictures and frames for an earlier seek", () => {
  const seek = { ...pending, waitsForSource: false, target: 80 };
  expect(acceptsReplacementFrame(seek, { ...frame, presentedAt: 99, time: 80 })).toBe(false);
  expect(acceptsReplacementFrame(seek, frame)).toBe(false);
  expect(acceptsReplacementFrame(seek, { ...frame, time: 80, seeking: true })).toBe(false);
  expect(acceptsReplacementFrame(seek, { ...frame, time: 80.07 })).toBe(true);
});
