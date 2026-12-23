import { expect, it, vi } from "vitest";
import type { RoomSyncCommand } from "../../lib/watchRoomSync";
import { alignLateRoomStart, canAlignRoomBuffer, coordinatedRoomReady, prepareCoordinatedRoomMedia } from "./coordinatedRoomMedia";

it("rebuilds once at a room seek beyond the encoder even if HLS advertises the full duration", async () => {
  const command: RoomSyncCommand = { type: "room_sync", phase: "prepare", revision: 1, media: [7, 3, 0],
    position: 210, playback_rate: 1, playing: true, server_time: 0, deadline: 8 };
  const controller = new AbortController();
  const media = {
    video: { readyState: 4, duration: 240, currentTime: 25, seeking: false,
      buffered: { length: 1, start: () => 0, end: () => 35 }, getAttribute: () => "" } as unknown as HTMLVideoElement,
    sourceStart: 0, duration: 240, hls: true, preparing: false, weak: false, transcodedUntil: 40,
  };
  const rebuild = vi.fn(() => {
    media.sourceStart = 210;
    media.transcodedUntil = 222;
    media.video.currentTime = 0;
    return Promise.resolve(true);
  });
  vi.useFakeTimers();
  try {
    const pending = prepareCoordinatedRoomMedia(command, controller.signal, { read: () => media, rebuild, positioned: vi.fn() });
    void pending.catch(() => undefined);
    await vi.advanceTimersByTimeAsync(200);
    expect(rebuild).toHaveBeenCalledExactlyOnceWith(210, controller.signal);
    await expect(pending).resolves.toBe(true);
  } finally {
    controller.abort();
    vi.useRealTimers();
  }
});

it("accepts HLS keyframe PTS snap within 0.75s and re-seeks once if metadata resets currentTime", async () => {
  const command: RoomSyncCommand = { type: "room_sync", phase: "prepare", revision: 2, media: [7, 3, 0],
    position: 120, playback_rate: 1, playing: true, server_time: 0, deadline: 8 };
  const video = {
    readyState: 4, duration: 240, currentTime: 119.55, seeking: false,
    buffered: { length: 1, start: () => 119, end: () => 124 }, getAttribute: () => "blob:hls",
  } as unknown as HTMLVideoElement;
  expect(coordinatedRoomReady(command, {
    video, sourceStart: 0, duration: 240, hls: true, preparing: false, weak: false, transcodedUntil: 140,
  })).toBe(true);

  const controller = new AbortController();
  let seeks = 0;
  let cur = 0;
  const resetVideo = {
    readyState: 4, duration: 240, seeking: false,
    get currentTime() { return cur; },
    set currentTime(value: number) {
      seeks += 1;
      // First seek gets reset back to 0 by a late loadedmetadata; second lands cleanly.
      cur = seeks === 1 ? 0 : value;
    },
    buffered: { length: 1, start: () => 118, end: () => 126 }, getAttribute: () => "blob:hls",
  } as unknown as HTMLVideoElement;
  vi.useFakeTimers();
  try {
    const pending = prepareCoordinatedRoomMedia(command, controller.signal, {
      read: () => ({ video: resetVideo, sourceStart: 0, duration: 240, hls: true, preparing: false, weak: false, transcodedUntil: 140 }),
      rebuild: vi.fn(() => Promise.resolve(false)),
      positioned: vi.fn(),
    });
    await vi.advanceTimersByTimeAsync(250);
    await expect(pending).resolves.toBe(true);
    expect(seeks).toBe(2);
    expect(cur).toBe(120);
  } finally {
    controller.abort();
    vi.useRealTimers();
  }
});

it("leaves small drifts to soft playback-rate sync and aligns late barrier starts inside buffer", () => {
  const video = {
    currentTime: 100, seeking: false,
    buffered: { length: 1, start: () => 95, end: () => 110 },
  } as unknown as HTMLVideoElement;
  expect(canAlignRoomBuffer(video, 101.8, 1)).toBe(false);
  expect(canAlignRoomBuffer(video, 103.0, 1)).toBe(true);
  expect(alignLateRoomStart(video, 100.3, 1)).toBe(false);
  expect(alignLateRoomStart(video, 103.5, 1)).toBe(true);
  expect(video.currentTime).toBe(103.5);
  expect(alignLateRoomStart(video, 109.2, 1)).toBe(false);
});
