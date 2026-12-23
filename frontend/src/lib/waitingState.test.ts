import { expect, it } from "vitest";
import { deferInternalSeekWaiting, ignoreTransientWaiting } from "./waitingState";
it("ignores only already-playing streams with current future data", () => {
  const healthy = { hasPlayed: true, paused: false, seeking: false, readyState: 3, ahead: 6.206 };
  expect(ignoreTransientWaiting(healthy)).toBe(true);
  for (const change of [{ hasPlayed: false }, { paused: true }, { seeking: true }, { readyState: 2 }, { ahead: .4 }]) {
    expect(ignoreTransientWaiting({ ...healthy, ...change })).toBe(false);
  }
});

it("lets a buffered HLS seek finish without exempting user seek or empty buffer", () => {
  const internal = { hlsAttached: true, mediaSeeking: true, controlledSeeking: false, paused: false, ahead: 5.852 };
  expect(deferInternalSeekWaiting(internal)).toBe(true);
  for (const change of [{ hlsAttached: false }, { mediaSeeking: false }, { controlledSeeking: true }, { paused: true }, { ahead: .4 }]) {
    expect(deferInternalSeekWaiting({ ...internal, ...change })).toBe(false);
  }
});
