// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import { GuestCorrectionWindow, GuestHostBufferGrace, GuestSeekIntent, GuestStartupGate } from "../../lib/watchRoom";
import type { WatchRoomState } from "../../types";
import { GuestPlaybackSync, type GuestPlaybackPorts } from "./guestPlaybackSync";

function deferred() {
  let resolve!: (result: boolean) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<boolean>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function fixture() {
  const video = document.createElement("video");
  Object.defineProperties(video, {
    // A short attached source cannot seek to the far side of the host timeline.
    duration: { value: 20 },
    paused: { value: true },
    readyState: { value: 1, configurable: true },
    buffered: { value: { length: 0 }, configurable: true },
  });
  const sync = new GuestPlaybackSync();
  const rebuild = vi.fn<GuestPlaybackPorts["rebuild"]>().mockResolvedValue(true);
  const scheduleResume = vi.fn<GuestPlaybackPorts["scheduleResume"]>();
  const setRoomWaiting = vi.fn<(value: string) => void>();
  const ports: GuestPlaybackPorts = {
    roomRoleRef: { current: "guest" }, roomHostStateRef: { current: null },
    roomCoordinator: { holding: false, supported: false },
    guestStartupGateRef: { current: new GuestStartupGate() },
    guestSeekIntentRef: { current: new GuestSeekIntent() },
    guestHostBufferGraceRef: { current: new GuestHostBufferGrace() },
    guestCorrectionWindowRef: { current: new GuestCorrectionWindow() },
    guestLocallyStarvedRef: { current: false }, loadingRef: { current: false },
    videoRef: { current: video }, metaDurationRef: { current: 100 }, sourceStartRef: { current: 0 },
    playbackIntentRef: { current: false }, bufferGateTimerRef: { current: null },
    bufferGateWaitStartRef: { current: 0 }, transcodedUntilRef: { current: 0 }, transcodeAttemptRef: { current: 1 },
    requestPending: () => false, hasTranscode: () => false, started: () => false,
    rebuild, onPositioned: vi.fn(), updatePlaybackIntent: vi.fn(), setCurrent: vi.fn(), setSpeed: vi.fn(), setRoomWaiting, scheduleResume,
  };
  sync.bind(ports);
  const state: WatchRoomState = {
    type: "state", position: 48, duration: 100, playing: true, buffering: false,
    playback_rate: 1, server_time: Date.now() / 1000,
  };
  return { sync, video, ports, state, rebuild, scheduleResume, setRoomWaiting };
}

afterEach(() => { vi.useRealTimers(); });

it.each(["finish", "reject"])("discards a late rebuild on %s without leaking a resume or error to the next player", async outcome => {
  const { sync, rebuild, state, scheduleResume, setRoomWaiting } = fixture();
  const pending = deferred();
  rebuild.mockReturnValueOnce(pending.promise);
  sync.sourceReady();
  const active = sync.receive(state, true);
  expect(rebuild).toHaveBeenCalledTimes(1);
  const signal = rebuild.mock.calls[0][2];
  await sync.receive({ ...state, position: 55 });
  sync.cancel();
  expect(signal.aborted).toBe(true);
  setRoomWaiting.mockClear();
  if (outcome === "finish") pending.resolve(true);
  else pending.reject(new Error("retired source"));
  await active;
  expect(setRoomWaiting).not.toHaveBeenCalled();
  expect(scheduleResume).not.toHaveBeenCalled();
  expect(rebuild).toHaveBeenCalledTimes(1);
  await sync.receive({ ...state, position: 22 }, true);
  expect(rebuild).toHaveBeenCalledTimes(2);
  expect(scheduleResume).toHaveBeenCalledTimes(1);
  sync.cancel();
  setRoomWaiting.mockClear();
  scheduleResume.mock.calls[0][1]();
  expect(setRoomWaiting).not.toHaveBeenCalled();
});

it("keeps the newest pause while a rebuild is active, then positions without autoplay", async () => {
  vi.useFakeTimers();
  const { sync, state, rebuild, ports, video, scheduleResume } = fixture();
  const pending = deferred();
  rebuild.mockReturnValueOnce(pending.promise);
  sync.sourceReady();
  const active = sync.receive(state, true);
  await sync.receive({ ...state, position: 90 });
  await sync.receive({ ...state, position: 15, playing: false });
  pending.resolve(true);
  await active;
  await vi.advanceTimersByTimeAsync(1);
  expect(ports.roomHostStateRef.current?.position).toBe(15);
  expect(video.currentTime).toBe(15);
  expect(scheduleResume).not.toHaveBeenCalled();
  expect(rebuild).toHaveBeenCalledTimes(1);
});

it.each(["cancel", "attempt", "role", "ready"])("owns deferred startup across %s changes", async change => {
  vi.useFakeTimers();
  const { sync, state, rebuild, ports } = fixture();
  await sync.receive(state, true);
  expect(rebuild).not.toHaveBeenCalled();
  sync.sourceReady();
  if (change === "attempt") ports.transcodeAttemptRef.current++;
  if (change === "role") ports.roomRoleRef.current = "host";
  if (change === "cancel") sync.cancel();
  await vi.runAllTimersAsync();
  expect(rebuild).toHaveBeenCalledTimes(change === "ready" ? 1 : 0);
});

function seekFixture(hls: boolean) {
  const f = fixture();
  const { video, ports, state } = f;
  let position = 0, seeking = false;
  const seek = vi.fn((value: number) => { position = value; seeking = true; });
  Object.defineProperties(video, {
    currentTime: { get: () => position, set: seek },
    seeking: { get: () => seeking },
    readyState: { value: 4 },
    buffered: { value: { length: 1, start: () => 0, end: () => 20 } },
  });
  ports.sourceStartRef.current = hls ? 38 : 0;
  ports.hasTranscode = () => hls;
  state.position = ports.sourceStartRef.current + 9;
  f.sync.sourceReady();
  return { ...f, seek, land: () => { seeking = false; } };
}

it.each([false, true])('replaces a stale recovery position and resumes after an async seek without another correction, HLS=%s', async hls => {
  const { sync, state, ports, seek, land, rebuild, scheduleResume } = seekFixture(hls);
  await sync.receive(state, true);
  expect(seek).toHaveBeenCalledOnce();
  expect(ports.onPositioned).toHaveBeenCalledWith(ports.sourceStartRef.current + seek.mock.calls[0][0]);
  await sync.receive(state);
  expect(scheduleResume).not.toHaveBeenCalled();
  land();
  await sync.receive(state);
  expect(scheduleResume).toHaveBeenCalledWith('first-play', expect.any(Function));
  ports.bufferGateTimerRef.current = 1;
  await sync.receive(state);
  expect(scheduleResume).toHaveBeenCalledOnce();
  expect(seek).toHaveBeenCalledOnce();
  expect(rebuild).not.toHaveBeenCalled();
});

it.each(['host pause', 'host stall', 'prepare', 'role', 'pending gate'])('respects %s while a guest correction settles', async transition => {
  const { sync, state, ports, land, scheduleResume } = seekFixture(true);
  await sync.receive(state, true);
  land();
  if (transition === 'host pause') state.playing = false;
  if (transition === 'host stall') state.buffering = true;
  if (transition === 'prepare') ports.roomCoordinator = { holding: true, supported: true };
  if (transition === 'role') ports.roomRoleRef.current = null;
  if (transition === 'pending gate') ports.bufferGateTimerRef.current = 123;
  await sync.receive(state);
  expect(scheduleResume).not.toHaveBeenCalled();
});

it('hands off an in-range paused host seek without requesting autoplay', async () => {
  const { sync, state, ports, scheduleResume, seek } = seekFixture(true);
  await sync.receive({ ...state, playing: false });
  expect(seek).toHaveBeenCalledWith(9);
  expect(ports.onPositioned).toHaveBeenCalledWith(state.position);
  expect(scheduleResume).not.toHaveBeenCalled();
});
