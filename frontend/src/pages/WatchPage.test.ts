import { playbackClientId } from "../lib/playerRuntime";
import { describe, expect, it } from "vitest";

import { installmentResumeTarget, mobileGesturePoint } from "./WatchPage";

describe("transcode playback leases", () => {
  it("creates a server-safe client id", () => {
    expect(playbackClientId()).toMatch(/^[A-Za-z0-9._:-]{8,128}$/);
  });

  it("creates a different identity for each new playback session", () => {
    expect(playbackClientId()).not.toBe(playbackClientId());
  });
});

describe("mobile player gestures", () => {
  const rect = { left: 0, top: 0, width: 390, height: 844 };

  it("keeps portrait pointer coordinates unchanged", () => {
    expect(mobileGesturePoint(300, 200, rect, false)).toEqual({
      x: 300,
      y: 200,
      width: 390,
      height: 844,
    });
  });

  it("maps a clockwise soft-landscape player back to its visual axes", () => {
    expect(mobileGesturePoint(300, 200, rect, true)).toEqual({
      x: 200,
      y: 90,
      width: 844,
      height: 390,
    });
  });

  it("uses the rotated long edge to distinguish brightness and volume halves", () => {
    const left = mobileGesturePoint(300, 120, rect, true);
    const right = mobileGesturePoint(300, 720, rect, true);
    expect(left.x).toBeLessThan(left.width / 2);
    expect(right.x).toBeGreaterThan(right.width / 2);
  });
});

describe("installment resume target", () => {
  const episodes = [
    { episode: 1, status: "complete" as const, name: "第一集", playable: true, file: 0 },
    { episode: 5, status: "complete" as const, name: "第五集", playable: true, file: 1 },
  ];

  it("recognizes historical SP map keys, including a changed file index", () => {
    const special = { ...episodes[0], kind: "sp" as const, file: 4 };
    const target = installmentResumeTarget([...episodes, special], {
      "12:1:0::sp": { bangumi_id: 12, episode: 1, file: 0, position: 80, duration: 200, updated_at: 10 },
    }, 12);
    expect(target).toEqual(special);
  });

  it("opens the most recently watched episode in the target installment", () => {
    const target = installmentResumeTarget(episodes, {
      "12:1:0": { bangumi_id: 12, episode: 1, file: 0, position: 30, duration: 1400, updated_at: 100 },
      "12:5:1": { bangumi_id: 12, episode: 5, file: 1, position: 520, duration: 1400, updated_at: 200 },
      "13:9:0": { bangumi_id: 13, episode: 9, file: 0, position: 10, duration: 1400, updated_at: 300 },
    }, 12);
    expect(target).toEqual(episodes[1]);
  });

  it("falls back to the first playable episode when the season has no history", () => {
    expect(installmentResumeTarget(episodes, {}, 12)).toEqual(episodes[0]);
  });
});
