import { describe, expect, it } from "vitest";
import type { BangumiItem } from "../types";
import { catalogBadge, catalogTone, followedByCurrentUser, isMediaLibraryItem, officialCompleted, pendingMovie } from "./catalog";

function item(patch: Partial<BangumiItem> = {}): BangumiItem {
  return {
    id: 1,
    title: "Test",
    status: "missing",
    episode_statuses: [],
    ...patch,
  };
}

describe("catalog business rules", () => {
  it("uses official broadcast progress instead of local files for completion", () => {
    expect(officialCompleted(item({ bangumi_tv: { expected_count: 12, aired_count: 12 } }))).toBe(true);
    expect(officialCompleted(item({ bangumi_tv: { expected_count: 12, aired_count: 11 }, summary: { landed_count: 12 } }))).toBe(false);
    expect(officialCompleted(item({ bangumi_tv: { expected_count: 0, aired_count: 99 } }))).toBe(false);
    expect(officialCompleted(item({ official_completed: false, bangumi_tv: { expected_count: 12, aired_count: 12 } }))).toBe(false);
  });

  it("distinguishes local films awaiting metadata from ongoing broadcasts", () => {
    const film = item({ library_key: "media-5", installment_kind: "movie", scrape_state: "review" });
    expect(pendingMovie(film)).toBe(true);
    expect(pendingMovie({ ...film, scrape_state: "unmatched" })).toBe(true);
    expect(pendingMovie({ ...film, scrape_state: "matched" })).toBe(false);
    expect(pendingMovie({ ...film, installment_kind: "tv" })).toBe(false);
    expect(pendingMovie({ ...film, library_key: "ab-6" })).toBe(false);
    expect(officialCompleted(film)).toBe(false);
  });

  it("only offers manual scrape actions for scanned media-library rows", () => {
    expect(isMediaLibraryItem({ library_key: "media-3945" })).toBe(true);
    expect(isMediaLibraryItem({ library_key: "ab-3945" })).toBe(false);
    expect(isMediaLibraryItem({})).toBe(false);
  });

  it("accepts both normalized and legacy user-follow fields", () => {
    expect(followedByCurrentUser(item({ followed: true }))).toBe(true);
    expect(followedByCurrentUser(item({ user_followed: true }))).toBe(true);
    expect(followedByCurrentUser(item())).toBe(false);
  });

  it("prioritizes an actually missing episode over an active download", () => {
    expect(catalogTone(item({ qb: { active_count: 1 }, summary: { missing_count_estimate: 2 } }))).toBe("downloading");
    expect(catalogTone(item({ qb: { active_count: 1 }, episode_statuses: [{ episode: 2, status: "missing" }] }))).toBe("missing");
    expect(catalogTone(item({ summary: { missing_count_estimate: 2 } }))).toBe("partial");
    expect(catalogTone(item({ status: "ok" }))).toBe("complete");
  });

  it("shows the next official update without treating future episodes as missing", () => {
    const ongoing = item({
      status: "partial",
      bangumi_tv: { expected_count: 12, aired_count: 2 },
      episode_statuses: [{ episode: 3, status: "upcoming", official_airdate: "2026-07-16" }],
    });
    expect(catalogBadge(ongoing, new Date(2026, 6, 10))).toEqual({ tone: "partial", label: "下次更新:6天后" });
    expect(catalogBadge(ongoing, new Date(2026, 6, 16))).toEqual({ tone: "partial", label: "下次更新:今天" });
  });
});
