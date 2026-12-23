import { describe, expect, it } from "vitest";
import { fullscreenPresentation, nextEpisodeAfter, playbackMediaKey, shouldRotatePlayer, toggledPlaybackIntent } from "./playerLayout";

describe("mobile player orientation", () => {
  it("rotates only a portrait mobile viewport", () => {
    expect(shouldRotatePlayer(390, 844, true)).toBe(true);
    expect(shouldRotatePlayer(844, 390, true)).toBe(false);
    expect(shouldRotatePlayer(390, 844, false)).toBe(false);
  });

  it("rejects invalid viewport dimensions", () => {
    expect(shouldRotatePlayer(Number.NaN, 844, true)).toBe(false);
  });

  it("uses browser fullscreen on desktop without changing mobile soft fullscreen", () => {
    expect(fullscreenPresentation(false, true)).toBe("native");
    expect(fullscreenPresentation(true, true)).toBe("soft");
    expect(fullscreenPresentation(false, false)).toBe("soft");
  });

  it("remounts media when an episode or file changes", () => {
    expect(playbackMediaKey(8, 1, 0)).toBe("8:1:0");
    expect(playbackMediaKey(8, 1, 0, "tv")).toBe(playbackMediaKey(8, 1, 0));
    expect(playbackMediaKey(8, 1, 0, "sp")).not.toBe(playbackMediaKey(8, 1, 0));
    expect(playbackMediaKey(8, 2, 0)).not.toBe(playbackMediaKey(8, 1, 0));
    expect(playbackMediaKey(8, 2, 1)).not.toBe(playbackMediaKey(8, 2, 0));
  });

  it("advances only to the immediately following playable episode", () => {
    const episodes = [
      { episode: 1, playable: true },
      { episode: 2, playable: true },
      { episode: 3, playable: false },
    ];
    expect(nextEpisodeAfter(episodes, 1)?.episode).toBe(2);
    expect(nextEpisodeAfter(episodes, 2)).toBeUndefined();
    expect(nextEpisodeAfter(episodes, 99)).toBeUndefined();
  });

  it("follows season order when only one episode has an absolute alias", () => {
    const episodes = [
      { episode: 10, display_episode: 10, playable: true },
      { episode: 83, display_episode: 11, playable: true },
      { episode: 12, display_episode: 12, playable: true },
    ];
    expect(nextEpisodeAfter(episodes, 10)?.episode).toBe(83);
    expect(nextEpisodeAfter(episodes, 83)?.episode).toBe(12);
  });

  it("allows a loading playback request to be canceled without a stale resume", () => {
    expect(toggledPlaybackIntent(false, true, true)).toBe(true);
    expect(toggledPlaybackIntent(true, true, true)).toBe(false);
    expect(toggledPlaybackIntent(false, false, false)).toBe(false);
    expect(toggledPlaybackIntent(false, false, true)).toBe(true);
  });
});
