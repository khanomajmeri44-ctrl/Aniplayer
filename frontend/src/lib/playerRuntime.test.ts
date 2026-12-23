import { describe, expect, it, vi } from "vitest";

import {
  attachNativeHls,
  clearAbortedNativeSource,
  localProgressBucket,
  playbackClientId,
  rangeCommitHandlers,
  releaseBurnSubtitleLease,
  seekAheadOfTranscodeFrontier,
  sendTranscodeStop,
  shouldPersistProgress,
  subtitleTrackUrl,
  transcodeLeaseAlive,
} from "./playerRuntime";

function nativeMediaHarness() {
  const listeners = new Map<string, EventListener>();
  const video = {
    src: "",
    addEventListener: vi.fn((type: "loadedmetadata" | "error", listener: EventListener) => {
      listeners.set(type, listener);
    }),
    removeEventListener: vi.fn((type: "loadedmetadata" | "error", listener: EventListener) => {
      if (listeners.get(type) === listener) listeners.delete(type);
    }),
  };
  return { listeners, video };
}

describe("transcode playback leases", () => {
  it("creates a server-safe unique client id", () => {
    expect(playbackClientId()).toMatch(/^[A-Za-z0-9._:-]{8,128}$/);
    expect(playbackClientId()).not.toBe(playbackClientId());
  });

  it("uses a queued beacon for keepalive cleanup", () => {
    const sendBeacon = vi.fn(() => true);
    const fetch = vi.fn<typeof globalThis.fetch>();
    sendTranscodeStop(
      { key: "transcode-1", clientId: "client-1" },
      true,
      { sendBeacon, fetch },
    );
    expect(sendBeacon).toHaveBeenCalledTimes(1);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("uses fetch directly for normal in-page cleanup", () => {
    const sendBeacon = vi.fn(() => true);
    const fetch = vi.fn<typeof globalThis.fetch>(() => Promise.resolve(new Response()));
    sendTranscodeStop(
      { key: "transcode-1", clientId: "client-1" },
      false,
      { sendBeacon, fetch },
    );
    expect(sendBeacon).not.toHaveBeenCalled();
    expect(fetch).toHaveBeenCalledWith("/api/transcode/stop", expect.objectContaining({ keepalive: false }));
  });

  it("does not send a request when there is no active lease", () => {
    const sendBeacon = vi.fn(() => true);
    const fetch = vi.fn<typeof globalThis.fetch>();
    sendTranscodeStop(null, true, { sendBeacon, fetch });
    expect(sendBeacon).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("default transport binds fetch to globalThis（this 绑定回归）", async () => {
    // 浏览器探针 r12-r16 证实：transport 对象以方法形式调用原生 fetch
    // （this=transport）时 Chrome 抛 "Illegal invocation"，被
    // .catch 静默吞掉——stop 请求从未离开页面。用与 Chrome 同语义的
    // brand-checked fetch 复现：this 不是 globalThis 必须抛错。
    const realFetch = globalThis.fetch;
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    globalThis.fetch = function (this: unknown, input: RequestInfo | URL, init?: RequestInit) {
      if (this !== globalThis) {
        return Promise.reject(new TypeError("Illegal invocation"));
      }
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      calls.push({ url, init });
      return Promise.resolve(new Response(null, { status: 200 }));
    };
    try {
      sendTranscodeStop({ key: "transcode-default-transport", clientId: "client-1" }, false);
      await Promise.resolve();
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(calls).toHaveLength(1);
      expect(calls[0].url).toBe("/api/transcode/stop");
      expect(calls[0].init).toMatchObject({ method: "POST", keepalive: false });
      const body = calls[0].init?.body;
      expect(typeof body).toBe("string");
      if (typeof body !== "string") throw new TypeError("Expected a JSON string request body");
      expect(JSON.parse(body)).toEqual({ key: "transcode-default-transport", client_id: "client-1" });
    } finally {
      globalThis.fetch = realFetch;
    }
  });

  it("falls back to keepalive fetch when the beacon queue rejects the request", () => {
    const sendBeacon = vi.fn(() => false);
    const fetch = vi.fn<typeof globalThis.fetch>(() => Promise.resolve(new Response()));
    sendTranscodeStop(
      { key: "transcode-1", clientId: "client-1" },
      true,
      { sendBeacon, fetch },
    );
    expect(sendBeacon).toHaveBeenCalledTimes(1);
    expect(fetch).toHaveBeenCalledWith("/api/transcode/stop", expect.objectContaining({
      method: "POST",
      keepalive: true,
      credentials: "same-origin",
    }));
  });

  it("falls back to keepalive fetch when Beacon throws", () => {
    const sendBeacon = vi.fn(() => { throw new TypeError("queue unavailable"); });
    const fetch = vi.fn<typeof globalThis.fetch>(() => Promise.resolve(new Response()));
    sendTranscodeStop(
      { key: "transcode-1", clientId: "client-1" },
      true,
      { sendBeacon, fetch },
    );
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("stops the active burn-subtitle transcode and clears its reference", () => {
    const stopTranscode = vi.fn();
    const lease = { key: "transcode-1", clientId: "client-1" };
    expect(releaseBurnSubtitleLease(lease, stopTranscode)).toBeNull();
    expect(stopTranscode).toHaveBeenCalledWith(lease, true);
  });
});

describe("native HLS lifecycle", () => {
  it("cleans media listeners after metadata is ready", async () => {
    const { listeners, video } = nativeMediaHarness();
    const ready = attachNativeHls(video, "/stream/index.m3u8");
    expect(video.src).toBe("/stream/index.m3u8");
    listeners.get("loadedmetadata")?.(new Event("loadedmetadata"));
    await expect(ready).resolves.toBeUndefined();
    expect(listeners.size).toBe(0);
    expect(video.removeEventListener).toHaveBeenCalledTimes(2);
  });

  it("cleans media listeners after a native playback error", async () => {
    const { listeners, video } = nativeMediaHarness();
    const ready = attachNativeHls(video, "/stream/index.m3u8");
    listeners.get("error")?.(new Event("error"));
    await expect(ready).rejects.toThrow("浏览器无法加载兼容视频流");
    expect(listeners.size).toBe(0);
  });

  it("clears an aborted native source but leaves a newer replacement intact", () => {
    const video = { src: "/stream/index.m3u8", getAttribute: vi.fn(() => "/stream/index.m3u8"), removeAttribute: vi.fn(), load: vi.fn() };
    clearAbortedNativeSource(video, "/stream/index.m3u8");
    expect(video.removeAttribute).toHaveBeenCalledWith("src");
    expect(video.load).toHaveBeenCalledOnce();
    video.getAttribute.mockReturnValue("/stream/newer.m3u8");
    video.removeAttribute.mockClear();
    video.load.mockClear();
    clearAbortedNativeSource(video, "/stream/index.m3u8");
    expect(video.removeAttribute).not.toHaveBeenCalled();
    expect(video.load).not.toHaveBeenCalled();
  });
});

describe("watch progress persistence", () => {
  it("does not overwrite server progress before playback starts", () => {
    expect(shouldPersistProgress(false, 0)).toBe(false);
    expect(shouldPersistProgress(false, Number.NaN)).toBe(false);
  });

  it("saves played or explicitly non-zero positions", () => {
    expect(shouldPersistProgress(true, 0)).toBe(true);
    expect(shouldPersistProgress(true, Number.NaN)).toBe(true);
    expect(shouldPersistProgress(false, 120)).toBe(true);
  });

  it("maps time updates into stable five-second local-storage buckets", () => {
    expect(localProgressBucket(0)).toBe(0);
    expect(localProgressBucket(4.99)).toBe(0);
    expect(localProgressBucket(5)).toBe(1);
    expect(localProgressBucket(12.5)).toBe(2);
    expect(localProgressBucket(Number.NaN)).toBeNull();
  });
});

describe("commit-on-release controls", () => {
  it("applies the latest draft once across pointer release and the following blur", () => {
    const apply = vi.fn();
    let draft = 1.5;
    const handlers = rangeCommitHandlers(() => draft, apply);
    handlers.onPointerUp();
    handlers.onBlur();
    expect(apply).toHaveBeenCalledTimes(1);
    expect(apply).toHaveBeenCalledWith(1.5);

    draft = 1.6;
    handlers.onKeyUp();
    expect(apply).toHaveBeenNthCalledWith(2, 1.6);
  });

  it("builds the VTT endpoint from committed subtitle adjustments", () => {
    const url = subtitleTrackUrl({
      bangumiId: 12,
      episode: 1,
      file: 0,
      subtitleId: "中文字幕",
      offset: -1.5,
      sourceStartTime: 12.5,
      line: 80,
      size: 120,
    });
    expect(url).toContain("subtitle=%E4%B8%AD%E6%96%87%E5%AD%97%E5%B9%95");
    expect(url).toContain("offset=-1.5");
    expect(url).toContain("source_start=12.500");
    expect(url).toContain("line=80");
    expect(url).toContain("size=120");
  });

  it("keeps a committed subtitle URL stable while only the draft changes", () => {
    const committed = {
      bangumiId: 12,
      episode: 1,
      file: 0,
      subtitleId: "chn-ass",
      offset: 0,
      sourceStartTime: 0,
      line: 90,
      size: 100,
    };
    const before = subtitleTrackUrl(committed);
    let draftOffset = 0;
    for (let step = 1; step <= 10; step += 1) draftOffset = step / 10;
    expect(subtitleTrackUrl(committed)).toBe(before);
    const handlers = rangeCommitHandlers(() => draftOffset, (value) => { committed.offset = value; });
    handlers.onPointerUp();
    expect(subtitleTrackUrl(committed)).toContain("offset=1");
  });
});

describe("transcode lease liveness", () => {
  it("treats running, queued and finished encodes as alive", () => {
    expect(transcodeLeaseAlive({ status: "running", ready: false })).toBe(true);
    expect(transcodeLeaseAlive({ status: "queued", ready: false })).toBe(true);
    expect(transcodeLeaseAlive({ status: "ready", ready: true })).toBe(true);
    expect(transcodeLeaseAlive({ status: "stopped", ready: false })).toBe(false);
    expect(transcodeLeaseAlive({ status: "failed", ready: false })).toBe(false);
    expect(transcodeLeaseAlive({ status: "idle", ready: false })).toBe(false);
    expect(transcodeLeaseAlive({})).toBe(false);
  });
});

describe("transcode encode frontier", () => {
  it("flags seek targets beyond the encoded frontier", () => {
    expect(seekAheadOfTranscodeFrontier(120, 90)).toBe(true);
    expect(seekAheadOfTranscodeFrontier(89.5, 90)).toBe(true);
    expect(seekAheadOfTranscodeFrontier(89, 90)).toBe(false);
    expect(seekAheadOfTranscodeFrontier(120, 0)).toBe(false);
    expect(seekAheadOfTranscodeFrontier(Number.NaN, 90)).toBe(false);
    expect(seekAheadOfTranscodeFrontier(120, Number.NaN)).toBe(false);
  });
});
