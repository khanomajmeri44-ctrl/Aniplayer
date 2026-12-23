// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { PlayerMetrics } from "../../lib/playerMetrics";
import { SourcePlaybackProgress } from "../../lib/startupPlayback";
import { useWatchVideoFrames } from "./useWatchVideoFrames";

beforeEach(() => { vi.useFakeTimers(); vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); delete window.__aniplayerMetrics; });

async function mountFrames(native = true, onAdvance?: () => void, onPlaybackProgress?: (video: HTMLVideoElement) => void) {
  const video = document.createElement("video");
  Object.defineProperty(video, "paused", { configurable: true, writable: true, value: false });
  Object.defineProperty(video, "seeking", { configurable: true, writable: true, value: false });
  const callbacks = new Map<number, VideoFrameRequestCallback>();
  let lastId = 0;
  if (native) {
    video.requestVideoFrameCallback = callback => { callbacks.set(++lastId, callback); return lastId; };
    video.cancelVideoFrameCallback = id => { callbacks.delete(id); };
  }
  const refs = {
    sourcePlaybackRef: { current: new SourcePlaybackProgress() }, firstFrameAtRef: { current: 0 },
    hasPlayedRef: { current: false }, dataGateRef: { current: { advanced: () => undefined } },
    sourceStartRef: { current: 0 },
    onAdvance,
    onPlaybackProgress,
  };
  const metrics = window.__aniplayerMetrics = new PlayerMetrics();
  const host = document.createElement("div");
  const root = createRoot(host);
  function Frames() { useWatchVideoFrames(video, refs); return null; }
  await act(async () => { root.render(createElement(Frames)); await Promise.resolve(); });
  const emit = (time: number) => {
    if (!native) { video.currentTime = time; video.dispatchEvent(new Event('timeupdate')); return; }
    const callback = callbacks.get(lastId)!;
    callbacks.delete(lastId);
    callback(performance.now(), { mediaTime: time } as VideoFrameCallbackMetadata);
  };
  const unmount = async () => { await act(async () => { root.unmount(); await Promise.resolve(); }); };
  return { video, refs, metrics, callbacks, emit, unmount };
}

it("records the presented absolute first-frame position after a source offset", async () => {
  const frame = await mountFrames();
  try {
    frame.refs.sourceStartRef.current = 300;
    frame.emit(12);
    expect(frame.metrics.summary().firstFramePosition).toBeNull();
    await vi.advanceTimersByTimeAsync(40);
    frame.emit(12.04);
    expect(frame.metrics.summary().firstFramePosition).toBe(312.04);
    frame.emit(13);
    expect(frame.metrics.summary().firstFramePosition).toBe(312.04);
  } finally { await frame.unmount(); }
});

it('records delivery only after real playing advancement, once per source, and isolates observer errors', async () => {
  const onAdvance = vi.fn(() => { throw new Error('optional store unavailable'); });
  const frame = await mountFrames(true, onAdvance);
  try {
    Object.defineProperty(frame.video, 'paused', { configurable: true, value: true });
    frame.emit(1); frame.emit(2); expect(onAdvance).not.toHaveBeenCalled();
    Object.defineProperty(frame.video, 'paused', { configurable: true, value: false });
    frame.emit(2); frame.emit(2.04);
    expect(onAdvance).toHaveBeenCalledTimes(1);
    expect(frame.metrics.summary().firstFramePosition).toBe(2.04);
    frame.emit(3); expect(onAdvance).toHaveBeenCalledTimes(1);
    frame.refs.sourcePlaybackRef.current.reset(); frame.emit(12); frame.emit(12.04);
    expect(onAdvance).toHaveBeenCalledTimes(2);
    const queued = [...frame.callbacks.values()][0]; await frame.unmount();
    queued(performance.now(), { mediaTime: 13 } as VideoFrameCallbackMetadata);
    expect(onAdvance).toHaveBeenCalledTimes(2);
  } finally { if (frame.callbacks.size) await frame.unmount(); }
});

it.each([true, false])('reports real progress after recovery and rejects paused previews (native=%s)', async (native) => {
  const progressed = vi.fn(); const frame = await mountFrames(native, undefined, progressed);
  try {
    frame.emit(2); await vi.advanceTimersByTimeAsync(40); frame.emit(2.04);
    expect(progressed).toHaveBeenCalledWith(frame.video);
    progressed.mockClear();
    Object.defineProperty(frame.video, 'paused', { value: true, configurable: true }); frame.video.dispatchEvent(new Event('pause'));
    frame.emit(3); await vi.advanceTimersByTimeAsync(40); frame.emit(4);
    expect(progressed).not.toHaveBeenCalled();
    Object.defineProperty(frame.video, 'paused', { value: false, configurable: true }); frame.emit(4); await vi.advanceTimersByTimeAsync(40); frame.emit(4.04);
    expect(progressed).toHaveBeenCalledWith(frame.video);
    progressed.mockClear(); const queued = [...frame.callbacks.values()][0]; await frame.unmount();
    if (native) queued(performance.now(), { mediaTime: 5 } as VideoFrameCallbackMetadata);
    else { frame.video.currentTime = 5; frame.video.dispatchEvent(new Event('timeupdate')); }
    expect(progressed).not.toHaveBeenCalled();
  } finally { if (frame.callbacks.size) await frame.unmount(); }
});

it.each(["pause", "seeking", "waiting"])("breaks a native observed run on %s", async event => {
  const frame = await mountFrames();
  try {
    frame.emit(120);
    await vi.advanceTimersByTimeAsync(40);
    frame.emit(120.04);
    expect(frame.refs.sourcePlaybackRef.current.continuousMs).toBe(40);
    frame.video.dispatchEvent(new Event(event));
    expect(frame.refs.sourcePlaybackRef.current.continuousMs).toBe(0);
    expect(frame.metrics.summary().continuousPlaybackMs).toBeNull();
  } finally { await frame.unmount(); }
});

it("cancels its callback and ignores an already queued frame after unmount", async () => {
  const frame = await mountFrames();
  const queued = [...frame.callbacks.values()][0];
  await frame.unmount();
  expect(frame.callbacks.size).toBe(0);
  queued(performance.now(), { mediaTime: 120 } as VideoFrameCallbackMetadata);
  expect(frame.callbacks.size).toBe(0);
  expect(frame.metrics.firstFrameMs()).toBeNull();
});

it("keeps the fallback honest and removes its event listener on exit", async () => {
  const frame = await mountFrames(false);
  try {
    Object.defineProperty(frame.video, "paused", { writable: true, value: true });
    frame.video.currentTime = 120;
    frame.video.dispatchEvent(new Event("timeupdate"));
    expect(frame.metrics.firstFrameMs()).toBeNull();
    Object.defineProperty(frame.video, "paused", { writable: true, value: false });
    frame.video.dispatchEvent(new Event("timeupdate"));
    await vi.advanceTimersByTimeAsync(40);
    frame.video.currentTime = 120.04;
    frame.video.dispatchEvent(new Event("timeupdate"));
    expect(frame.metrics.firstFrameMs()).toBe(40);
  } finally { await frame.unmount(); }
  frame.metrics.beginSession();
  frame.refs.sourcePlaybackRef.current.reset();
  frame.refs.firstFrameAtRef.current = 0;
  frame.video.currentTime = 121;
  frame.video.dispatchEvent(new Event("timeupdate"));
  frame.video.currentTime = 121.04;
  frame.video.dispatchEvent(new Event("timeupdate"));
  expect(frame.metrics.firstFrameMs()).toBeNull();
});
