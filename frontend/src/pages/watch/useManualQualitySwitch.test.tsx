// @vitest-environment happy-dom
import { act, createElement, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { lateDefaultSubtitleWithMode } from "../../lib/subtitleMode";
import { prepareManualQualityHandoff } from "./manualQualityHandoff";
import { useManualQualitySwitch } from "./useManualQualitySwitch";

describe("lateDefaultSubtitleWithMode", () => {
  it("never picks bitmap image subtitles for late VTT track attachment", () => {
    const picked = lateDefaultSubtitleWithMode(
      [
        { id: "pgs-zh", language: "简体中文", render_mode: "burn", image: true },
        { id: "ass-en", language: "English", render_mode: "burn", image: false },
      ],
      false,
    );
    expect(picked).toEqual({
      item: { id: "ass-en", language: "English", render_mode: "burn", image: false },
      renderMode: "track",
    });
    expect(
      lateDefaultSubtitleWithMode(
        [{ id: "only-pgs", language: "简体中文", render_mode: "burn", image: true }],
        false,
      ),
    ).toBeUndefined();
  });
});

describe("useManualQualitySwitch", () => {
  let root: Root;
  let host: HTMLDivElement;
  let apiRef: ReturnType<typeof useManualQualitySwitch>;

  beforeEach(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
      await Promise.resolve();
    });
    host.remove();
    vi.unstubAllGlobals();
  });

  it("ignores rapid duplicate lock clicks instead of falling through to a full attach", async () => {
    let resolveLock!: () => void;
    const lock = vi.fn(() => new Promise<void>((resolve) => { resolveLock = resolve; }));
    const persist = vi.fn();
    const attach = vi.fn(() => Promise.resolve(true));

    function Harness() {
      const api = useManualQualitySwitch("show:1:0", {
        read: () => ({ video: null, hls: null, attempt: 1, busy: false, playing: false }),
        prepare: () => ({
          position: () => 0,
          bangumiId: 1,
          episode: 1,
          file: 0,
          subtitle: null,
          duration: 1400,
          weak: false,
          stop: vi.fn(),
        }),
        profile: () => "p720",
        alreadyPlaying: () => false,
        actualHeight: 720,
        lock,
        persist,
        select: vi.fn(),
        attach,
        failed: vi.fn(),
      });
      useEffect(() => { apiRef = api; }, [api]);
      return null;
    }

    await act(async () => {
      root.render(createElement(Harness));
      await Promise.resolve();
    });

    const first = apiRef.change(720);
    const second = apiRef.change(720);
    await second;
    expect(lock).toHaveBeenCalledTimes(1);
    expect(attach).not.toHaveBeenCalled();

    resolveLock();
    await first;
    expect(persist).toHaveBeenCalledWith(720);
  });

  it("prepares a quality handoff for the chosen special episode file version", async () => {
    const sourceVersion = "a".repeat(64);
    const video = document.createElement("video");
    Object.defineProperty(video, "paused", { value: false });
    const fetcher = vi.fn((url: string, options?: RequestInit) => {
      expect(url).toBe("/api/transcode/start");
      expect(options?.method).toBe("POST");
      return Promise.resolve(new Response(JSON.stringify({
        key: "b".repeat(64), status: "ready", ready: true, playlist_url: "/test/index.m3u8",
        source: { start_time: 16, duration: 100 }, quality: { height: 720 }, transcoded_until: 90,
      }), { headers: { "Content-Type": "application/json" } }));
    });
    vi.stubGlobal("fetch", fetcher);
    const commit = vi.fn(() => Promise.resolve(true));
    const stop = vi.fn();
    const position = vi.fn(() => 25).mockReturnValueOnce(10);

    expect(await prepareManualQualityHandoff({
      bangumiId: 1, episode: 1, episodeKind: "sp", file: 1, sourceVersion, height: 720, profile: "p720",
      subtitle: null, video, signal: new AbortController().signal, duration: 100, current: () => true,
      position, weak: false, stop, commit,
    })).toBe(true);
    const body = fetcher.mock.calls[0][1]?.body;
    if (typeof body !== "string") throw new Error("expected a JSON transcode request");
    expect(JSON.parse(body)).toMatchObject({
      episode: 1, episode_kind: "sp", file: 1, source_version: sourceVersion, start_time: 16,
    });
    expect(commit).toHaveBeenCalledWith(expect.objectContaining({
      position: 25, prepared: expect.objectContaining({ sourceVersion }),
    }));
    expect(stop).not.toHaveBeenCalled();
  });
});
