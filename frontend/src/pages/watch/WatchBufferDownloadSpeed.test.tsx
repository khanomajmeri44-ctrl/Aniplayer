// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import type Hls from "hls.js";
import { WatchBufferDownloadSpeed } from "./WatchBufferDownloadSpeed";

it("updates from in-flight media bytes and clears the rate when the engine changes or detaches", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "performance"] });
  const host = document.createElement("div");
  const root = createRoot(host);
  const video = { loaded: 400_000, aborted: false, loading: { start: 0, end: 0 } };
  const audio = { loaded: 20_000, aborted: false, loading: { start: 0, end: 0 } };
  const subtitle = { loaded: 0, aborted: false, loading: { start: 0, end: 0 } };
  const flight = (stats: typeof video) => ({ frag: { loader: { stats } } });
  const hlsRef = { current: { inFlightFragments: {
    main: flight(video), audio: flight(audio), subtitle: flight(subtitle),
  } } as unknown as Pick<Hls, "inFlightFragments"> | null };
  const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  try {
    await act(async () => { root.render(<WatchBufferDownloadSpeed hlsRef={hlsRef} />); await Promise.resolve(); });
    expect(host.textContent).toContain("等待视频数据");
    video.loaded += 450_000; audio.loaded += 50_000; subtitle.loaded += 9_000_000;
    await tick();
    expect(host.textContent).toContain("下载 500 KB/s");
    video.loaded += 1_600_000;
    await tick();
    expect(host.textContent).toContain("下载 1.6 MB/s");
    await tick();
    expect(host.textContent).toContain("下载 0 KB/s");
    video.loaded += 200_000; video.loading.end = 3_500;
    await tick();
    expect(host.textContent).toContain("下载 200 KB/s");
    const next = { loaded: 4_000_000, aborted: false, loading: { start: 0, end: 0 } };
    hlsRef.current = { inFlightFragments: { main: flight(next) } } as unknown as Pick<Hls, "inFlightFragments">;
    await tick();
    expect(host.textContent).toContain("等待视频数据");
    next.loaded += 50_000;
    await tick();
    expect(host.textContent).toContain("下载 50 KB/s");
    hlsRef.current = null;
    await tick();
    // 引擎未挂载时不误报「实时速度不可用」，保持安静清空
    expect(host.textContent).toBe("");
    expect(host.textContent).not.toContain("实时速度不可用");
  } finally {
    await act(async () => { root.unmount(); await Promise.resolve(); });
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});

it("measures direct <video> download speed from buffered growth and ResourceTiming without showing unavailable", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "performance"] });
  const host = document.createElement("div");
  const root = createRoot(host);
  const videoEl = document.createElement("video");
  let bufEnd = 10;
  let networkState = 2; // NETWORK_LOADING
  Object.defineProperties(videoEl, {
    currentSrc: { configurable: true, get: () => "https://ani.example/api/video?id=1" },
    duration: { configurable: true, get: () => 1000 },
    currentTime: { configurable: true, get: () => 5 },
    networkState: { configurable: true, get: () => networkState },
    buffered: {
      configurable: true,
      get: () => ({ length: 1, start: () => 0, end: () => bufEnd }),
    },
  });
  const resourceEntries: Partial<PerformanceResourceTiming>[] = [];
  const getEntriesSpy = vi.spyOn(performance, "getEntriesByType").mockImplementation(
    (type: string) => (type === "resource" ? (resourceEntries as PerformanceEntryList) : []),
  );
  const hlsRef = { current: null };
  const videoRef = { current: videoEl };
  const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  try {
    // 500 MB / 1000s = 500 KB/s average bitrate
    await act(async () => {
      root.render(
        <WatchBufferDownloadSpeed
          hlsRef={hlsRef}
          videoRef={videoRef}
          fileSizeBytes={500_000_000}
          durationSeconds={1000}
        />,
      );
      await Promise.resolve();
    });
    expect(host.textContent).toContain("等待视频数据");
    expect(host.textContent).not.toContain("实时速度不可用");

    // Buffered grows by 4s in 1s -> 4 * 500 KB/s = 2.0 MB/s
    bufEnd = 14;
    await tick();
    expect(host.textContent).toContain("下载 2.0 MB/s");

    // Completed Range request via PerformanceResourceTiming -> exact bytes/s (800 KB in 500ms = 1.6 MB/s)
    resourceEntries.push({
      name: "https://ani.example/api/video?id=1",
      startTime: 1200,
      responseStart: 1300,
      responseEnd: 1800,
      transferSize: 800_000,
    });
    await tick();
    expect(host.textContent).toContain("下载 1.6 MB/s");

    // Stalled direct stream (no new resource entries, no buffer growth while NETWORK_LOADING)
    await tick();
    expect(host.textContent).toContain("等待视频数据");
    await tick();
    expect(host.textContent).toContain("下载 0 KB/s");

    // Even when networkState drops to idle, never displays 「实时速度不可用」
    networkState = 1;
    await tick();
    expect(host.textContent).not.toContain("实时速度不可用");
  } finally {
    getEntriesSpy.mockRestore();
    await act(async () => { root.unmount(); await Promise.resolve(); });
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});
