import { describe, expect, it, vi } from "vitest";
import type { BangumiItem } from "../types";
import { buildSeriesIndex, selectSeriesCards } from "./librarySeries";

const titles = ["镜海 远方", "镜海 启航"];
const series_entries = titles.map((title, i) => ({
  id: i + 5, title, kind: "movie" as const, label: title, season: 1, expected_count: 1, landed_count: 1,
}));
const series: BangumiItem[] = titles.map((title, i) => ({
  title, id: series_entries[i].id, series_key: "mirror", series_title: "镜海", series_entries,
  status: "ok", episode_statuses: [], search_aliases: [i ? "Mirror Movie 2" : "Mirror Movie 20"],
}));

describe("library series selection", () => {
  it("reuses one index across queries and resolves unique pinyin and aliases without changing the catalog", () => {
    const convert = vi.fn((value: string) => value.includes("启航") ? ["qihang"] : ["jinghai"]);
    const original = structuredClone(series);
    const index = buildSeriesIndex(series, convert);
    const calls = convert.mock.calls.length;
    for (const q of ["qihang", "Movie 002", "Mirror Movie 2", "M02", "启航"]) {
      const cards = selectSeriesCards(index, q);
      expect(cards).toMatchObject([{ matches: true, item: { title: titles[1], exactInstallment: true } }]);
    }
    expect(selectSeriesCards(index, "M20")[0].item.id).toBe(5);
    expect(selectSeriesCards(index, "M22")[0].matches).toBe(false);
    expect(selectSeriesCards(index, "镜海")[0].item.exactInstallment).toBeUndefined();
    expect(selectSeriesCards(index, " ")[0].item.title).toBe("镜海");
    expect(convert).toHaveBeenCalledTimes(calls);
    expect(series).toEqual(original);
  });

  it("does not add aliases or pinyin for excluded members", () => {
    const index = buildSeriesIndex(series.map(item => ({ ...item, series_entries: series_entries.slice(0, 1) })),
      value => value.includes("启航") ? ["qihang"] : []);
    for (const q of ["qihang", "M2", "启航"]) {
      expect(selectSeriesCards(index, q)[0].matches).toBe(false);
    }
  });
});
