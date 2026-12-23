import { afterEach, expect, it, vi } from "vitest";
import { PlayerMetrics } from "./playerMetrics";

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

it("keeps request phases scoped to their playback session", () => {
  const metrics = new PlayerMetrics();
  metrics.recordRequestTimings("metadata", [{ headersMs: 40, bodyMs: 10, totalMs: 50, serverAppMs: 30, status: 200, outcome: "complete" }]);
  expect(metrics.summary().startupRequestTimings).toEqual([{ stage: "metadata", headersMs: 40, bodyMs: 10, totalMs: 50, serverAppMs: 30, status: 200, outcome: "complete" }]);
  metrics.beginSession("/watch?bangumi_id=77&episode=2");
  expect(metrics.summary().startupRequestTimings).toEqual([]);
});

it("includes route loading between the actual watch click and session mounting", () => {
  vi.useFakeTimers();
  vi.setSystemTime(1000);
  const metrics = new PlayerMetrics();
  metrics.record("navigation_start", 50, "/watch?bangumi_id=77&episode=1&file=0");
  vi.setSystemTime(1400);
  metrics.beginSession("/watch?bangumi_id=77&episode=1&file=0");
  vi.setSystemTime(1900);
  vi.spyOn(performance, "now").mockReturnValue(950);
  metrics.record("first_frame");
  expect(metrics.firstFrameMs()).toBe(900);
});

it("does not attribute an unrelated episode's click to the next session", () => {
  vi.useFakeTimers();
  vi.setSystemTime(1000);
  const metrics = new PlayerMetrics();
  metrics.record("navigation_start", 50, "/watch?bangumi_id=77&episode=1&file=0");
  vi.setSystemTime(1400);
  metrics.beginSession("/watch?bangumi_id=77&episode=2&file=0");
  metrics.record("first_frame");
  expect(metrics.clockSource).toBe("mount");
  expect(metrics.firstFrameMs()).toBe(0);
});

it("includes resolving an unknown season target after the click", () => {
  vi.useFakeTimers();
  vi.setSystemTime(1000);
  const metrics = new PlayerMetrics();
  const clickAt = Date.now();
  const monotonicAt = performance.now();
  vi.setSystemTime(1800);
  // Target is known only once the next season's episode request finishes.
  metrics.record("navigation_start", monotonicAt, "/watch?bangumi_id=88&episode=2", clickAt);
  metrics.beginSession("/watch?bangumi_id=88&episode=2");
  vi.spyOn(performance, "now").mockReturnValue(monotonicAt + 800);
  metrics.record("first_frame");
  expect(metrics.firstFrameMs()).toBe(800);
});

it("keeps first-frame latency stable when the wall clock jumps", () => {
  vi.useFakeTimers();
  vi.setSystemTime(1000);
  const clock = vi.spyOn(performance, "now").mockReturnValue(100);
  const metrics = new PlayerMetrics();
  metrics.beginSession("/watch?bangumi_id=77&episode=1");
  clock.mockReturnValue(120);
  vi.setSystemTime(50);
  metrics.record("first_frame");
  expect(metrics.firstFrameMs()).toBe(20);
});


it("publishes bounded seek measurements without treating play as a target frame", () => {
  const metrics = new PlayerMetrics();
  metrics.record("seek", 60, "buffered;resume=true");
  metrics.record("playing");
  expect(metrics.summary().seekEvents).toEqual([expect.objectContaining({ kind: "seek", value: 60 })]);
  metrics.record("seek_frame_advanced", 120, "buffered;target=60;position=60.04");
  expect(metrics.summary().seekEvents).toHaveLength(2);
  for (let i = 0; i < 20; i++) metrics.record("seek_cancelled", i);
  expect(metrics.summary().seekEvents).toHaveLength(12);
  metrics.beginSession("/watch?bangumi_id=1&episode=2");
  expect(metrics.summary().seekEvents).toEqual([]);
});

it("publishes ABR observation fields and resets them with the session", () => {
  const metrics = new PlayerMetrics();
  metrics.setAbrObservation({ decisionToRequestMs: 120, requestToPresentedMs: 800,
    decisionToPresentedMs: 920, switchCount: 2, effectiveBufferSeconds: 12.5, authorityMismatches: 1 });
  const summary = metrics.summary();
  expect(summary.abrDecisionToRequestMs).toBe(120);
  expect(summary.abrRequestToPresentedMs).toBe(800);
  expect(summary.abrTimeToTargetMs).toBe(920);
  expect(summary.abrSwitchCount).toBe(2);
  expect(summary.abrEffectiveBufferSeconds).toBe(12.5);
  expect(summary.abrAuthorityMismatches).toBe(1);
  expect(summary.abr).toMatchObject({ switchCount: 2 });
  metrics.beginSession("/watch?bangumi_id=1&episode=1");
  expect(metrics.summary().abr).toBeNull();
  expect(metrics.summary().abrTimeToTargetMs).toBeNull();
});

it("publishes bounded diagnostic seek stages separately from actual frame acceptance and resets them on episode change", () => {
  const metrics = new PlayerMetrics();
  for (let index = 0; index < 30; index++) metrics.record("seek_play_requested", index, "buffered;target=60");
  metrics.record("seek_frame_observed", 45, "buffered;target=60;position=60");
  expect(metrics.summary().seekStages).toHaveLength(20);
  expect(metrics.summary().seekEvents).toEqual([]);
  expect(metrics.firstFrameMs()).toBeNull();
  metrics.record("seek_frame_advanced", 80, "buffered;target=60;position=60.04");
  expect(metrics.summary().seekEvents).toHaveLength(1);
  metrics.beginSession("/watch?bangumi_id=77&episode=2");
  expect(metrics.summary().seekStages).toEqual([]);
});

it.each([["", "&kind=sp"], ["&kind=sp", "&kind=tv"]])("separates same-number TV/SP navigation from %s to %s", (source, target) => {
  vi.useFakeTimers();
  vi.setSystemTime(1000);
  const metrics = new PlayerMetrics();
  metrics.record("navigation_start", 50, "/watch?bangumi_id=4&episode=2" + source);
  vi.setSystemTime(1400);
  metrics.beginSession("/watch?bangumi_id=4&episode=2" + target);
  metrics.record("first_frame");
  expect(metrics.clockSource).toBe("mount");
  expect(metrics.firstFrameMs()).toBe(0);
});
