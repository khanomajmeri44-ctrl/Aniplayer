import { describe, expect, it } from "vitest";
import type { MikanCard } from "../types";
import { imageOf, matchRouteCard, ratingOf, ratingPending, takenGroupNotice } from "./DiscoverPage";

describe("discover card compatibility", () => {
  it("uses the current API cover field before legacy image fields", () => {
    const item = { id: 1, title: "Test", cover: "/static/cover.webp", image: "/legacy.jpg" } satisfies MikanCard;
    expect(imageOf(item)).toBe("/static/cover.webp");
  });

  it("accepts cached Bangumi rating field names", () => {
    const item = { id: 1, title: "Test", bangumi: { rating_score: 7.8, rating_total: 1200 } } satisfies MikanCard;
    expect(ratingOf(item)).toEqual({ score: 7.8, total: 1200 });
    expect(ratingPending(item)).toBe(false);
  });

  it("keeps refreshing only while the backend marks a rating pending", () => {
    expect(ratingPending({ id: 1, title: "Pending", rating_state: "pending" })).toBe(true);
    expect(ratingPending({ id: 2, title: "No rating", rating_state: "unavailable" })).toBe(false);
    expect(ratingPending({ id: 3, title: "Legacy", bangumi: { id: 42 } })).toBe(true);
  });
});

describe("deep link card matching", () => {
  const items: MikanCard[] = [
    { id: 101, title: "伪恋", bangumi: { id: 5001 } },
    { id: 102, title: "伪恋：", bangumi: { id: 5002 } },
  ];

  it("matches the Agent card mikan id against the listing item id", () => {
    expect(matchRouteCard(items, 0, 102, "")?.title).toBe("伪恋：");
  });

  it("matches the bangumi subject for person-page deep links", () => {
    expect(matchRouteCard(items, 5002, 0, "伪恋")?.title).toBe("伪恋：");
  });

  it("falls back to the first search result only for search deep links", () => {
    expect(matchRouteCard(items, 0, 0, "伪恋", true)?.id).toBe(101);
    expect(matchRouteCard(items, 0, 0, "完全不匹配", true)?.id).toBe(101);
  });

  it("does not guess a card when a mikan link is missing from the listing", () => {
    expect(matchRouteCard(items, 0, 999, "", true)).toBeUndefined();
    expect(matchRouteCard(items, 999, 0, "", true)).toBeUndefined();
  });
});

describe("subscribed fansub feedback", () => {
  it("explains that an already subscribed group needs no re-subscription", () => {
    const notice = takenGroupNotice({ id: 7, name: "樱风字幕组", already_subscribed: true });
    expect(notice).toContain("樱风字幕组");
    expect(notice).toContain("已在本季订阅中");
  });

  it("hints for groups flagged subscribed during this session", () => {
    expect(takenGroupNotice({ id: 8, name: "雪花组", subscribed: true })).toContain("已在订阅中");
  });

  it("lets unmarked groups pass silently", () => {
    expect(takenGroupNotice({ id: 9, name: "自由组" })).toBe("");
    expect(takenGroupNotice(undefined)).toBe("");
    expect(takenGroupNotice(null)).toBe("");
  });
});
