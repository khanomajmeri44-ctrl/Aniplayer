import { expect, it } from "vitest";
import { hlsStartupPosition, preparedStartupMedia, SourcePlaybackProgress } from "./startupPlayback";

it.each([[110.565135, 0, 110.565135], [602, 600, 2], [75, 74, 1], [0, 0, 0], [10, 20, 0], [NaN, 0, 0], [110, NaN, 0]])(
  'chooses the HLS segment at the actual source-relative resume %s/%s', (position, sourceStart, expected) => {
    expect(hlsStartupPosition(position, sourceStart)).toBe(expected);
  });

it("does not count a paused first frame, play request or seek as playback", () => {
  const playback = new SourcePlaybackProgress();
  expect(playback.frame(0, true, false)).toBe(false);
  expect(playback.frame(0, false, false)).toBe(false);
  expect(playback.frame(0, false, false)).toBe(false);
  expect(playback.started).toBe(false);
  expect(playback.frame(.04, false, false)).toBe(true);
  expect(playback.frame(.08, false, false)).toBe(false);
  playback.reset();
  expect(playback.started).toBe(false);
  expect(playback.frame(80, false, true)).toBe(false);
  expect(playback.frame(80, false, false)).toBe(false);
  expect(playback.frame(80.04, false, false)).toBe(true);
});

it("requires uninterrupted observed media advancement for a thirty-second run", () => {
  const playback = new SourcePlaybackProgress();
  for (let i = 0; i <= 30; i++) playback.frame(i, false, false, i * 1000);
  expect(playback.continuousMs).toBe(30_000);
  playback.frame(31, true, false, 31_000);
  expect(playback.continuousMs).toBe(0);
  playback.frame(31, false, false, 32_000);
  playback.frame(31.04, false, false, 32_040);
  expect(playback.continuousMs).toBe(40);
  playback.frame(400, false, true, 32_050);
  expect(playback.continuousMs).toBe(0);
});

it("does not count a frozen picture or an unobserved gap as continuous playback", () => {
  const playback = new SourcePlaybackProgress();
  playback.frame(60, false, false, 0);
  playback.frame(60.04, false, false, 40);
  playback.frame(60.04, false, false, 50);
  expect(playback.continuousMs).toBe(0);
  playback.frame(60.08, false, false, 90);
  playback.frame(61, false, false, 5000);
  expect(playback.continuousMs).toBe(0);
  playback.reset();
  expect(playback.continuousMs).toBe(0);
});

it("waits for the existing startup buffer without confusing the frontier with EOF", () => {
  // 首播门槛已从 3s 收紧到 2s（prebufferGate normalStart，含 50ms 容差）。
  const status = { ready: true, transcoded_until: 1, source: { start_time: 0, duration: 900 } };
  expect(preparedStartupMedia(status, 0, false)).toBe(false);
  expect(preparedStartupMedia({ ...status, transcoded_until: 2 }, 0, false)).toBe(true);
  expect(preparedStartupMedia({ ...status, transcoded_until: 2 }, 0, true)).toBe(false);
  expect(preparedStartupMedia({ ...status, transcoded_until: 6 }, 0, true)).toBe(true);
  expect(preparedStartupMedia({ ...status, ready: false, transcoded_until: 6 }, 0, false)).toBe(false);
});

it("accounts for a nonzero resume offset and an actual short tail", () => {
  const status = { ready: true, transcoded_until: 603, source: { start_time: 600, duration: 900 } };
  expect(preparedStartupMedia(status, 602, false)).toBe(false);
  expect(preparedStartupMedia({ ...status, transcoded_until: 604 }, 602, false)).toBe(true);
  expect(preparedStartupMedia({ ready: true, transcoded_until: 900, source: { start_time: 898, duration: 900 } }, 898, false)).toBe(true);
  expect(preparedStartupMedia({ ready: true, transcoded_until: 900, source: { start_time: 898, duration: 900 } }, 910, false)).toBe(true);
  expect(preparedStartupMedia({ ready: true }, 0, false)).toBe(true);
});

it('admits a fully encoded final tail shorter than the source declaration without relaxing a growing stream', () => {
  const final = { status: 'ready', ready: true, transcoded_until: 1419.92, source: { start_time: 1416, duration: 1420.44 } };
  expect(preparedStartupMedia(final, 1419.9, false)).toBe(true);
  expect(preparedStartupMedia({ ...final, status: 'running' }, 1419.9, false)).toBe(false);
  expect(preparedStartupMedia({ ...final, status: 'failed' }, 1419.9, false)).toBe(false);
  expect(preparedStartupMedia({ ...final, transcoded_until: 1418 }, 1419.9, false)).toBe(false);
});
