import { describe, expect, it } from "vitest";
import { activeEpisodeKind, buildManualMetadataPatch, continueWatchingTarget, firstPlayableTarget, nextImageFallback } from "./DetailPage";
import type { EpisodeMedia, EpisodeStatus, WatchProgress } from "../types";

describe("episode kind tabs", () => {
  it("falls back to TV when the item has no specials", () => {
    expect(activeEpisodeKind("sp", 0)).toBe("tv");
    expect(activeEpisodeKind("sp", 4)).toBe("sp");
    expect(activeEpisodeKind("tv", 4)).toBe("tv");
  });
});

describe("detail playback from scanned media", () => {
  const statuses: EpisodeStatus[] = [{ episode: 1, status: "complete", video_files: [] }];
  it("starts scanned media even when legacy episode file lists are empty", () => {
    const media = [{ episode: 1, kind: "tv", playable: true, file: 2 }] as EpisodeMedia[];
    expect(firstPlayableTarget(statuses, media)).toEqual({ episode: 1, file: 2 });
  });
  it("does not start missing or special episodes", () => {
    const media = [{ episode: 1, kind: "tv", playable: false }, { episode: 2, kind: "sp", playable: true }] as EpisodeMedia[];
    expect(firstPlayableTarget(statuses, media)).toBeNull();
  });
  it("keeps legacy playback while the media request is pending", () => {
    const legacy = [{ episode: 3, status: "complete", video_files: [{ index: 1, name: "3.mkv" }] }] as EpisodeStatus[];
    expect(firstPlayableTarget(legacy)).toEqual({ episode: 3, file: 1 });
    expect(firstPlayableTarget(legacy, [])).toBeNull();
  });
});

describe("episode cover fallback", () => {
  const hero = "/static/monitor-hero.png";

  it("retries a broken thumbnail with the item cover", () => {
    expect(nextImageFallback("/cdn/ep1 thumb.webp", "/cdn/cover.jpg", hero)).toBe("/cdn/cover.jpg");
  });

  it("stops after the placeholder also fails instead of retrying forever", () => {
    expect(nextImageFallback(`https://host${hero}`, hero, hero)).toBeNull();
  });

  it("goes straight to the placeholder when the item cover itself is broken", () => {
    expect(nextImageFallback("/cdn/cover.jpg", "/cdn/cover.jpg", hero)).toBe(hero);
  });
});

describe("continue watching target", () => {
  const playable: EpisodeMedia[] = [
    { episode: 1, kind: "tv", status: "complete", name: "第01话", playable: true, file: 0 },
    { episode: 2, kind: "tv", status: "complete", name: "第02话", playable: true, file: 0 },
    { episode: 3, kind: "tv", status: "complete", name: "第03话", playable: true, file: 0 },
  ];
  const progress = (overrides: Partial<WatchProgress>): WatchProgress => ({
    bangumi_id: 1,
    episode: 2,
    file: 0,
    position: 100,
    duration: 1_200,
    updated_at: 10,
    ...overrides,
  });

  it("keeps resume and next targets within the original episode kind", () => {
    const specials = playable.slice(1).map(row => ({ ...row, kind: "sp" as const, file: 2 }));
    const mixed = [playable[0], specials[0], playable[1], playable[2], specials[1]];
    expect(continueWatchingTarget(progress({ episode_kind: "sp" }), mixed)).toEqual({ episode: 2, file: 2, kind: "sp" });
    expect(continueWatchingTarget(progress({ episode_kind: "sp", completed: true }), mixed)).toEqual({ episode: 3, file: 2, kind: "sp" });
    expect(continueWatchingTarget(progress({ episode: 1, completed: true }), mixed)).toEqual({ episode: 2, file: 0 });
    expect(continueWatchingTarget(undefined, specials)).toEqual({ episode: 2, file: 2, kind: "sp" });
  });

  it("continues an unfinished episode in place", () => {
    expect(continueWatchingTarget(progress({}), playable)).toEqual({ episode: 2, file: 0 });
  });

  it("jumps to the next playable episode when the latest is finished", () => {
    expect(continueWatchingTarget(progress({ completed: true }), playable)).toEqual({ episode: 3, file: 0 });
  });

  it("treats near-end progress as finished and jumps ahead", () => {
    expect(continueWatchingTarget(progress({ episode: 1, position: 59, duration: 60, completed: false }), playable))
      .toEqual({ episode: 2, file: 0 });
  });

  it("keeps the last episode for rewatch when everything is finished", () => {
    expect(continueWatchingTarget(progress({ episode: 3, completed: true }), playable))
      .toEqual({ episode: 3, file: 0 });
  });

  it("falls back to the first playable episode without progress", () => {
    expect(continueWatchingTarget(undefined, playable)).toEqual({ episode: 1, file: 0 });
    expect(continueWatchingTarget(undefined, [])).toBeNull();
  });

  it("falls back to the first playable episode when the latest progress has no playable match", () => {
    expect(continueWatchingTarget(progress({ episode: 99 }), playable)).toEqual({ episode: 1, file: 0 });
  });
});

describe("manual metadata editor patch builder", () => {
  const base = {
    initialTitle: "旧标题",
    initialOriginalTitle: "Old Original",
    initialYear: "2023",
    initialSubjectId: 100,
    title: "旧标题",
    originalTitle: "Old Original",
    year: "2023",
    subject: "100",
    clearSubject: false,
    clearCover: false,
  };

  it("rebinds Bangumi subject without locking unchanged title/original_title/year", () => {
    expect(buildManualMetadataPatch({ ...base, subject: "200" })).toEqual({ bangumi_subject_id: 200 });
  });

  it("clears Bangumi binding without sending unchanged manual fields", () => {
    expect(buildManualMetadataPatch({ ...base, clearSubject: true })).toEqual({ bangumi_subject_id: 0 });
  });

  it("returns an empty patch when nothing changed (e.g. cover-only upload)", () => {
    expect(buildManualMetadataPatch(base)).toEqual({});
  });

  it("sends explicit empty/0 clears only for fields the user cleared", () => {
    expect(buildManualMetadataPatch({ ...base, title: "", year: "" })).toEqual({ title: "", year: 0 });
  });

  it("sends only the edited text fields and clear_cover flag", () => {
    expect(buildManualMetadataPatch({ ...base, title: "新标题", clearCover: true })).toEqual({
      title: "新标题",
      clear_cover: true,
    });
  });
});
