// @vitest-environment happy-dom
import { act } from "react";
import Hls, { type BufferCreatedData, type FragChangedData } from "hls.js";
import { createPlaybackHls } from "../../lib/playbackHls";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { buildSnapshot, formatBandwidth, formatBitrate, sourceBitrateKbps, VideoStatsPanel } from "./VideoStatsPanel";

async function settle(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}

function fakeVideo(options: { currentSrc?: string; frames?: () => number } = {}): HTMLVideoElement {
  const video = document.createElement("video");
  Object.defineProperty(video, "videoWidth", { value: 1290 });
  Object.defineProperty(video, "videoHeight", { value: 720 });
  Object.defineProperty(video, "currentSrc", { value: options.currentSrc ?? "https://media.example.test/ep.m3u8?token=x" });
  (video as unknown as { getVideoPlaybackQuality(): { droppedVideoFrames: number; totalVideoFrames: number } })
    .getVideoPlaybackQuality = () => ({ droppedVideoFrames: 3, totalVideoFrames: options.frames ? options.frames() : 1045 });
  return video;
}

const SOURCE = { size: 100_000_000, duration: 1000 }; // → 平均 800 kbps

describe("formatBandwidth (bit/s → 人类可读)", () => {
  it("bps 直显曾千倍虚高: 62115666 bps 应显示 62.1 Mbps 估计", () => {
    expect(formatBandwidth(62_115_666)).toBe("62.1 Mbps 估计");
    expect(formatBandwidth(3_400_000)).toBe("3.4 Mbps 估计");
    expect(formatBandwidth(339_000)).toBe("339 kbps 估计");
    expect(formatBandwidth(0)).toBe("—");
    expect(formatBandwidth(Number.NaN)).toBe("—");
    expect(formatBandwidth(undefined)).toBe("—");
  });
});

describe("formatBitrate / sourceBitrateKbps (当前码率·原始码率)", () => {
  it("kbps 与 Mbps 分界一致, 无效值诚实 —", () => {
    expect(formatBitrate(800)).toBe("800 kbps");
    expect(formatBitrate(3400)).toBe("3.4 Mbps");
    expect(formatBitrate(0)).toBe("—");
    expect(formatBitrate(Number.NaN)).toBe("—");
    expect(formatBitrate(undefined)).toBe("—");
  });
  it("源平均码率 = size×8÷duration; 元数据缺失不给假值", () => {
    expect(sourceBitrateKbps(SOURCE)).toBe(800);
    expect(sourceBitrateKbps({ size: 100_000_000, duration: 0 })).toBeNull();
    expect(sourceBitrateKbps({ size: 0, duration: 1000 })).toBeNull();
    expect(sourceBitrateKbps(null)).toBeNull();
    expect(sourceBitrateKbps(undefined)).toBeNull();
  });
});

describe("buildSnapshot", () => {
  it("uses already presented segment bytes and the detected audio codec for a bare media playlist", () => {
    const url = "https://media.example.test/ep.m3u8";
    const hls = createPlaybackHls(Hls, { url, origin: window.location.origin, startPosition: 0, automatic: false, rateLimited: () => undefined });
    vi.spyOn(hls, "currentLevel", "get").mockReturnValue(0);
    vi.spyOn(hls, "levels", "get").mockReturnValue([{ bitrate: 0 }] as Hls["levels"]);
    try {
      hls.trigger(Hls.Events.BUFFER_CREATED, { tracks: {
        audio: { codec: "mp4a.40.2" },
      } } as BufferCreatedData);
      hls.trigger(Hls.Events.FRAG_CHANGED, { frag: {
        type: "main", level: 0, sn: 34, duration: 4, stats: { loaded: 2_000_000, loading: { end: 1500 } },
      } } as FragChangedData);
      const snapshot = buildSnapshot(fakeVideo(), hls, { fpsValue: null }, SOURCE);
      expect(snapshot.currentBitrate).toBe("4.0 Mbps");
      expect(snapshot.audioDataRate).toBe("mp4a.40.2");
      expect(snapshot.sourceBitrate).toBe("800 kbps");

      hls.trigger(Hls.Events.BUFFER_CREATED, { tracks: {
        video: { codec: "avc1.42c020" },
      } } as BufferCreatedData);
      vi.spyOn(hls, "currentLevel", "get").mockReturnValue(1);
      vi.spyOn(hls, "levels", "get").mockReturnValue([
        { bitrate: 1_700_000, videoCodec: "avc1.42c020" },
        { bitrate: 3_400_000, videoCodec: "avc1.42c028" },
      ] as Hls["levels"]);
      const upgraded = buildSnapshot(fakeVideo(), hls, { fpsValue: null }, SOURCE);
      expect(upgraded.mime).toContain("avc1.42c028");
      expect(upgraded.currentBitrate).toBe("3.4 Mbps");
    } finally {
      hls.destroy();
    }
  });

  it("原生直连: 无源信息时当前/原始码率诚实 —; 修复 /api/video 被当扩展名直显", () => {
    const snapshot = buildSnapshot(fakeVideo({ currentSrc: "https://media.example.test/api/video?bangumi_id=7" }), null, { fpsValue: null });
    expect(snapshot.nativeSource).toBe(true);
    expect(snapshot.playerType).toBe("原生直连");
    expect(snapshot.resolution).toBe("1290 × 720");
    expect(snapshot.currentBitrate).toBe("—");
    expect(snapshot.sourceBitrate).toBe("—");
    expect(snapshot.mime).toBe("—");
    expect(snapshot.segments).toBe("—");
    expect(snapshot.networkActivity).toBe("—");
    expect(snapshot.videoHost).toBe("media.example.test");
    expect(snapshot.fps).toContain("1045 帧");
  });

  it("原生直连 + 源元数据: 当前码率=原始码率=源文件平均(不再恒 —)", () => {
    const snapshot = buildSnapshot(fakeVideo({ currentSrc: "https://media.example.test/ep.mp4" }), null, { fpsValue: null }, SOURCE);
    expect(snapshot.currentBitrate).toBe("800 kbps");
    expect(snapshot.sourceBitrate).toBe("800 kbps");
    expect(snapshot.currentBitrateKbps).toBe(800);
    expect(snapshot.mime).toBe("MP4");
  });

  it("HLS: 当前码率取正在播放档位声明码率, 原始码率来自源元数据", () => {
    const hls = {
      currentLevel: 0,
      levels: [{ bitrate: 3_400_000, videoCodec: "avc1.640028", audioCodec: "mp4a.40.2" }],
      url: "https://media.example.test/master.m3u8",
      bandwidthEstimate: 5_200_000,
    } as unknown as Parameters<typeof buildSnapshot>[1];
    const snapshot = buildSnapshot(fakeVideo(), hls, { fpsValue: 29.7 }, SOURCE);
    expect(snapshot.nativeSource).toBe(false);
    expect(snapshot.currentBitrate).toBe("3.4 Mbps");
    expect(snapshot.currentBitrateKbps).toBe(3400);
    expect(snapshot.sourceBitrate).toBe("800 kbps");
    expect(snapshot.networkActivity).toBe("5.2 Mbps 估计");
    expect(snapshot.mime).toContain('codecs="avc1.640028,mp4a.40.2"');
    expect(snapshot.segments).toContain("正在播放 #0");
    expect(snapshot.fps).toContain("30 fps");
    expect(snapshot.fps).toContain("1045 帧");
  });

  it("起播前(currentLevel=-1)或 level.bitrate 缺失: 当前码率 —, Segments 显示等待起播", () => {
    const hls = { currentLevel: -1, levels: [{ bitrate: 0 }], url: "https://x/master.m3u8", bandwidthEstimate: 0 } as unknown as Parameters<typeof buildSnapshot>[1];
    const snapshot = buildSnapshot(fakeVideo(), hls, { fpsValue: null }, SOURCE);
    expect(snapshot.currentBitrate).toBe("—");
    expect(snapshot.segments).toContain("等待起播");
    expect(snapshot.segments).not.toContain("#-1");
    expect(snapshot.networkActivity).toBe("—");
  });
});

describe("统计面板渲染", () => {
  it("原生直连注明码率口径; 当前码率/原始码率在位且 Speed 已删除", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const fake = fakeVideo({ currentSrc: "https://media.example.test/ep.mp4" });
    const host = document.createElement("div"), root = createRoot(host);
    try {
      await settle(() => root.render(<VideoStatsPanel getVideo={() => fake} getHls={() => null} source={SOURCE} onClose={() => {}} />));
      const text = document.body.textContent || "";
      expect(text).toContain("原生直连播放：无分片统计");
      expect(text).toContain("1290 × 720");
      expect(text).toContain("当前码率");
      expect(text).toContain("原始码率");
      expect(text).toContain("800 kbps");
      expect(text).not.toContain("Speed");
      expect(document.querySelector(".stats-canvas")?.getAttribute("aria-label")).toBe("当前码率曲线");
      expect(document.querySelector("[data-testid=stats-log]")).not.toBeNull();
      expect(Array.from(document.querySelectorAll("button")).some((button) => button.textContent === "Copy 日志")).toBe(true);
      expect(Array.from(document.querySelectorAll("button")).some((button) => button.textContent === "Download 日志")).toBe(true);
    } finally { await settle(() => root.unmount()); }
  });

  it("采样周期推进: 帧差分产生实测 fps, 日志行带当前码率", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.useFakeTimers();
    // 帧数按模拟时钟推进(30fps): 不与采样调用次数耦合, 帧差分才可断言。
    const clockStart = Date.now();
    const fakeHls = {
      currentLevel: 0,
      levels: [{ bitrate: 3_000_000 }],
      url: "https://media.example.test/master.m3u8",
      bandwidthEstimate: 2_000_000,
    } as unknown as Parameters<typeof buildSnapshot>[1];
    const fake = fakeVideo({ frames: () => 1045 + Math.floor((Math.max(0, Date.now() - clockStart) / 1000) * 30) });
    const host = document.createElement("div"), root = createRoot(host);
    try {
      await settle(() => root.render(<VideoStatsPanel getVideo={() => fake} getHls={() => fakeHls} source={SOURCE} onClose={() => {}} />));
      // 首个 tick 建立基线; 时钟推进 1s、帧数 +30 → fps 30。
      vi.setSystemTime(clockStart + 1000);
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      const text = document.body.textContent || "";
      expect(text).toContain("30 fps");
      expect(text).toContain("码率 3.0 Mbps · 丢帧");
      expect(text).not.toContain("Speed");
    } finally {
      vi.useRealTimers();
      await settle(() => root.unmount());
    }
  });
});
