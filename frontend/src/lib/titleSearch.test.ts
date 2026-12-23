import { describe, expect, it } from "vitest";
import {
  buildSearchEntry,
  compactKey,
  entryMatches,
  itemAliasTexts,
  kanaToRomaji,
  loadPinyinConverter,
  pinyinKeysFor,
} from "./titleSearch";

describe("compactKey", () => {
  it("collapses punctuation and case across scripts", () => {
    expect(compactKey("Re:Zero kara Hajimeru Isekai Seikatsu")).toBe("rezerokarahajimeruisekaiseikatsu");
    // Roman numerals are not latin letters; the raw layer covers literal matches.
    expect(compactKey("Date A Live Ⅲ")).toBe("datealive");
    expect(compactKey("约会大作战")).toBe("");
  });
});

describe("kanaToRomaji", () => {
  it("converts hiragana and katakana titles to matchable romaji", () => {
    expect(kanaToRomaji("ニセコイ")).toBe("nisekoi");
    expect(kanaToRomaji("リゼロ")).toBe("rizero");
    // Kanji cannot be romanized and break the run; kana segments still match.
    expect(kanaToRomaji("ゼロから始める異世界生活")).toBe("zerokarameru");
    expect(kanaToRomaji("デート・ア・ライブ")).toBe("deetoaraibu");
    expect(kanaToRomaji("きゃりー")).toBe("kyarii");
  });

  it("keeps latin runs and breaks on kanji", () => {
    expect(kanaToRomaji("Re:ゼロから")).toBe("Rezerokara");
    expect(kanaToRomaji("伪恋")).toBe("");
  });
});

describe("itemAliasTexts", () => {
  it("collects infobox alias values in string and list form", () => {
    const texts = itemAliasTexts({
      title: "约会大作战 第三季",
      bangumi_tv: {
        subject: {
          name: "デート・ア・ライブⅢ",
          name_cn: "约会大作战 第三季",
          infobox: [
            { key: "别名", value: [{ v: "Date a Live III" }, { v: "约会大作战3" }] },
            { key: "播放平台", value: "TV" },
          ],
        },
      },
    });
    expect(texts).toContain("Date a Live III");
    expect(texts).toContain("约会大作战3");
    expect(texts).toContain("デート・ア・ライブⅢ");
    expect(texts).not.toContain("TV");
  });
});

describe("entryMatches", () => {
  const nisekoi = buildSearchEntry({
    title: "伪恋",
    bangumi_tv: { subject: { name: "ニセコイ", name_cn: "伪恋", infobox: [{ key: "别名", value: [{ v: "Nisekoi" }, { v: "伪恋：" }] }] } },
  });
  const rezero = buildSearchEntry({
    title: "Re：从零开始的异世界生活 第四季 丧失篇",
    bangumi_tv: { subject: { name: "Re:ゼロから始める異世界生活 4th season 喪失編", name_cn: "Re：从零开始的异世界生活 第四季 丧失篇" } },
  });
  const dateALive = buildSearchEntry({
    title: "约会大作战 第三季",
    bangumi_tv: { subject: { name: "デート・ア・ライブⅢ", name_cn: "约会大作战 第三季", infobox: [{ key: "别名", value: [{ v: "Date a Live III" }] }] } },
  });

  it("matches romaji queries against kana names and english aliases", () => {
    expect(entryMatches(nisekoi, [], "nisekoi")).toBe(true);
    expect(entryMatches(nisekoi, [], "Nisekoi")).toBe(true);
    expect(entryMatches(rezero, [], "rezero")).toBe(true);
    expect(entryMatches(rezero, [], "re:zero")).toBe(true);
    expect(entryMatches(dateALive, [], "date a live")).toBe(true);
    expect(entryMatches(dateALive, [], "datealive")).toBe(true);
  });

  it("matches plain Chinese and title substrings as before", () => {
    expect(entryMatches(nisekoi, [], "伪恋")).toBe(true);
    expect(entryMatches(rezero, [], "从零开始")).toBe(true);
  });

  it("uses pinyin keys when provided", () => {
    const yuehui = buildSearchEntry({ title: "约会大作战 第三季" });
    expect(entryMatches(yuehui, [], "yuehuidazuo")).toBe(false);
    const pinyin = ["yuehuidazuodisanji", "yhdzdsj"];
    expect(entryMatches(yuehui, pinyin, "yuehuidazuo")).toBe(true);
    expect(entryMatches(yuehui, pinyin, "yhdz")).toBe(true);
    expect(entryMatches(yuehui, pinyin, "nisekoi")).toBe(false);
  });

  it("never matches an empty needle against everything", () => {
    expect(entryMatches(nisekoi, [], "   ")).toBe(true);
    expect(entryMatches(nisekoi, [], "④")).toBe(false);
  });
});

describe("loadPinyinConverter", () => {
  it("produces full pinyin and initials for Chinese titles", async () => {
    const convert = await loadPinyinConverter();
    expect(convert).not.toBeNull();
    const keys = pinyinKeysFor(buildSearchEntry({ title: "约会大作战 第三季" }), convert);
    expect(keys.some((key) => key.startsWith("yuehuidazuo"))).toBe(true);
    expect(keys.some((key) => key.startsWith("yhdz"))).toBe(true);
    const zero = pinyinKeysFor(buildSearchEntry({ title: "葬送的芙莉莲" }), convert);
    expect(zero.some((key) => key.startsWith("zangsongdefulilian"))).toBe(true);
  });
});

describe("pinyinKeysFor fault tolerance", () => {
  it("treats a corrupted non-function convert as no pinyin instead of crashing", async () => {
    const { buildSearchEntry: build, pinyinKeysFor: keysFor, loadPinyinConverter: load } = await import("./titleSearch");
    const { entryMatches } = await import("./titleSearch");
    const entry = build({ title: "葬送的芙莉莲" });
    // React setState(函数值) 会把函数当 updater 调用, 状态可能被污染成数组。
    expect(keysFor(entry, ["zang"] as unknown as Parameters<typeof keysFor>[1])).toEqual([]);
    expect(entryMatches(entry, keysFor(entry, ["zang"] as unknown as Parameters<typeof keysFor>[1]), "cexiyuanjie")).toBe(false);
    expect(entryMatches(entry, keysFor(entry, await load()), "fulilian")).toBe(true);
  });
});
