// @vitest-environment happy-dom
import { beforeEach, expect, it, vi } from "vitest";
import { PlaybackSeek, type PlaybackSeekPorts } from "./playbackSeek";
let video: HTMLVideoElement, ports: PlaybackSeekPorts, seek: PlaybackSeek, now: number, start: number;
beforeEach(() => {
  now = 0; start = 0; video = document.createElement("video");
  Object.defineProperties(video, {
    paused: { configurable: true, writable: true, value: false },
    seeking: { configurable: true, writable: true, value: false },
    readyState: { configurable: true, value: 4 }, duration: { configurable: true, value: 1400 },
    buffered: { configurable: true, value: { length: 1, start: () => 0, end: () => 180 } },
  });
  ports = { video: () => video, guest: () => false, intent: () => true, sourceStart: () => start,
    duration: () => 1400, sourcePreparing: () => false, frontier: () => 250, transcoding: () => false, setIntent: vi.fn(),
    restart: vi.fn(() => Promise.resolve()), catchingUp: vi.fn(), clearLoading: vi.fn(), autoplay: vi.fn(), suspendAutoplay: vi.fn(), playBuffered: vi.fn(() => Promise.resolve()),
    denied: vi.fn(), record: vi.fn() };
  seek = new PlaybackSeek(ports, () => now);
});
function frame(time: number, at: number) { video.currentTime = time; now = at; seek.frame(time); }

it("starts the buffered decoder while its native seek is in flight without accepting a preview", async () => {
  let position = 20;
  let finish!: () => void;
  ports.playBuffered = vi.fn(() => new Promise<void>(resolve => { finish = resolve; }));
  Object.defineProperty(video, "currentTime", {
    configurable: true, get: () => position,
    set: value => { position = value; Object.defineProperty(video, "seeking", { configurable: true, value: true }); Object.defineProperty(video, "readyState", { configurable: true, value: 1 }); },
  });
  await seek.seek(60);
  expect(ports.playBuffered).toHaveBeenCalledOnce();
  expect(ports.autoplay).not.toHaveBeenCalled();
  expect(ports.record).toHaveBeenCalledWith("seek_play_requested", 0, expect.stringContaining("buffered"));
  seek.frame(60); seek.frame(60.04);
  expect(ports.record).not.toHaveBeenCalledWith("seek_frame_advanced", expect.anything(), expect.anything());
  Object.defineProperty(video, "seeking", { configurable: true, value: false });
  seek.recheck();
  expect(ports.autoplay).not.toHaveBeenCalled();
  expect(ports.playBuffered).toHaveBeenCalledOnce();
  Object.defineProperty(video, "readyState", { configurable: true, value: 3 });
  finish(); await Promise.resolve();
  position = 60; now = 40; seek.frame(60);
  expect(ports.record).toHaveBeenCalledWith("seek_media_ready", 40, expect.stringContaining("observation=presented-frame"));
  position = 60.04; now = 80; seek.frame(60.04);
  expect(ports.record).toHaveBeenCalledWith("seek_frame_advanced", 80, expect.stringContaining("position=60.04"));
});

it("restarts a replacement source at the requested position instead of seeking outgoing media", async () => {
  ports.sourcePreparing = () => true;
  Object.defineProperty(video, "seeking", { configurable: true, value: true });
  await seek.seek(60);
  expect(ports.restart).toHaveBeenCalledExactlyOnceWith(60);
  expect(video.currentTime).toBe(0);
  expect(ports.playBuffered).not.toHaveBeenCalled();
  expect(ports.autoplay).not.toHaveBeenCalled();
});

it("rechecks a buffered seek immediately and only finishes after two advancing frames", async () => {
  await seek.seek(60);
  expect(video.currentTime).toBe(60);
  expect(ports.restart).not.toHaveBeenCalled();
  expect(ports.playBuffered).toHaveBeenCalledOnce();
  expect(seek.phase("rebuffer")).toBe("seek");
  expect(seek.recheck()).toBe(true);
  frame(60, 20); frame(60, 30);
  expect(ports.record).not.toHaveBeenCalledWith("seek_frame_advanced", expect.anything(), expect.anything());
  frame(60.04, 60);
  expect(ports.record).toHaveBeenCalledWith("seek_frame_advanced", 60, "buffered;target=60;position=60.04;observation=presented-frame");
  expect(seek.phase("rebuffer")).toBe("rebuffer");
  expect(seek.recheck()).toBe(false);
});
it("coalesces readiness events while one native buffered play request is pending", async () => {
  let finish!: () => void;
  ports.playBuffered = vi.fn(() => new Promise<void>(resolve => { finish = resolve; }));
  await seek.seek(60);
  seek.recheck(); seek.recheck();
  expect(ports.playBuffered).toHaveBeenCalledOnce();
  finish(); await Promise.resolve();
  // A genuine subsequent interruption can still request recovery.
  seek.recheck();
  expect(ports.playBuffered).toHaveBeenCalledTimes(2);
});

it("records media readiness, play request/settlement and the first observed target frame before accepting advancement", async () => {
  let finish!: () => void;
  ports.playBuffered = () => new Promise<void>(resolve => { finish = resolve; });
  await seek.seek(60);
  expect(ports.record).toHaveBeenCalledWith("seek_media_ready", 0, expect.stringContaining("buffered"));
  expect(ports.record).toHaveBeenCalledWith("seek_play_requested", 0, expect.stringContaining("buffered"));
  now = 35; finish(); await Promise.resolve();
  expect(ports.record).toHaveBeenCalledWith("seek_play_resolved", 35, expect.stringContaining("buffered"));
  frame(60, 40);
  expect(ports.record).toHaveBeenCalledWith("seek_frame_observed", 40, expect.stringContaining("position=60"));
  expect(ports.record).not.toHaveBeenCalledWith("seek_frame_advanced", expect.anything(), expect.anything());
  frame(60.04, 80);
  expect(ports.record).toHaveBeenCalledWith("seek_frame_advanced", 80, expect.stringContaining("position=60.04"));
});
it("waits for real target frames on an unbuffered seek, excluding old frames and paused previews", async () => {
  await seek.seek(900);
  seek.frame(20);
  Object.defineProperty(video, "paused", { value: true, writable: true });
  frame(900, 50); frame(900.04, 100);
  Object.defineProperty(video, "paused", { value: false, writable: true });
  Object.defineProperty(video, "seeking", { value: true, writable: true });
  frame(900.08, 150);
  Object.defineProperty(video, "seeking", { value: false, writable: true });
  frame(900.12, 200); frame(900.16, 240);
  expect(ports.record).toHaveBeenCalledWith("seek_frame_advanced", 240, "unbuffered;target=900;position=900.16;observation=presented-frame");
});
it("restarts local conversion only for seeks outside its retained data", async () => {
  ports.clientBuffer = () => true;
  await seek.seek(60);
  expect(video.currentTime).toBe(60);
  expect(ports.restart).not.toHaveBeenCalled();

  await seek.seek(940);
  expect(ports.restart).toHaveBeenCalledExactlyOnceWith(940);
  expect(video.currentTime).toBe(60);
});

it("keeps source restart coordinates absolute and records its subsequent frames", async () => {
  start = 300;
  await seek.seek(100);
  expect(ports.restart).toHaveBeenCalledExactlyOnceWith(100);
  start = 100;
  frame(0, 500); frame(0.04, 540);
  expect(ports.record).toHaveBeenCalledWith("seek_frame_advanced", 540, "source-restart;target=100;position=100.04;observation=presented-frame");
});
it("does not auto-resume a paused seek or grant a guest authority", async () => {
  await seek.seek(90, false);
  expect(ports.setIntent).toHaveBeenCalledWith(false);
  expect(ports.autoplay).not.toHaveBeenCalled();
  expect(seek.phase("recover")).toBe("recover");
  ports.guest = () => true;
  await seek.seek(100);
  expect(video.currentTime).toBe(90);
  expect(ports.denied).toHaveBeenCalledOnce();
});
it("excludes encoding-ahead seeks from the finished frontier and preserves catch-up notice", async () => {
  ports.transcoding = () => true;
  await seek.seek(251.5);
  expect(ports.catchingUp).toHaveBeenCalledOnce();
});
it("does not let a late failed source restart clear the next seek", async () => {
  start = 300;
  let fail!: (error: Error) => void;
  ports.restart = vi.fn(() => new Promise<void>((_resolve, reject) => { fail = reject; }));
  const old = seek.seek(100).catch(error => error);
  start = 0;
  await seek.seek(900);
  fail(new Error("old attempt")); await old;
  expect(ports.restart).toHaveBeenCalledOnce();
  expect(seek.phase("rebuffer")).toBe("seek");
  frame(900, 100); frame(900.04, 140);
  expect(ports.record).toHaveBeenCalledWith("seek_frame_advanced", 140, "unbuffered;target=900;position=900.04;observation=presented-frame");
});
it("clears the outgoing transaction on cancellation, pause intent or a declined restart", async () => {
  await seek.seek(90); seek.cancel(); frame(90, 40); frame(90.04, 80);
  expect(seek.phase("recover")).toBe("recover");
  await seek.seek(100); ports.intent = () => false; frame(100, 100);
  ports.intent = () => true;
  expect(seek.phase("recover")).toBe("recover");
  start = 300; ports.restart = vi.fn(() => Promise.resolve(false)); await seek.seek(10);
  expect(seek.phase("recover")).toBe("recover");
  expect(ports.record).not.toHaveBeenCalledWith("seek_frame_advanced", expect.anything(), expect.anything());
});
it("plays available local data without entering the historical weak-network gate", async () => {
  Object.defineProperty(video, "buffered", { value: { length: 1, start: () => 60, end: () => 63 } });
  await seek.seek(60);
  expect(ports.playBuffered).toHaveBeenCalledOnce();
  expect(ports.autoplay).not.toHaveBeenCalled();
});
it("resumes a decoded buffered seek without waiting for HAVE_FUTURE_DATA or a gate poll", async () => {
  Object.defineProperty(video, "readyState", { configurable: true, value: 2 });
  await seek.seek(60);
  expect(ports.playBuffered).toHaveBeenCalledOnce();
  expect(ports.autoplay).not.toHaveBeenCalled();
  // A paused/current-data preview still does not prove advancing playback.
  frame(60, 20); frame(60.04, 60);
  expect(ports.record).not.toHaveBeenCalledWith("seek_frame_advanced", expect.anything(), expect.anything());
  Object.defineProperty(video, "readyState", { configurable: true, value: 3 });
  frame(60.08, 80); frame(60.12, 120);
  expect(ports.record).toHaveBeenCalledWith("seek_frame_advanced", 120, "buffered;target=60;position=60.12;observation=presented-frame");
});
it("retains buffer and decode gates for metadata-only or nearly exhausted buffered seeks", async () => {
  Object.defineProperty(video, "readyState", { configurable: true, value: 1 });
  await seek.seek(60);
  expect(ports.playBuffered).not.toHaveBeenCalled();
  Object.defineProperty(video, "readyState", { configurable: true, value: 2 });
  await seek.seek(179.98);
  expect(ports.playBuffered).not.toHaveBeenCalled();
  expect(ports.autoplay).toHaveBeenCalledTimes(2);
});
it("falls back through the gate after a buffered play rejection, but fences an old rejection", async () => {
  ports.playBuffered = vi.fn(() => Promise.reject(new Error("AbortError")));
  await seek.seek(60); await Promise.resolve();
  expect(ports.autoplay).toHaveBeenCalledOnce();
  let fail!: (error: Error) => void;
  ports.playBuffered = vi.fn(() => new Promise<void>((_resolve, reject) => { fail = reject; }));
  await seek.seek(70);
  seek.cancel("preview");
  fail(new Error("AbortError")); await Promise.resolve();
  expect(ports.autoplay).toHaveBeenCalledOnce();
});
it("does not play old buffered media or count frames while a new source is preparing", async () => {
  await seek.seek(60);
  ports.sourcePreparing = () => true;
  expect(seek.recheck()).toBe(true);
  frame(60, 20); frame(60.04, 60);
  expect(ports.playBuffered).toHaveBeenCalledOnce();
  expect(ports.record).not.toHaveBeenCalledWith("seek_frame_advanced", expect.anything(), expect.anything());
  seek.sourceChanging(); ports.sourcePreparing = () => false;
  expect(seek.recheck()).toBe(false);
  expect(seek.phase("rebuffer")).toBe("rebuffer");
});
it("preserves its own synchronous source restart but cancels an external one during the async wait", async () => {
  start = 300;
  let finish!: () => void;
  ports.restart = () => { seek.sourceChanging(); return new Promise<void>(resolve => { finish = resolve; }); };
  const pending = seek.seek(100);
  expect(seek.phase("rebuffer")).toBe("seek");
  seek.sourceChanging(); finish(); await pending;
  expect(seek.phase("rebuffer")).toBe("rebuffer");
  start = 100; frame(0, 40); frame(0.04, 80);
  expect(ports.record).not.toHaveBeenCalledWith("seek_frame_advanced", expect.anything(), expect.anything());
});
it("does not treat an EVENT HLS encoding frontier as the real episode tail", async () => {
  Object.defineProperties(video, { duration: { value: 60 },
    buffered: { value: { length: 1, start: () => 0, end: () => 60 } } });
  ports.transcoding = () => true; ports.frontier = () => 60;
  await seek.seek(59.94);
  expect(ports.playBuffered).not.toHaveBeenCalled();
  expect(ports.autoplay).toHaveBeenCalledOnce();
});

it("restarts a far-ahead seek even when EVENT HLS has an infinite native duration", async () => {
  Object.defineProperties(video, {
    duration: { value: Infinity },
    buffered: { value: { length: 1, start: () => 0, end: () => 70.6 } },
  });
  ports.transcoding = () => true;
  start = 1296;
  ports.frontier = () => 1366.6;
  await seek.seek(1370);
  expect(ports.restart).toHaveBeenCalledExactlyOnceWith(1370);
  expect(video.currentTime).toBe(0);
  expect(ports.autoplay).not.toHaveBeenCalled();
});
