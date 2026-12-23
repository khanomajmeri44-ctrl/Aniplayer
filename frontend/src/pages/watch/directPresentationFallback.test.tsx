// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { DirectPresentationRecovery } from "../../lib/directPresentation";
import {
  DirectPresentationFallbackGate,
  isDirectPresentationActive,
  useWatchDirectPresentationRecovery,
} from "./directPresentationFallback";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("directPresentationFallback", () => {
  it("treats resumed unpaused buffered positions as active presentation even before first frame", () => {
    expect(isDirectPresentationActive({ hasPlayed: true, paused: true, currentTime: 0, readyState: 0 })).toBe(true);
    expect(isDirectPresentationActive({ hasPlayed: false, paused: false, currentTime: 1388, readyState: 4 })).toBe(true);
    expect(isDirectPresentationActive({ hasPlayed: false, paused: true, currentTime: 1388, readyState: 4 })).toBe(false);
    expect(isDirectPresentationActive({ hasPlayed: false, paused: false, currentTime: 0, readyState: 4 })).toBe(false);
    expect(isDirectPresentationActive({ hasPlayed: false, paused: false, currentTime: 1388, readyState: 2 })).toBe(false);
  });

  it("allows at most one automatic direct->transcode fallback per media identity", () => {
    const gate = new DirectPresentationFallbackGate();
    expect(gate.consume("1000000066:36:0")).toBe(true);
    expect(gate.consume("1000000066:36:0")).toBe(false);
    expect(gate.consume("1000000066:37:0")).toBe(true);
    gate.reset();
    expect(gate.consume("1000000066:37:0")).toBe(true);
  });

  it("automatically hands off to server compatible transcode after bounded direct stall recovery fails", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    const video = document.createElement("video");
    let currentTime = 1388;
    let paused = false;
    let loading = false;
    Object.defineProperty(video, "currentTime", {
      configurable: true,
      get: () => currentTime,
      set: (value: number) => { currentTime = value; },
    });
    Object.defineProperty(video, "paused", { configurable: true, get: () => paused });
    Object.defineProperty(video, "readyState", { configurable: true, get: () => 4 });
    Object.defineProperty(video, "buffered", {
      configurable: true,
      get: () => ({ length: 1, start: () => 1380, end: () => 1420 }),
    });
    Object.defineProperty(video, "getVideoPlaybackQuality", {
      configurable: true,
      value: () => ({ totalVideoFrames: 0 }),
    });

    const controllerRef = { current: null as DirectPresentationRecovery | null };
    const reloads: number[] = [];
    const fallbacks: number[] = [];
    const errors: string[] = [];
    const records: string[] = [];

    function Fixture() {
      useWatchDirectPresentationRecovery({
        identity: "1000000066:36:0",
        video,
        directUrl: "/api/video?bangumi_id=1000000066&episode=36&file=0",
        controllerRef,
        ownsDirectSource: () => true,
        absolutePosition: () => currentTime,
        intent: () => true,
        terminal: () => false,
        controlledSeeking: () => false,
        loading: () => loading,
        guest: () => false,
        hasPlayed: () => false,
        bufferGateActive: () => false,
        reload: (pos) => {
          reloads.push(pos);
          loading = true;
          paused = true;
        },
        fallbackToTranscode: (pos) => {
          fallbacks.push(pos);
          return Promise.resolve(true);
        },
        terminalError: (msg) => { errors.push(msg); },
        record: (kind) => { records.push(kind); },
      });
      return null;
    }

    const root = createRoot(document.createElement("div"));
    await act(async () => { root.render(<Fixture />); await Promise.resolve(); });

    // Resumed directly at 23:08 (1388s) inside a 10.55s MKV PTS hole -> nudge at 2.5s, reload at 4.5s.
    await act(async () => { await vi.advanceTimersByTimeAsync(4500); });
    expect(reloads).toHaveLength(1);
    expect(fallbacks).toEqual([]);

    // Reload finishes back at the same PTS hole -> still frozen -> giveUp triggers automatic transcode fallback.
    loading = false;
    paused = false;
    await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
    expect(fallbacks).toHaveLength(1);
    expect(fallbacks[0]).toBeCloseTo(1388.1, 1);
    expect(errors).toEqual([]);
    expect(records).toContain("direct_presentation_transcode_fallback");

    await act(async () => { await Promise.resolve(); root.unmount(); });
  });
});
