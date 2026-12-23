import { describe, expect, it } from "vitest";
import { watchPlaybackHref } from "./watchPlaybackHref";
import { boundedPlaybackPosition, computeGuestPlaybackRate, deferGuestCorrection, expectedRoomPosition, GuestCorrectionWindow, GuestHostBufferGrace, guestPlaybackHeld, guestResumePhase, GuestSeekIntent, GuestStartupGate, needsRoomCorrection, planGuestTranscodeCorrection, resumeGuestPlayback } from "./watchRoom";
import type { WatchRoomState } from "../types";

const base: WatchRoomState = {
  type: "state",
  position: 100,
  duration: 1_400,
  playing: true,
  buffering: false,
  playback_rate: 1,
  server_time: 1_000,
};

describe("host seek intent across buffering and episode boundaries", () => {
  it("retains a 210s seek first announced while buffering, applies it once, then reuses the source", () => {
    const intent = new GuestSeekIntent();
    const old = { ...base, position: 9, duration: 240 };
    expect(intent.observe(old, 1_000)).toBeNull();
    const buffering = { ...old, position: 210, buffering: true, server_time: 1_001 };
    const revision = intent.observe(buffering, 1_001);
    expect(revision).not.toBeNull();
    expect(intent.observe({ ...buffering, server_time: 1_003 }, 1_003)).toBe(revision);
    const resumed = { ...buffering, buffering: false, server_time: 1_004 };
    expect(intent.observe(resumed, 1_004)).toBe(revision);
    expect(planGuestTranscodeCorrection({ current: 3, target: 210, buffered: [[0, 10]],
      hostJump: revision !== null, force: false })).toEqual({ kind: "rebuild" });
    intent.acknowledge(revision);
    expect(intent.observe({ ...resumed, position: 212, server_time: 1_006 }, 1_006)).toBeNull();
    // Later drift after attachment must use R11 same-source catch-up, not a
    // second explicit seek. This preserves the fix for the R10 moving target.
    expect(planGuestTranscodeCorrection({ current: 1, target: 10, buffered: [[0, 8]],
      hostJump: false, force: false })).toEqual({ kind: "seek", position: 5 });
  });

  it("keeps a paused seek until resumed and does not consume it on a canceled attachment", () => {
    const intent = new GuestSeekIntent();
    intent.observe(base, 1_000);
    const paused = { ...base, position: 210, playing: false, server_time: 1_001 };
    const revision = intent.observe(paused, 1_001);
    intent.acknowledge(null); // no successful correction
    expect(intent.observe({ ...paused, server_time: 1_010 }, 1_010)).toBe(revision);
    expect(intent.observe({ ...paused, playing: true, server_time: 1_011 }, 1_011)).toBe(revision);
  });

  it("does not let a stale completion clear a newer seek or a new episode's intent", () => {
    const intent = new GuestSeekIntent();
    intent.observe(base, 1_000);
    const first = intent.observe({ ...base, position: 210 }, 1_000);
    const second = intent.observe({ ...base, position: 60 }, 1_000);
    intent.acknowledge(first);
    expect(intent.observe({ ...base, position: 61, server_time: 1_001 }, 1_001)).toBe(second);
    intent.reset();
    expect(intent.observe({ ...base, position: 0, duration: 900 }, 1_000)).toBeNull();
    const next = intent.observe({ ...base, position: 30, duration: 900 }, 1_000);
    intent.acknowledge(second);
    expect(intent.observe({ ...base, position: 30, duration: 900 }, 1_000)).toBe(next);
  });

  it("caps room extrapolation at EOF and transcode requests within the current media", () => {
    expect(expectedRoomPosition({ ...base, position: 239, duration: 240 }, 1_010)).toBe(240);
    expect(boundedPlaybackPosition(240.63, 240, 1)).toBe(239);
    // EP4 has 900s: the R11 request was not outside EP4's duration. Its stale
    // EP3 position requires a state reset, not clamping against EP3's length.
    expect(boundedPlaybackPosition(240.63, 900, 1)).toBe(240.63);
    expect(boundedPlaybackPosition(100, 0.5, 1)).toBe(0);
    expect(boundedPlaybackPosition(-5, 240, 1)).toBe(0);
    expect(boundedPlaybackPosition(Number.NaN, 240, 1)).toBe(0);
    expect(boundedPlaybackPosition(15, 0, 1)).toBe(15);
  });
});

it("holds room join and subsequent host states until one startup pipeline has attached", () => {
  const gate = new GuestStartupGate();
  const starts: string[] = [];
  const receive = (state: WatchRoomState) => {
    if (!gate.defer(state)) starts.push("room-correction");
  };
  receive(base); // force room join before metadata: no default-profile start
  receive({ ...base, position: 110 });
  expect(starts).toEqual([]);
  starts.push("configured-startup");
  expect(gate.release()?.position).toBe(110);
  expect(gate.release()).toBeNull(); // metadata/attach completion is idempotent
  receive({ ...base, position: 210 }); // subsequent seek/rejoin still corrects
  expect(starts).toEqual(["configured-startup", "room-correction"]);
  gate.reset(); // another episode must not reuse old readiness/state
  expect(gate.defer({ ...base, playing: false })).toBe(true);
  expect(gate.release()?.playing).toBe(false);
});

describe("watch room synchronization", () => {
  it("advances a playing host position by elapsed time", () => {
    expect(expectedRoomPosition(base, 1_002.5)).toBeCloseTo(102.5);
  });

  it("does not advance while the host is buffering or paused", () => {
    expect(expectedRoomPosition({ ...base, buffering: true }, 1_020)).toBe(100);
    expect(expectedRoomPosition({ ...base, playing: false }, 1_020)).toBe(100);
  });

  it("uses the supplied hard-correction threshold", () => {
    expect(needsRoomCorrection(100.5, base, 1_001, 2.5)).toBe(false);
    expect(needsRoomCorrection(96, base, 1_001, 2.5)).toBe(true);
  });
});

it("host heartbeats do not reapply an 8s recovery gate to a playing guest with 4s buffered", () => {
  const video = { paused: false, seeking: false };
  let gates = 0;
  const schedule = () => { gates++; video.paused = true; };
  for (let heartbeat = 0; heartbeat < 15; heartbeat++) resumeGuestPlayback(video, false, schedule, () => undefined);
  expect(gates).toBe(0);
  expect(video.paused).toBe(false);
  video.paused = true;
  resumeGuestPlayback(video, false, schedule, () => undefined);
  expect(gates).toBe(1);
  resumeGuestPlayback(video, true, schedule, () => undefined);
  expect(gates).toBe(1);
  video.seeking = true;
  resumeGuestPlayback(video, false, schedule, () => undefined);
  expect(gates).toBe(1);
});

it("holds a buffering guest session across ordinary heartbeats instead of repeatedly rebuilding", () => {
  let previous = { ...base, position: 210 };
  for (let second = 1; second < 15; second++) {
    const state = { ...base, position: 210 + second, server_time: 1_000 + second };
    expect(deferGuestCorrection({ state, previous, pendingGate: true, force: false, gateWaitMs: second * 1_000, nowSeconds: state.server_time })).toBe(true);
    previous = state;
  }
});
it("does not defer a host jump, rejoin, pause, expired gate or a playing guest", () => {
  const input = { state: base, previous: base, pendingGate: true, force: false, gateWaitMs: 1_000, nowSeconds: 1_000 };
  for (const change of [{ state: { ...base, position: 210 } }, { force: true }, { state: { ...base, playing: false } }, { state: { ...base, buffering: true } }, { gateWaitMs: 15_000 }, { pendingGate: false }]) {
    expect(deferGuestCorrection({ ...input, ...change })).toBe(false);
  }
});


it("does not repeat a correction when the gate clears before frames and time advance", () => {
  const window = new GuestCorrectionWindow();
  window.begin(base, 1_000_000, 100, 20);
  const sample = { now: 1_002_000, time: 100, frames: 20, paused: false, seeking: false, force: false };
  expect(window.defer({ ...base, position: 102, server_time: 1_002 }, sample)).toBe(true);
  expect(window.defer(base, { ...sample, time: 101.2 })).toBe(true); // seek alone is not progress
  expect(window.defer(base, { ...sample, time: 101.2, frames: 40, paused: true })).toBe(true);
  expect(window.defer(base, { ...sample, time: 101.2, frames: 40 })).toBe(false);
});

it("bounds the correction wait and lets real host changes or reconnect supersede it", () => {
  for (const change of ["timeout", "jump", "force", "pause", "buffering", "reset"]) {
    const window = new GuestCorrectionWindow();
    window.begin(base, 1_000_000, 100, 20);
    if (change === "reset") window.reset();
    const state = { ...base, position: change === "jump" ? 210 : 100,
      playing: change !== "pause", buffering: change === "buffering" };
    expect(window.defer(state, { now: change === "timeout" ? 1_015_000 : 1_001_000,
      time: 100, frames: 20, paused: true, seeking: false, force: change === "force" })).toBe(false);
  }
});

describe("catch-up on a growing transcode source", () => {
  const input = { current: 1.2, target: 10.6, buffered: [[0, 8.021]] as Array<[number, number]>, hostJump: false, force: false };

  it("keeps the R10 source after real progress and catches a moving host using downloaded media", () => {
    // R10: sourceStart=142, stale server frontier=2, buffer=8.021,
    // host=152.6. Rebuilding here discarded all eight downloaded seconds.
    const first = planGuestTranscodeCorrection(input);
    expect(first.kind).toBe("seek");
    if (first.kind !== "seek") throw new Error("expected buffered catch-up");
    expect(first.position).toBeCloseTo(5.021);
    const window = new GuestCorrectionWindow();
    const host = { ...base, position: 152.6 };
    window.begin(host, 1_000_000, 142 + first.position, 40);
    expect(window.defer(host, { now: 1_000_400, time: 142 + first.position,
      frames: 40, paused: false, seeking: false, force: false })).toBe(true);
    expect(window.defer(host, { now: 1_002_000, time: 144 + first.position,
      frames: 88, paused: false, seeking: false, force: false })).toBe(false);
    // New fragments arrive on the same source while both participants play.
    const second = planGuestTranscodeCorrection({ ...input, current: first.position + 2,
      target: 12.6, buffered: [[0, 12.021]] });
    expect(second.kind).toBe("seek");
    if (second.kind !== "seek") throw new Error("expected second buffered catch-up");
    expect(12.6 - second.position).toBeLessThan(5);
    expect(12.021 - second.position).toBeGreaterThanOrEqual(3);
  });

  it("continues loading without another source start when no useful buffered jump is available", () => {
    expect(planGuestTranscodeCorrection({ ...input, buffered: [] })).toEqual({ kind: "continue" });
    expect(planGuestTranscodeCorrection({ ...input, buffered: [[0, 4.021]] })).toEqual({ kind: "continue" });
    // A disjoint future range must not be mistaken for continuous playable data.
    expect(planGuestTranscodeCorrection({ ...input, buffered: [[0, 4], [8, 10]] })).toEqual({ kind: "continue" });
  });

  it("uses an already buffered host target even for a force sync or explicit host seek", () => {
    expect(planGuestTranscodeCorrection({ ...input, target: 4, hostJump: true, force: true }))
      .toEqual({ kind: "seek", position: 4 });
  });

  it("allows real jumps, recovery and targets preceding the current source to replace it", () => {
    for (const change of [{ hostJump: true }, { force: true }, { target: -60 }, { current: 20, target: 15 }]) {
      expect(planGuestTranscodeCorrection({ ...input, ...change })).toEqual({ kind: "rebuild" });
    }
  });

  it("does not jump across an unbuffered gap when following an ordinary moving target", () => {
    expect(planGuestTranscodeCorrection({ ...input, current: 1, target: 30, buffered: [[0, 8], [20, 25]] }))
      .toEqual({ kind: "seek", position: 5 });
  });
});

it("bounds the host buffering grace without extending it on every heartbeat", () => {
  const grace = new GuestHostBufferGrace();
  const buffering = { ...base, playing: false, buffering: true };
  const sample = { now: 10_000, paused: false, ahead: 4, drift: -0.4, force: false };
  expect(grace.hold(buffering, base, sample)).toBe(true);
  expect(grace.hold(buffering, buffering, { ...sample, now: 10_800 })).toBe(true);
  expect(grace.hold(buffering, buffering, { ...sample, now: 11_200 })).toBe(false);
  expect(grace.hold(base, buffering, { ...sample, now: 11_300 })).toBe(false);
  expect(grace.hold(buffering, base, { ...sample, now: 12_000, ahead: 0.5 })).toBe(false);
  expect(grace.hold(buffering, base, { ...sample, now: 12_000, force: true })).toBe(false);
  expect(grace.hold(buffering, base, { ...sample, now: 12_000 })).toBe(true);
  expect(grace.hold({ ...base, playing: false }, buffering, { ...sample, now: 12_100 })).toBe(false);
});

describe("smooth guest rate convergence and non-starvation resume phase", () => {
  it("keeps exact host rate inside deadzone and large drifts, and smoothly clamps moderate drift", () => {
    expect(computeGuestPlaybackRate(1, 0.08)).toBe(1);
    expect(computeGuestPlaybackRate(1.5, -0.11)).toBe(1.5);
    expect(computeGuestPlaybackRate(1, 1.0)).toBeCloseTo(1.05);
    expect(computeGuestPlaybackRate(1, 4.0)).toBeCloseTo(1.1);
    expect(computeGuestPlaybackRate(1, -4.0)).toBeCloseTo(0.92);
    expect(computeGuestPlaybackRate(1.25, 2.0)).toBeCloseTo(1.375);
    expect(computeGuestPlaybackRate(1, 6.0)).toBe(1);
    expect(computeGuestPlaybackRate(1, Number.NaN)).toBe(1);
  });

  it("resumes immediately when paused for host with healthy buffer instead of an 8s recovery gate", () => {
    expect(guestResumePhase({ started: false, ahead: 5, locallyStarved: false })).toBe("first-play");
    expect(guestResumePhase({ started: true, ahead: 3.5, locallyStarved: false })).toBe("resume");
    expect(guestResumePhase({ started: true, ahead: 1.0, locallyStarved: false })).toBe("recover");
    expect(guestResumePhase({ started: true, ahead: 5.0, locallyStarved: true })).toBe("recover");
  });

  it("carries optional watch-room id in playback hrefs for TV and SP", () => {
    expect(watchPlaybackHref(12, 1, 0)).toBe("/watch?bangumi_id=12&episode=1&file=0&autoplay=1");
    expect(watchPlaybackHref(12, 1, 0, "tv", "rm_123")).toBe("/watch?bangumi_id=12&episode=1&file=0&autoplay=1&room=rm_123");
    expect(watchPlaybackHref(12, 2, 1, "sp", "rm_123")).toBe("/watch?bangumi_id=12&episode=2&file=1&kind=sp&autoplay=1&room=rm_123");
  });
});

it.each([null, "host", "guest"] as const)("checks room playback authority for role %s", role => {
  expect(guestPlaybackHeld(role, null)).toBe(role === "guest");
  expect(guestPlaybackHeld(role, { ...base, playing: false })).toBe(role === "guest");
  expect(guestPlaybackHeld(role, { ...base, buffering: true })).toBe(role === "guest");
  expect(guestPlaybackHeld(role, base)).toBe(false);
});
