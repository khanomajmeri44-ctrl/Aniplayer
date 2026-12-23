import { describe, expect, it, vi } from "vitest";
import {
  handleWatchMediaEnded,
  PrematureEndRecoveryBudget,
  shouldHeartbeatRecoverLease,
  shouldRecoverEndedTranscode,
  transcodeStatusEndedEarly,
} from "./transcodeLeaseHealth";
import type { TranscodeStatus } from "./videoTypes";

const baseStatus = (patch: Partial<TranscodeStatus> = {}): TranscodeStatus => ({
  ok: true,
  key: "60184ac694883e73417d4688856541d0d9beba6fc16d0d2edb4f3836f9e8bba5",
  status: "running",
  ready: true,
  transcoded_until: 85.752,
  source: { duration: 3028.025, start_time: 0 },
  ...patch,
});

describe("transcodeLeaseHealth", () => {
  it("flags stopped, failed, idle, and early-finalized ENDLIST statuses as ended early", () => {
    expect(transcodeStatusEndedEarly(baseStatus({ status: "running", ready: true }))).toBe(false);
    expect(transcodeStatusEndedEarly(baseStatus({ status: "queued", ready: false }))).toBe(false);
    expect(transcodeStatusEndedEarly(baseStatus({ status: "stopped", ready: false }))).toBe(true);
    expect(transcodeStatusEndedEarly(baseStatus({ status: "failed", ready: false }))).toBe(true);
    expect(transcodeStatusEndedEarly(baseStatus({ status: "idle", ready: false }))).toBe(true);
    // Truncated #EXT-X-ENDLIST at 01:25.75 of a 50:28 movie
    expect(transcodeStatusEndedEarly(baseStatus({ status: "ready", ready: true, transcoded_until: 85.752 }))).toBe(true);
    // Genuine completion within 2s tail tolerance is NOT early
    expect(transcodeStatusEndedEarly(baseStatus({ status: "ready", ready: true, transcoded_until: 3027.2 }))).toBe(false);
  });

  it("recovers premature HLS ended events well before episode duration without falsely finishing", () => {
    expect(shouldRecoverEndedTranscode({
      active: true,
      isHls: true,
      localCurrentTime: 85.752,
      sourceStart: 0,
      mediaDuration: 85.752,
      frontier: 85.752,
      duration: 3028.025,
      completedEnd: undefined,
      terminal: false,
      guest: false,
    })).toBe(true);

    // Legitimate EOF near end or with server-verified completedEnd does NOT trigger recovery
    expect(shouldRecoverEndedTranscode({
      active: true,
      isHls: true,
      localCurrentTime: 3026.5,
      sourceStart: 0,
      mediaDuration: 3028.025,
      frontier: 3028.025,
      duration: 3028.025,
      completedEnd: undefined,
      terminal: false,
      guest: false,
    })).toBe(false);
    expect(shouldRecoverEndedTranscode({
      active: true,
      isHls: true,
      localCurrentTime: 85.752,
      sourceStart: 0,
      mediaDuration: 85.752,
      frontier: 85.752,
      duration: 3028.025,
      completedEnd: 3027.5,
      terminal: false,
      guest: false,
    })).toBe(false);
    // Synthetic ended at localCurrentTime=0 with unknown mediaDuration does not hijack normal episode end
    expect(shouldRecoverEndedTranscode({
      active: true,
      isHls: true,
      localCurrentTime: 0,
      sourceStart: 0,
      mediaDuration: Number.NaN,
      frontier: 0,
      duration: 1400,
      completedEnd: undefined,
      terminal: false,
      guest: false,
    })).toBe(false);
  });

  it("triggers proactive heartbeat recovery before hitting a dead frontier", () => {
    const lease = { key: "60184ac69488", clientId: "viewer" };
    // Approaching dead frontier (75s vs 85.752s, within 12s window) -> recover proactively
    expect(shouldHeartbeatRecoverLease({
      status: baseStatus({ status: "stopped", ready: false, transcoded_until: 85.752 }),
      lease,
      position: 75,
      duration: 3028.025,
      bufferedAhead: 10.7,
      playingIntent: true,
      loading: false,
      seeking: false,
      ended: false,
      terminal: false,
      hostPaused: false,
    })).toBe(true);

    // Still far from dead frontier with healthy buffer -> defer recovery
    expect(shouldHeartbeatRecoverLease({
      status: baseStatus({ status: "stopped", ready: false, transcoded_until: 85.752 }),
      lease,
      position: 40,
      duration: 3028.025,
      bufferedAhead: 20,
      playingIntent: true,
      loading: false,
      seeking: false,
      ended: false,
      terminal: false,
      hostPaused: false,
    })).toBe(false);

    // User paused -> never auto-rebuild
    expect(shouldHeartbeatRecoverLease({
      status: baseStatus({ status: "stopped", ready: false, transcoded_until: 85.752 }),
      lease,
      position: 84,
      duration: 3028.025,
      bufferedAhead: 1.5,
      playingIntent: false,
      loading: false,
      seeking: false,
      ended: false,
      terminal: false,
      hostPaused: false,
    })).toBe(false);
  });

  it("bounds premature-end recoveries per position and surfaces retryable error when exhausted", () => {
    const budget = new PrematureEndRecoveryBudget(2, 10);
    const recover = vi.fn().mockResolvedValue(true);
    const finishEpisode = vi.fn();
    const setError = vi.fn();
    const updateIntent = vi.fn();
    const ports = () => ({
      activeLease: { key: "60184ac69488", clientId: "viewer" },
      isHls: true,
      sourceStart: 0,
      frontier: 85.752,
      metaDuration: 3028.025,
      stateDuration: 3028.025,
      terminal: false,
      guest: false,
      budget,
      record: vi.fn(),
      updateIntent,
      setPlaying: vi.fn(),
      setError,
      setLoading: vi.fn(),
      confirmPosition: vi.fn(),
      persistProgress: vi.fn(),
      finishEpisode,
      recover,
    });

    handleWatchMediaEnded(85.752, 85.752, ports());
    handleWatchMediaEnded(85.8, 85.8, ports());
    expect(recover).toHaveBeenCalledTimes(2);
    expect(recover).toHaveBeenNthCalledWith(1, 85.752);
    expect(finishEpisode).not.toHaveBeenCalled();
    expect(setError).not.toHaveBeenCalled();

    // Third failure at same position stops looping and surfaces clear error instead of finishing episode
    handleWatchMediaEnded(85.9, 85.9, ports());
    expect(recover).toHaveBeenCalledTimes(2);
    expect(finishEpisode).not.toHaveBeenCalled();
    expect(setError).toHaveBeenCalledWith("转码会话意外提前结束，请点击重试继续播放");

    // Advancing past the window resets the budget
    handleWatchMediaEnded(200, 200, ports());
    expect(recover).toHaveBeenCalledTimes(3);
  });
});
