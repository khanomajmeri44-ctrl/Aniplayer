// @vitest-environment happy-dom
import { act, createElement, useEffect, useRef } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SourcePlaybackProgress } from "../../lib/startupPlayback";
import { useWatchVideoFrames } from "./useWatchVideoFrames";
import type { PlaybackSeek, PlaybackSeekPorts } from "../../lib/playbackSeek";
import { useWatchPlaybackSeek } from "./useWatchPlaybackSeek";
let root: Root, host: HTMLDivElement, video: HTMLVideoElement, ports: PlaybackSeekPorts;
let control: ReturnType<typeof useWatchPlaybackSeek>;
const callbacks = new Map<number, VideoFrameRequestCallback>();
let nextId: number;
function Harness({ identity = "one" }: { identity?: string }) {
  const owner = useRef<PlaybackSeek | null>(null);
  const sourcePlaybackRef = useRef(new SourcePlaybackProgress());
  const firstFrameAtRef = useRef(0), hasPlayedRef = useRef(false), dataGateRef = useRef(null), sourceStartRef = useRef(0);
  const currentControl = useWatchPlaybackSeek(video, identity, ports, owner);
  useEffect(() => { control = currentControl; });
  useWatchVideoFrames(video, { sourcePlaybackRef, firstFrameAtRef, hasPlayedRef, dataGateRef, sourceStartRef, seekRef: owner }); return null;
}
async function settle(action: () => void) { await act(async () => { action(); await Promise.resolve(); }); }
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div"); root = createRoot(host); video = document.createElement("video");
  callbacks.clear(); nextId = 0;
  video.requestVideoFrameCallback = callback => { callbacks.set(++nextId, callback); return nextId; };
  video.cancelVideoFrameCallback = id => { callbacks.delete(id); };
  Object.defineProperties(video, { paused: { configurable: true, writable: true, value: false },
    readyState: { configurable: true, value: 4 }, duration: { configurable: true, value: 1400 },
    buffered: { configurable: true, value: { length: 1, start: () => 0, end: () => 180 } } });
  ports = { video: () => video, guest: () => false, intent: () => true, sourceStart: () => 0,
    duration: () => 1400, sourcePreparing: () => false, frontier: () => 0, transcoding: () => false, setIntent: vi.fn(),
    restart: vi.fn(() => Promise.resolve()), catchingUp: vi.fn(), clearLoading: vi.fn(), autoplay: vi.fn(), suspendAutoplay: vi.fn(), playBuffered: vi.fn(() => Promise.resolve()),
    denied: vi.fn(), record: vi.fn() };
});
afterEach(async () => { await settle(() => root.unmount()); host.remove(); vi.unstubAllGlobals(); });
function frame(time: number) {
  video.currentTime = time;
  const callback = callbacks.get(nextId)!; callbacks.delete(nextId);
  callback(performance.now(), { mediaTime: time } as VideoFrameCallbackMetadata);
}
it("owns native presented frames and rechecks seeked/loadeddata without waiting for a poll", async () => {
  await settle(() => root.render(createElement(Harness)));
  await control.seek(60);
  Object.defineProperty(video, "paused", { value: true, writable: true });
  video.dispatchEvent(new Event("seeked")); video.dispatchEvent(new Event("loadeddata"));
  expect(ports.playBuffered).toHaveBeenCalledTimes(2);
  expect(control.phase("rebuffer")).toBe("seek");
  Object.defineProperty(video, "paused", { value: false, writable: true });
  frame(60); frame(60.04);
  expect(control.phase("rebuffer")).toBe("rebuffer");
  expect(ports.record).toHaveBeenCalledWith("seek_frame_advanced", expect.any(Number), expect.stringContaining("buffered;target=60"));
});
it.each([1, 4])("coalesces a primed seek or starts a metadata-only decoder on canplay before preview cleanup (readyState=%i)", async readyState => {
  Object.defineProperty(video, "seeking", { configurable: true, value: true });
  Object.defineProperty(video, "readyState", { configurable: true, value: readyState });
  let finish!: () => void;
  ports.playBuffered = vi.fn(() => new Promise<void>(resolve => { finish = resolve; }));
  await settle(() => root.render(createElement(Harness)));
  await control.seek(60);
  expect(ports.playBuffered).toHaveBeenCalledTimes(readyState === 4 ? 1 : 0);
  Object.defineProperties(video, { seeking: { configurable: true, value: false },
    readyState: { configurable: true, value: 3 },
    paused: { configurable: true, writable: true, value: true } });
  video.dispatchEvent(new Event("canplay"));
  expect(ports.playBuffered).toHaveBeenCalledOnce();
  expect(ports.autoplay).not.toHaveBeenCalled();
  finish(); await Promise.resolve();
  Object.defineProperty(video, "paused", { value: false, writable: true });
  frame(60); frame(60.04);
  expect(ports.record).toHaveBeenCalledWith("seek_frame_advanced", expect.any(Number), expect.stringContaining("buffered;target=60"));
});
it("keeps ports current and cancels an outgoing seek on episode change", async () => {
  await settle(() => root.render(createElement(Harness)));
  await control.seek(60);
  const record = vi.fn(); ports = { ...ports, record };
  await settle(() => root.render(createElement(Harness)));
  await settle(() => root.render(createElement(Harness, { identity: "two" })));
  expect(record).toHaveBeenCalledWith("seek_cancelled", 60, "identity");
  frame(60); frame(60.04);
  expect(record).not.toHaveBeenCalledWith("seek_frame_advanced", expect.anything(), expect.anything());
});
it("removes callbacks/listeners and rejects a queued native callback after unmount", async () => {
  await settle(() => root.render(createElement(Harness)));
  await control.seek(60);
  const queued = callbacks.get(nextId)!;
  await settle(() => root.unmount());
  expect(callbacks.size).toBe(0);
  video.dispatchEvent(new Event("seeked"));
  queued(performance.now(), { mediaTime: 60.04 } as VideoFrameCallbackMetadata);
  expect(callbacks.size).toBe(0);
  expect(ports.playBuffered).toHaveBeenCalledOnce();
  expect(ports.record).not.toHaveBeenCalledWith("seek_frame_advanced", expect.anything(), expect.anything());
});
it("uses advancing timeupdate only when native presented-frame observations are unavailable", async () => {
  Object.defineProperty(video, "requestVideoFrameCallback", { value: undefined });
  await settle(() => root.render(createElement(Harness)));
  await control.seek(60);
  video.dispatchEvent(new Event("timeupdate"));
  video.currentTime = 60.04; video.dispatchEvent(new Event("timeupdate"));
  expect(control.phase("recover")).toBe("recover");
  expect(ports.record).toHaveBeenCalledWith("seek_frame_advanced", expect.any(Number), expect.stringContaining("position=60.04"));
});
