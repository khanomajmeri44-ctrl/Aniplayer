/** Cross-language title search: romaji (kana conversion + infobox aliases),
 * pinyin (lazy-loaded dictionary), and multiple aliases for the library search box.
 *
 * Matching has two layers:
 * - raw: plain lowercase substring, so Chinese/CJK queries keep working;
 * - compact: lowercase with every non-alphanumeric stripped, so "Re:Zero",
 *   "re zero", "ReZero" and "date a live" / "datealive" all collapse to the
 *   same key before substring comparison.
 */

const ALIAS_INFOBOX_KEYS = new Set(["别名", "罗马音", "简体中文名", "英文名"]);

const HIRAGANA_ROMAJI: Record<string, string> = {
  あ: "a", い: "i", う: "u", え: "e", お: "o",
  か: "ka", き: "ki", く: "ku", け: "ke", こ: "ko",
  さ: "sa", し: "shi", す: "su", せ: "se", そ: "so",
  た: "ta", ち: "chi", つ: "tsu", て: "te", と: "to",
  な: "na", に: "ni", ぬ: "nu", ね: "ne", の: "no",
  は: "ha", ひ: "hi", ふ: "fu", へ: "he", ほ: "ho",
  ま: "ma", み: "mi", む: "mu", め: "me", も: "mo",
  や: "ya", ゆ: "yu", よ: "yo",
  ら: "ra", り: "ri", る: "ru", れ: "re", ろ: "ro",
  わ: "wa", を: "wo", ん: "n",
  が: "ga", ぎ: "gi", ぐ: "gu", げ: "ge", ご: "go",
  ざ: "za", じ: "ji", ず: "zu", ぜ: "ze", ぞ: "zo",
  だ: "da", ぢ: "ji", づ: "zu", で: "de", ど: "do",
  ば: "ba", び: "bi", ぶ: "bu", べ: "be", ぼ: "bo",
  ぱ: "pa", ぴ: "pi", ぷ: "pu", ぺ: "pe", ぽ: "po",
  ゔ: "vu",
};

const COMBINED_ROMAJI: Record<string, string> = {
  きゃ: "kya", きゅ: "kyu", きょ: "kyo",
  しゃ: "sha", しゅ: "shu", しょ: "sho",
  ちゃ: "cha", ちゅ: "chu", ちょ: "cho",
  にゃ: "nya", にゅ: "nyu", にょ: "nyo",
  ひゃ: "hya", ひゅ: "hyu", ひょ: "hyo",
  みゃ: "mya", みゅ: "myu", みょ: "myo",
  りゃ: "rya", りゅ: "ryu", りょ: "ryo",
  ぎゃ: "gya", ぎゅ: "gyu", ぎょ: "gyo",
  じゃ: "ja", じゅ: "ju", じょ: "jo",
  びゃ: "bya", びゅ: "byu", びょ: "byo",
  ぴゃ: "pya", ぴゅ: "pyu", ぴょ: "pyo",
  ふぁ: "fa", ふぃ: "fi", ふぇ: "fe", ふぉ: "fo",
  てぃ: "ti", でぃ: "di", とぅ: "tu", うぁ: "wa",
  しぇ: "she", ちぇ: "che", じぇ: "je", つぁ: "tsa",
};

const SMALL_Y_KANA = new Set(["ゃ", "ゅ", "ょ"]);
const SMALL_VOWELS = new Set(["ぁ", "ぃ", "ぅ", "ぇ", "ぉ"]);
const STANDALONE_SMALL_ROMAJI: Record<string, string> = {
  ぁ: "a", ぃ: "i", ぅ: "u", ぇ: "e", ぉ: "o",
  ゃ: "ya", ゅ: "yu", ょ: "yo",
};

function toHiragana(character: string): string {
  const code = character.charCodeAt(0);
  // Katakana block (ァ..ヶ) shifts down onto the hiragana block.
  if (code >= 0x30a1 && code <= 0x30f6) return String.fromCharCode(code - 0x60);
  return character;
}

/** Best-effort Hepburn-style romaji for the kana parts of a title.
 * Kanji cannot be romanized without a dictionary; they pass through and are
 * stripped later by the compact key, which still makes kana-only titles and
 * kana suffixes searchable by romaji. */
export function kanaToRomaji(text: string): string {
  const value = Array.from(String(text || ""));
  let out = "";
  let lastVowel = "";
  const emit = (romaji: string) => {
    out += romaji;
    lastVowel = romaji.slice(-1);
  };
  for (let index = 0; index < value.length; index += 1) {
    const character = toHiragana(value[index]);
    const next = index + 1 < value.length ? toHiragana(value[index + 1]) : "";
    if (character === "ー") {
      if (lastVowel) out += lastVowel;
      continue;
    }
    if (character === "っ") {
      const nextRomaji = next ? COMBINED_ROMAJI[next + toHiragana(value[index + 2] || "")] || HIRAGANA_ROMAJI[next] || "" : "";
      const consonant = nextRomaji ? nextRomaji[0] : "t";
      out += consonant === "c" ? "t" : consonant;
      continue;
    }
    if (SMALL_Y_KANA.has(character) || SMALL_VOWELS.has(character)) {
      // Orphaned small kana (no preceding base) degrade to their plain form.
      out += STANDALONE_SMALL_ROMAJI[character] || "a";
      lastVowel = "";
      continue;
    }
    const combined = (next && (SMALL_Y_KANA.has(next) || SMALL_VOWELS.has(next)))
      ? COMBINED_ROMAJI[character + next]
      : undefined;
    if (combined) {
      emit(combined);
      index += 1;
      continue;
    }
    if (HIRAGANA_ROMAJI[character]) {
      emit(HIRAGANA_ROMAJI[character]);
      continue;
    }
    // Latin letters/digits pass through; CJK ideographs and other punctuation
    // cannot be romanized here and just break the run.
    if (/[a-z0-9]/i.test(character)) out += character;
    lastVowel = "";
  }
  return out;
}

export function compactKey(text: string): string {
  return String(text || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
}

/** Every alias string a catalog item exposes for search. */
export function itemAliasTexts(item: {
  title?: string;
  raw_title?: string;
  group_name?: string;
  series_title?: string;
  search_aliases?: string[];
  bangumi_tv?: { subject?: { name?: string; name_cn?: string; infobox?: Array<{ key?: string; value?: unknown }> } };
}): string[] {
  const subject = item.bangumi_tv?.subject || {};
  const out: string[] = [
    item.title || "",
    item.series_title || "",
    item.raw_title || "",
    item.group_name || "",
    subject.name || "",
    subject.name_cn || "",
    ...(item.search_aliases || []),
  ];
  for (const entry of subject.infobox || []) {
    if (!entry || !ALIAS_INFOBOX_KEYS.has(String(entry.key || ""))) continue;
    const value = entry.value;
    if (typeof value === "string") {
      out.push(value);
    } else if (Array.isArray(value)) {
      for (const row of value) {
        if (typeof row === "string") out.push(row);
        else if (row && typeof row === "object" && typeof (row as { v?: unknown }).v === "string") out.push(String((row as { v: string }).v));
      }
    }
  }
  return Array.from(new Set(out.map((text) => String(text || "").trim()).filter(Boolean)));
}

/** Compact + romaji keys for an item; matched with substring semantics. */
export function buildSearchKeys(item: Parameters<typeof itemAliasTexts>[0]): string[] {
  const keys = new Set<string>();
  for (const alias of itemAliasTexts(item)) {
    const compact = compactKey(alias);
    if (compact) keys.add(compact);
    const romaji = compactKey(kanaToRomaji(alias));
    if (romaji && romaji !== compact) keys.add(romaji);
  }
  return Array.from(keys);
}

export interface SearchEntry {
  raw: string;
  keys: string[];
  /** Chinese texts awaiting pinyin enrichment, filled by applyPinyinKeys. */
  chinese: string[];
}

export function buildSearchEntry(item: Parameters<typeof itemAliasTexts>[0]): SearchEntry {
  const aliases = itemAliasTexts(item);
  const hasCJK = (text: string) => /[\u3400-\u9fff]/.test(text);
  return {
    raw: aliases.join("\n").toLowerCase(),
    keys: buildSearchKeys(item),
    chinese: Array.from(new Set(aliases.filter(hasCJK))),
  };
}

export function entryMatches(
  entry: SearchEntry,
  pinyinKeys: string[] | undefined,
  query: string,
): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  const film = needle.match(/^(.*?)(?:剧场版|劇場版|movie|m)\s*0*([1-9]\d{0,2})$/i);
  if (film && !/[a-z0-9]$/i.test(film[1])) {
    const prefix = film[1].replace(/\s/g, "");
    return entry.raw.split("\n").some(alias => {
      const match = alias.replace(/\s/g, "").match(/^(.*?)(?:剧场版|劇場版|movie|m)0*([1-9]\d{0,2})(?!\d)/i);
      return match && match[1].includes(prefix) && match[2] === film[2];
    });
  }
  if (entry.raw.includes(needle)) return true;
  const compact = compactKey(needle);
  if (!compact) return false;
  if (entry.keys.some((key) => key.includes(compact))) return true;
  if (pinyinKeys && pinyinKeys.length && pinyinKeys.some((key) => key.includes(compact))) return true;
  return false;
}

// ---- lazy pinyin enrichment -------------------------------------------------
const PINYIN_RETRY_MS = 30_000;

export type PinyinConvert = (text: string) => string[];
let pinyinCache = new Map<string, string[]>();
let pinyinRetryAt = 0;

/** A failed chunk stays failed for a short cooldown; otherwise every search
 * keystroke would re-request the same broken module. */
export function pinyinLoadAllowed(now = Date.now()): boolean {
  return now >= pinyinRetryAt;
}

export function recordPinyinLoadFailure(now = Date.now()): void {
  pinyinRetryAt = now + PINYIN_RETRY_MS;
}

function makeConverter(module: { pinyin: (text: string, options?: Record<string, unknown>) => unknown }): PinyinConvert {
  return (text: string): string[] => {
    const cached = pinyinCache.get(text);
    if (cached) return cached;
    const keys = new Set<string>();
    try {
      const full = (module.pinyin(text, { toneType: "none", type: "array", v: true, nonZh: "consecutive" }) || []) as string[];
      const joined = full.join("").toLowerCase();
      const compact = compactKey(joined);
      if (compact) keys.add(compact);
      const initials = full
        .map((token) => (/^[a-z]/i.test(String(token)) ? String(token)[0].toLowerCase() : ""))
        .join("")
        .replace(/[^a-z0-9]/g, "");
      if (initials && initials.length >= 2) keys.add(initials);
    } catch {
      return cached || [];
    }
    const value = Array.from(keys);
    pinyinCache.set(text, value);
    return value;
  };
}

/** Load pinyin-pro on demand; resolves to null when the chunk fails to load
 * (offline etc.) so alias/romaji matching keeps working. */
export async function loadPinyinConverter(): Promise<PinyinConvert | null> {
  if (!pinyinLoadAllowed()) return null;
  try {
    const module = await import("pinyin-pro");
    return makeConverter(module);
  } catch {
    recordPinyinLoadFailure();
    return null;
  }
}

export function pinyinKeysFor(entry: SearchEntry, convert: PinyinConvert | null): string[] {
  // typeof 守卫：convert 一旦因上游状态异常变成非函数值，按无拼音处理，
  // 决不让搜索渲染期抛错白屏。
  if (typeof convert !== "function") return [];
  const keys = new Set<string>();
  for (const text of entry.chinese) {
    for (const key of convert(text)) keys.add(key);
  }
  return Array.from(keys);
}

export function resetPinyinCacheForTests(): void {
  pinyinCache = new Map();
  pinyinRetryAt = 0;
}
