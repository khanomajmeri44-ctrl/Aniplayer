import { describe, expect, it } from "vitest";
import { episodeDisplayNumber, episodeDisplayNumberOf, episodeEntryKey, episodeRange } from "./episodeNumber";
import { firstPlayableTarget } from "../pages/DetailPage";
import { installmentResumeTarget } from "../pages/WatchPage";
import type { EpisodeMedia } from "../types";

describe("season display preserves playback identity", () => {
  const media: EpisodeMedia[] = [{ episode: 83, display_episode: 11, official_episode: 11,
    name: "重逢", status: "complete", playable: true, file: 0, kind: "tv" }];

  it("displays the local number but resumes the original saved episode", () => {
    const progress = { "7:83:0": { bangumi_id: 7, episode: 83, file: 0, position: 420, duration: 1440, updated_at: 1 } };
    expect(episodeDisplayNumber(media[0])).toBe(11);
    expect(installmentResumeTarget(media, progress, 7)).toMatchObject({ episode: 83, file: 0 });
    expect(firstPlayableTarget([], media)).toEqual({ episode: 83, file: 0 });
  });

  it("preserves decimals and falls back safely for older cached responses", () => {
    expect(episodeDisplayNumber({ episode: 11.5 })).toBe(11.5);
    expect(episodeDisplayNumber({ episode: 83, display_episode: NaN })).toBe(83);
    expect(episodeDisplayNumber(undefined, 83)).toBe(83);
  });

  it("resolves bulk-dialog raw numbers to season display numbers", () => {
    const statuses = [
      { episode: 10, display_episode: 10 },
      { episode: 83, display_episode: 11 },
      { episode: 12, display_episode: 12 },
    ];
    expect(episodeDisplayNumberOf(statuses, 83)).toBe(11);
    expect(episodeDisplayNumberOf(statuses, 12)).toBe(12);
    // 未知集号与旧缓存（无 display_episode 字段）安全回退原始集号。
    expect(episodeDisplayNumberOf(statuses, 99)).toBe(99);
    expect(episodeDisplayNumberOf([{ episode: 7 }], 7)).toBe(7);
    expect(episodeDisplayNumberOf(undefined, 5)).toBe(5);
  });

  it("keeps TV and SP entries with the same episode number distinct", () => {
    expect(episodeEntryKey({ kind: "tv", episode: 1, file: 0 })).not.toBe(episodeEntryKey({ kind: "sp", episode: 1, file: 0 }));
    expect(episodeEntryKey({ kind: "tv", episode: 1, file: 0 })).toBe(episodeEntryKey({ kind: "tv", episode: 1, file: 0 }));
    expect(episodeEntryKey({ episode: 1 })).toBe("tv:1:0");
  });
});

it("renders a combined file as one season range and preserves zero", () => {
  expect(episodeRange({ episode: 26, display_episode: 1, episode_end: 28 })).toBe("1–3");
  expect(episodeRange({ episode: 1, episode_end: 1 })).toBeNull();
  expect(episodeDisplayNumber({ episode: 0 }, 1)).toBe(0);
});
