import { expect, it } from "vitest";
import { PresentationWatchdog, presentationNudgeTarget } from "./presentationWatchdog";

it("detects R6 buffered frozen time/frames without a waiting event and bounds recovery", () => {
  const watchdog = new PresentationWatchdog();
  const actions = [];
  for (let now = 0; now <= 30_000; now += 1_000) {
    const action = watchdog.sample({ now, eligible: true, time: .1, frames: 2 });
    if (action !== "none") actions.push(action);
  }
  expect(actions).toEqual(["nudge", "reattach", "give-up"]);
});
it("pause/seek/buffer-gate/terminal exclusions and timer suspension do not accumulate a false stall", () => {
  const watchdog = new PresentationWatchdog();
  for (let now = 0; now < 10_000; now += 1_000) expect(watchdog.sample({ now, eligible: false, time: 0, frames: 2 })).toBe("none");
  expect(watchdog.sample({ now: 100_000, eligible: true, time: .1, frames: 2 })).toBe("none");
  expect(watchdog.sample({ now: 200_000, eligible: true, time: .1, frames: 2 })).toBe("none");
});
it("a nudge in time alone does not reset the allowance; 30 seconds of real progress does", () => {
  const watchdog = new PresentationWatchdog();
  for (let now = 0; now <= 6_000; now += 1_000) watchdog.sample({ now, eligible: true, time: .1, frames: 2 });
  expect(watchdog.sample({ now: 7_000, eligible: true, time: .2, frames: 2 })).toBe("none");
  for (let now = 8_000; now <= 38_000; now += 1_000) watchdog.sample({ now, eligible: true, time: now / 1_000, frames: now / 30 });
  let action = "none";
  for (let now = 39_000; now <= 44_000; now += 1_000) action = watchdog.sample({ now, eligible: true, time: 38, frames: 38_000 / 30 });
  expect(action).toBe("nudge");
});
it("never nudges outside the current buffered interval", () => {
  const ranges = { length: 1, start: () => .05, end: () => 8 };
  expect(presentationNudgeTarget(.1, ranges)).toBe(.2);
  expect(presentationNudgeTarget(7.9, ranges)).toBeNull();
  expect(presentationNudgeTarget(0, ranges)).toBeNull();
});

it("allows direct sources to use a shorter freeze threshold without changing HLS defaults", () => {
  const direct = new PresentationWatchdog({ stallMs: 2000 });
  const hls = new PresentationWatchdog();
  direct.sample({ now: 0, eligible: true, time: 34.68, frames: 116 });
  hls.sample({ now: 0, eligible: true, time: 34.68, frames: 116 });
  expect(direct.sample({ now: 2000, eligible: true, time: 34.68, frames: 116 })).toBe("nudge");
  expect(hls.sample({ now: 2000, eligible: true, time: 34.68, frames: 116 })).toBe("none");
});
