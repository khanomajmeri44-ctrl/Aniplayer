import { describe, expect, it } from "vitest";
import { buildSearchEntry, entryMatches, loadPinyinConverter, pinyinKeysFor } from "./titleSearch";

const item = {
  id: 7,
  title: "Re:从零开始的异世界生活",
  raw_title: "Re:ゼロから始める異世界生活",
  group_name: "白狐社",
  bangumi_tv: { subject: { name: "Re:ゼロ", name_cn: "Re:从零开始的异世界生活",
    infobox: [{ key: "别名", value: [{ v: "Re:Zero" }, { v: "蕾姆" }] }] } },
};

describe("search crash repro", () => {
  it("runs the full pinyin path without throwing", async () => {
    const searchEntries = [item].map((it) => ({ item: it, entry: buildSearchEntry(it) }));
    const convert = await loadPinyinConverter();
    const pinyinByKey = new Map(searchEntries.map(({ entry }) => [entry, pinyinKeysFor(entry, convert)]));
    searchEntries.forEach(({ entry }) => {
      expect(entryMatches(entry, pinyinByKey.get(entry), "r")).toBe(true);
    });
  });
});
