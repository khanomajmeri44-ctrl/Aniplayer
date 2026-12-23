import { describe, expect, it } from "vitest";
import type { BangumiItem, WatchProgress } from "../types";
import { officialCompleted } from "../lib/catalog";
import { buildResumeEntries, collapseSeries, sortLibraryItems } from "./LibraryPage";

function installment(id: number, aired: number): BangumiItem {
  return {
    id,
    title: `Season ${id}`,
    status: "ok",
    series_key: "series:test",
    series_entries: [
      { id: 1, title: "Season 1", label: "第 1 季", kind: "tv", season: 1, expected_count: 12, landed_count: 12 },
      { id: 2, title: "Season 2", label: "第 2 季", kind: "tv", season: 2, expected_count: 12, landed_count: aired },
    ],
    episode_statuses: [],
    bangumi_tv: { expected_count: 12, aired_count: aired },
    summary: { expected_count: 12, landed_count: aired },
  };
}

describe("series completion aggregation", () => {
  it("shows one card for a landed first season and a missing sequel", () => {
    const first = { ...installment(1, 20), title: "伪恋", series_title: "伪恋", season: 1,
      summary: { expected_count: 20, landed_count: 20 } };
    const second = { ...installment(2, 0), title: "伪恋：", season: 2, status: "missing" };
    const cards = collapseSeries([first, second]);
    expect(cards).toHaveLength(1);
    expect(cards[0].title).toBe("伪恋");
    expect(cards[0].summary).toMatchObject({ expected_count: 32, landed_count: 20 });
    expect(cards[0].status).toBe("missing");
    expect(cards[0].series_entries).toHaveLength(2);
  });

  it("keeps a series ongoing while any installment is not officially complete", () => {
    const [series] = collapseSeries([installment(1, 12), installment(2, 2)]);
    expect(series.official_completed).toBe(false);
    expect(officialCompleted(series)).toBe(false);
  });

  it("marks a series complete only when every installment is complete", () => {
    const [series] = collapseSeries([installment(1, 12), installment(2, 12)]);
    expect(series.official_completed).toBe(true);
    expect(officialCompleted(series)).toBe(true);
  });

  it("drops duplicate catalog ids so grid React keys stay unique", () => {
    // 生产 2026-10-26: 订阅引擎 id 与媒体虚拟 id 共用 1e9 段导致目录出现
    // 同 id 两行, 网格 key 冲突复制卡片; 前端按 id 兜底只留一张。
    const subscription = { ...installment(1000000001, 3), title: "冷淡的佐藤同学只对我撒娇", series_key: "series:sato" };
    const media = { ...installment(1000000001, 0), title: "银之匙 Silver Spoon", series_key: "series:silver" };
    const cards = collapseSeries([subscription, media]);
    expect(cards).toHaveLength(1);
    expect(cards[0].title).toBe("冷淡的佐藤同学只对我撒娇");
  });

  it("picks primary installment by chronological broadcast airdate", () => {
    const newerSmallerId: BangumiItem = {
      ...installment(117, 12),
      title: "更多 出包",
      series_title: "出包",
      season: 1,
      installment_kind: "tv",
      series_entries: [
        { id: 119, title: "出包", label: "出包", kind: "tv", season: 1, expected_count: 26, landed_count: 26 },
        { id: 117, title: "更多 出包", label: "更多 出包", kind: "tv", season: 1, expected_count: 12, landed_count: 12 },
      ],
      bangumi_tv: { expected_count: 12, aired_count: 12, subject: { date: "2010-10-05" } },
    };
    const olderLargerId: BangumiItem = {
      ...installment(119, 26),
      title: "出包",
      series_title: "出包",
      season: 1,
      installment_kind: "tv",
      series_entries: newerSmallerId.series_entries,
      bangumi_tv: { expected_count: 26, aired_count: 26, subject: { date: "2008-04-03" } },
    };
    const cards = collapseSeries([newerSmallerId, olderLargerId]);
    expect(cards).toHaveLength(1);
    expect(cards[0].id).toBe(119);
  });
});


describe("library sorting", () => {
  const rows = [
    { ...installment(1, 12), title: "番剧10", bangumi_tv: { subject: { rating: { score: 7 } } } },
    { ...installment(2, 2), title: "番剧2", bangumi_tv: { subject: { rating: { score: 9 } } } },
    { ...installment(3, 2), title: "番剧1", bangumi_tv: {} },
  ] as BangumiItem[];
  it("sorts names naturally without mutating the catalog", () => {
    expect(sortLibraryItems(rows, "title").map((row) => row.id)).toEqual([3, 2, 1]);
    expect(rows.map((row) => row.id)).toEqual([1, 2, 3]);
  });
  it("puts rated titles first and preserves the default order", () => {
    expect(sortLibraryItems(rows, "rating").map((row) => row.id)).toEqual([2, 1, 3]);
    expect(sortLibraryItems(rows, "default").map((row) => row.id)).toEqual([1, 2, 3]);
    const dated = [
      { ...installment(1, 12), title: "番剧A", episode_statuses: [{ episode: 1, display_episode: 1, status: "complete", official_airdate: "2026-01-01" }] },
      { ...installment(2, 2), title: "番剧B", episode_statuses: [{ episode: 1, display_episode: 1, status: "complete", official_airdate: "2026-03-01" }] },
      { ...installment(3, 2), title: "番剧C", episode_statuses: [] },
    ] as BangumiItem[];
    // 最近更新: 新放送日期在前, 无放送数据的排最后。
    expect(sortLibraryItems(dated, "updated").map((row) => row.id)).toEqual([2, 1, 3]);
    // 上次观看: 有观看记录的按最近时间在前, 未看过的排最后。
    const watchedOrder = sortLibraryItems(dated, "watched", {
      "2:1:0": { bangumi_id: 2, episode: 1, file: 0, position: 100, duration: 2400, updated_at: 300 },
      "3:1:0": { bangumi_id: 3, episode: 1, file: 0, position: 50, duration: 2400, updated_at: 900 },
    }).map((row) => row.id);
    expect(watchedOrder).toEqual([3, 2, 1]);
  });
});

describe("continue watching entries", () => {
  function catalogItem(id: number, episodes: Array<{ episode: number; status: "complete" | "downloading" | "missing" }>, latestEpisodeAt = 0): BangumiItem {
    return {
      id,
      title: `番剧${id}`,
      status: "ok",
      episode_statuses: episodes.map((row) => ({ episode: row.episode, status: row.status })),
      latest_episode_at: latestEpisodeAt,
    };
  }
  function progress(bangumiId: number, episode: number, position: number, updated: number, duration = 1420, completed = false): WatchProgress {
    return { bangumi_id: bangumiId, episode, file: 0, position, duration, completed, updated_at: updated };
  }

  it("recovers old SP history from keys without treating specials as aired TV episodes", () => {
    const item = catalogItem(1, [{ episode: 1, status: "complete" }, { episode: 2, status: "complete" }]);
    item.special_episode_statuses = [{ episode: 7, status: "complete" }];
    const history = { "1:1:0": progress(1, 1, 1420, 1000, 1420, true) };
    const partial = buildResumeEntries({ ...history, "1:7:0::sp": progress(1, 7, 15, 2000) }, [item]);
    expect(partial[0].progress).toMatchObject({ episode: 7, episode_kind: "sp" });
    const done = buildResumeEntries({ ...history, "1:7:0::sp": progress(1, 7, 1420, 2000, 1420, true) }, [item]);
    expect(done[0].progress.episode).toBe(2);
    expect(buildResumeEntries({ "1:2:0": progress(1, 2, 1420, 2000, 1420, true) }, [item])).toEqual([]);
  });

  it("keeps a half-watched episode in the list", () => {
    const entries = buildResumeEntries(
      { "1:5:0": progress(1, 5, 700, 5_000) },
      [catalogItem(1, [1, 2, 3, 4, 5, 6].map((episode) => ({ episode, status: "complete" as const })))],
    );
    expect(entries).toHaveLength(1);
    expect(entries[0].progress.episode).toBe(5);
    expect(entries[0].isNewEpisode).toBeFalsy();
  });

  it("drops a fully watched show when nothing new aired", () => {
    const entries = buildResumeEntries(
      {
        "1:5:0": progress(1, 5, 1420, 9_000, 1420, true),
        "1:6:0": progress(1, 6, 1420, 9_500, 1420, true),
      },
      [catalogItem(1, [1, 2, 3, 4, 5, 6].map((episode) => ({ episode, status: "complete" as const })))],
    );
    expect(entries).toHaveLength(0);
  });

  it("does not badge a long-completed show just because unwatched episodes exist", () => {
    const now = Date.now();
    const old_air = new Date(now - 400 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
    const catalog: BangumiItem = {
      ...catalogItem(1, [1, 2].map((episode) => ({ episode, status: "complete" as const })), 20_000),
      official_completed: true,
      episode_statuses: [1, 2].map((episode) => ({ episode, status: "complete" as const, official_airdate: old_air })),
    };
    const entries = buildResumeEntries(
      { "1:1:0": progress(1, 1, 1420, 9_000, 1420, true) },
      [catalog],
    );
    expect(entries).toHaveLength(0);
  });

  it("still badges a completed show whose finale aired within a week", () => {
    const now = Date.now();
    const recent = new Date(now - 3 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
    const catalog: BangumiItem = {
      ...catalogItem(1, [1, 2].map((episode) => ({ episode, status: "complete" as const })), now / 1000),
      official_completed: true,
      episode_statuses: [1, 2].map((episode) => ({ episode, status: "complete" as const, official_airdate: recent })),
    };
    const entries = buildResumeEntries(
      { "1:1:0": progress(1, 1, 1420, 9_000, 1420, true) },
      [catalog],
    );
    expect(entries).toHaveLength(1);
    expect(entries[0].isNewEpisode).toBe(true);
    expect(entries[0].progress.episode).toBe(2);
  });

  it("badges an airing show with an unwatched new episode regardless of dates", () => {
    const catalog: BangumiItem = {
      ...catalogItem(1, [1, 2].map((episode) => ({ episode, status: "complete" as const })), 20_000),
      official_completed: false,
    };
    const entries = buildResumeEntries(
      { "1:1:0": progress(1, 1, 1420, 9_000, 1420, true) },
      [catalog],
    );
    expect(entries).toHaveLength(1);
    expect(entries[0].isNewEpisode).toBe(true);
  });

  it("does not badge an enrichment-degraded show whose counts say complete (2026-12-03 F-4)", () => {
    // 富化失败: official_completed 被后端落成显式 false、无 airdate, 但
    // expected/aired 计数表明已完结且本地落地久远——修复前该形态因
    // 「视为放送中」而长期亮新集徽章, 现按完结口径判定不亮。
    const catalog: BangumiItem = {
      ...catalogItem(1, [1, 2].map((episode) => ({ episode, status: "complete" as const })), 20_000),
      official_completed: false,
      bangumi_tv: { expected_count: 2, aired_count: 2 },
    };
    const entries = buildResumeEntries(
      { "1:1:0": progress(1, 1, 1420, 9_000, 1420, true) },
      [catalog],
    );
    expect(entries).toHaveLength(0);
  });

  it("resurfaces a finished show when a new playable episode arrives", () => {
    const entries = buildResumeEntries(
      { "1:6:0": progress(1, 6, 1420, 9_500, 1420, true) },
      [catalogItem(1, [
        ...[1, 2, 3, 4, 5, 6].map((episode) => ({ episode, status: "complete" as const })),
        { episode: 7, status: "complete" as const },
      ], 20_000)],
    );
    expect(entries).toHaveLength(1);
    expect(entries[0].progress.episode).toBe(7);
    expect(entries[0].progress.position).toBe(0);
    expect(entries[0].isNewEpisode).toBe(true);
  });

  it("ignores episodes that are still downloading", () => {
    const entries = buildResumeEntries(
      { "1:6:0": progress(1, 6, 1420, 9_500, 1420, true) },
      [catalogItem(1, [
        ...[1, 2, 3, 4, 5, 6].map((episode) => ({ episode, status: "complete" as const })),
        { episode: 7, status: "downloading" as const },
      ])],
    );
    expect(entries).toHaveLength(0);
  });

  it("sorts by update time so freshly updated shows float up", () => {
    const entries = buildResumeEntries(
      {
        "1:6:0": progress(1, 6, 1420, 9_500, 1420, true),
        "2:2:0": progress(2, 2, 700, 12_000),
      },
      [
        catalogItem(1, [
          ...[1, 2, 3, 4, 5, 6].map((episode) => ({ episode, status: "complete" as const })),
          { episode: 7, status: "complete" as const },
        ], 30_000),
        catalogItem(2, [1, 2, 3].map((episode) => ({ episode, status: "complete" as const }))),
      ],
    );
    expect(entries.map((entry) => entry.progress.bangumi_id)).toEqual([1, 2]);
    expect(entries[0].isNewEpisode).toBe(true);
  });

  it("falls back to watch time when the catalog has no update timestamp", () => {
    const entries = buildResumeEntries(
      {
        "1:6:0": progress(1, 6, 1420, 9_500, 1420, true),
        "2:2:0": progress(2, 2, 700, 12_000),
      },
      [
        catalogItem(1, [
          ...[1, 2, 3, 4, 5, 6].map((episode) => ({ episode, status: "complete" as const })),
          { episode: 7, status: "complete" as const },
        ]),
        catalogItem(2, [1, 2, 3].map((episode) => ({ episode, status: "complete" as const }))),
      ],
    );
    expect(entries.map((entry) => entry.progress.bangumi_id)).toEqual([2, 1]);
  });
});

describe("specific installment searches", () => {
  const first = { ...installment(1, 12), title: "星河 梦境", search_aliases: ["星河 M30"] };
  const second = { ...installment(2, 12), title: "星河 新世界", search_aliases: ["星河 M3"] };
  it.each(["新世界", "星河m3", "M03", "星河 剧场版3"])("opens the unique installment for %s", query => {
    expect(collapseSeries([first, second], query)[0].id).toBe(2);
  });
  it("keeps the series when ambiguous and respects the allowed members", () => {
    expect(collapseSeries([first, second], "星河")[0].id).toBe(1);
    const restricted = { ...first, series_entries: first.series_entries?.slice(0, 1) };
    expect(collapseSeries([restricted, second], "新世界")[0].search_aliases).not.toContain("星河 M3");
  });
});
