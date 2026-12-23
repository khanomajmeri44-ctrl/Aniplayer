// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SongRecognitionBadge, { activeSongSegment, SONG_BADGE_AUTO_DISMISS_MS } from "./SongRecognitionBadge";
import type { AcousticSegment } from "../types";

const SAMPLE_SEGMENTS: AcousticSegment[] = [
  {
    kind: "op",
    start: 60,
    end: 150,
    confidence: 0.96,
    source: "cross_episode",
    song: {
      song_id: 28151022,
      title: "鳥の詩",
      artists: "Lia",
      album: "AIR",
      cover_url: "",
      netease_url: "https://music.163.com/#/song?id=28151022",
    },
  },
  {
    kind: "lyric",
    start: 800,
    end: 870,
    confidence: 0.85,
    source: "vocal_dsp",
    song: {
      song_id: 29550256,
      title: "エレメンタリオで会いましょう!",
      artists: "BRILLIANT4",
      album: "",
      cover_url: "",
      netease_url: "https://music.163.com/#/song?id=29550256",
    },
  },
];

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("SongRecognitionBadge", () => {
  it("matches active song segment by current playback time", () => {
    expect(activeSongSegment(SAMPLE_SEGMENTS, 30)).toBeNull();
    expect(activeSongSegment(SAMPLE_SEGMENTS, 95)?.song.title).toBe("鳥の詩");
    expect(activeSongSegment(SAMPLE_SEGMENTS, 820)?.kind).toBe("lyric");
  });

  it("renders Liquid Glass pill with NetEase link, stops click propagation and supports dismiss", () => {
    const parentClicks = vi.fn();
    act(() => {
      root.render(
        createElement(
          "div",
          { onClick: parentClicks },
          createElement(SongRecognitionBadge, { segments: SAMPLE_SEGMENTS, currentTime: 90, enabled: true }),
        ),
      );
    });

    const badge = host.querySelector<HTMLElement>(".song-liquid-badge");
    expect(badge).not.toBeNull();
    expect(badge?.textContent).toContain("OP");
    expect(badge?.textContent).toContain("鳥の詩");
    expect(badge?.textContent).toContain("Lia");
    const link = badge?.querySelector<HTMLAnchorElement>("a.song-liquid-link");
    expect(link?.getAttribute("href")).toBe("https://music.163.com/#/song?id=28151022");

    // Clicking the badge must not bubble up to toggle video play/pause
    act(() => { badge!.click(); });
    expect(parentClicks).not.toHaveBeenCalled();

    // Dismiss button hides current segment without bubbling
    const close = badge?.querySelector<HTMLButtonElement>("button.song-liquid-close");
    act(() => { close!.click(); });
    expect(parentClicks).not.toHaveBeenCalled();
    expect(host.querySelector(".song-liquid-badge")).toBeNull();
  });

  it("renders marquee scrolling title track and auto-dismisses after default 10 seconds", () => {
    expect(SONG_BADGE_AUTO_DISMISS_MS).toBe(10_000);
    vi.useFakeTimers();
    try {
      act(() => {
        root.render(
          createElement(SongRecognitionBadge, { segments: SAMPLE_SEGMENTS, currentTime: 90, enabled: true }),
        );
      });
      expect(host.querySelector(".song-liquid-marquee-track")).not.toBeNull();
      expect(host.querySelector(".song-liquid-badge")).not.toBeNull();

      act(() => {
        vi.advanceTimersByTime(SONG_BADGE_AUTO_DISMISS_MS - 500);
      });
      expect(host.querySelector(".song-liquid-badge")).not.toBeNull();

      act(() => {
        vi.advanceTimersByTime(500);
      });
      expect(host.querySelector(".song-liquid-badge")).toBeNull();

      // Entering a different song segment opens the badge again for another 6s window
      act(() => {
        root.render(
          createElement(SongRecognitionBadge, { segments: SAMPLE_SEGMENTS, currentTime: 820, enabled: true }),
        );
      });
      expect(host.querySelector(".song-liquid-badge")?.textContent).toContain("插入曲");
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not expire auto-dismiss timer while playback is paused", () => {
    vi.useFakeTimers();
    try {
      act(() => {
        root.render(
          createElement(SongRecognitionBadge, {
            segments: SAMPLE_SEGMENTS,
            currentTime: 90,
            enabled: true,
            isPlaying: false,
          }),
        );
      });
      expect(host.querySelector(".song-liquid-badge")).not.toBeNull();

      act(() => {
        vi.advanceTimersByTime(SONG_BADGE_AUTO_DISMISS_MS * 2);
      });
      expect(host.querySelector(".song-liquid-badge")).not.toBeNull();

      act(() => {
        root.render(
          createElement(SongRecognitionBadge, {
            segments: SAMPLE_SEGMENTS,
            currentTime: 90,
            enabled: true,
            isPlaying: true,
          }),
        );
      });
      act(() => {
        vi.advanceTimersByTime(SONG_BADGE_AUTO_DISMISS_MS);
      });
      expect(host.querySelector(".song-liquid-badge")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("supports custom autoDismissSec (5s) and never auto-dismissing when set to 0", () => {
    vi.useFakeTimers();
    try {
      // Custom 5s
      act(() => {
        root.render(
          createElement(SongRecognitionBadge, {
            segments: SAMPLE_SEGMENTS,
            currentTime: 90,
            enabled: true,
            autoDismissSec: 5,
          }),
        );
      });
      act(() => { vi.advanceTimersByTime(4_500); });
      expect(host.querySelector(".song-liquid-badge")).not.toBeNull();
      act(() => { vi.advanceTimersByTime(500); });
      expect(host.querySelector(".song-liquid-badge")).toBeNull();

      // Never auto-dismiss (0) on next segment
      act(() => {
        root.render(
          createElement(SongRecognitionBadge, {
            segments: SAMPLE_SEGMENTS,
            currentTime: 820,
            enabled: true,
            autoDismissSec: 0,
          }),
        );
      });
      act(() => { vi.advanceTimersByTime(600_000); });
      expect(host.querySelector(".song-liquid-badge")).not.toBeNull();
      expect(host.querySelector(".song-liquid-badge")?.textContent).toContain("插入曲");
    } finally {
      vi.useRealTimers();
    }
  });
});
