import type { BangumiItem } from "../types";
import { officialCompleted } from "./catalog";
import { buildSearchEntry, entryMatches, itemAliasTexts, pinyinKeysFor, type PinyinConvert } from "./titleSearch";

function normalizeAirdateKey(value: string | number | null | undefined): string {
  const text = value == null ? "" : String(value).trim();
  if (!text) return "";
  const match = text.match(/^((?:19|20)\d{2})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?/);
  if (!match) return "";
  const year = Number(match[1]);
  let month = match[2] ? Number(match[2]) : 99;
  let day = match[3] ? Number(match[3]) : 99;
  if (month !== 99 && (month < 1 || month > 12)) {
    month = 99;
    day = 99;
  } else if (day !== 99 && (day < 1 || day > 31)) {
    day = 99;
  }
  return `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

function installmentAirdateKey(item: BangumiItem): string {
  const subjectDate = normalizeAirdateKey(item.bangumi_tv?.subject?.date || item.bangumi_tv?.subject?.air_date);
  if (subjectDate) return subjectDate;
  let earliest = "";
  for (const row of item.episode_statuses || []) {
    const key = normalizeAirdateKey(row.official_airdate);
    if (key && (!earliest || key < earliest)) earliest = key;
  }
  if (earliest) return earliest;
  return normalizeAirdateKey(item.year);
}

function groupSeries(items: BangumiItem[]) {
  const groups = new Map<string, BangumiItem[]>();
  for (const item of items) {
    const key = item.series_key || `item-${item.id}`;
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key, [item]);
  }
  return Array.from(groups.values()).map((group) => {
    const kindOrder = (value?: string) => value === "tv" ? 0 : value === "movie" ? 1 : value === "ova" ? 2 : value === "reedit" ? 3 : value === "recap" ? 4 : 9;
    const sorted = [...group].sort((left, right) => {
      const leftDate = installmentAirdateKey(left);
      const rightDate = installmentAirdateKey(right);
      if (leftDate !== rightDate) {
        if (!leftDate) return 1;
        if (!rightDate) return -1;
        return leftDate.localeCompare(rightDate);
      }
      return kindOrder(left.installment_kind) - kindOrder(right.installment_kind)
        || Number(left.season || 1) - Number(right.season || 1)
        || left.id - right.id;
    });
    const allowedIds = new Set((sorted[0].series_entries || []).map((entry) => entry.id));
    const installments = sorted.filter((row) => allowedIds.size === 0 || allowedIds.has(row.id));
    const primary = installments[0] || sorted[0];
    // Every member's aliases (infobox 别名/罗马音, Japanese name, variants) feed
    // the search box, so a series is findable by any installment's alias.
    const searchAliases = Array.from(new Set(installments.flatMap((row) => itemAliasTexts(row))));
    if (installments.length === 1) {
      return { summary: { ...primary, search_aliases: searchAliases }, installments };
    }
    const expected = installments.reduce((total, row) => total + Number(row.summary?.expected_count || 0), 0);
    const landed = installments.reduce((total, row) => total + Number(row.summary?.landed_count || 0), 0);
    const statuses = installments.flatMap((row) => row.episode_statuses || []);
    const status = installments.some((row) => row.status === "missing") ? "missing"
      : installments.some((row) => row.status === "downloading") ? "downloading"
        : installments.every((row) => row.status === "ok") ? "ok" : "partial";
    const summary: BangumiItem = {
      ...primary,
      title: primary.series_title || primary.title,
      status,
      official_completed: installments.every((row) => officialCompleted(row)),
      followed: installments.some((row) => row.followed),
      user_followed: installments.some((row) => row.user_followed),
      search_aliases: searchAliases,
      episode_statuses: statuses,
      summary: { ...primary.summary, expected_count: expected, landed_count: landed },
      qb: {
        ...primary.qb,
        active_count: installments.reduce((total, row) => total + Number(row.qb?.active_count || 0), 0),
        download_speed: installments.reduce((total, row) => total + Number(row.qb?.download_speed || 0), 0),
        progress_ratio: expected ? landed / expected : Number(primary.qb?.progress_ratio || 0),
      },
    };
    return { summary, installments };
  });
}

export type LibraryCard = BangumiItem & { exactInstallment?: true };

// Grouping, broadcast order, aliases and transliteration depend on the catalog
// and dictionary, not on the user's current keystroke.
export function buildSeriesIndex(items: BangumiItem[], convert: PinyinConvert | null = null) {
  const index = (item: BangumiItem) => {
    const entry = buildSearchEntry(item);
    return { item, entry, pinyin: pinyinKeysFor(entry, convert) };
  };
  return groupSeries(items).map(({ summary, installments }) => ({
    summary: index(summary),
    members: installments.length > 1 ? installments.map(index) : [],
  }));
}

type SeriesIndex = ReturnType<typeof buildSeriesIndex>;

export function selectSeriesCards(index: SeriesIndex, query: string) {
  const seen = new Set<number>();
  const results: { item: LibraryCard; matches: boolean }[] = [];
  const search = query.trim();
  for (const { summary, members } of index) {
    const matches = (row: typeof summary) => entryMatches(row.entry, row.pinyin, search);
    const hits = search ? members.filter(matches) : [];
    const exact = hits.length === 1 ? hits[0].item : undefined;
    const item: LibraryCard = exact ? { ...exact, exactInstallment: true } : summary.item;
    // Subscription and local catalog identifiers may overlap. Use the id
    // actually shown after selection to prevent duplicate React keys.
    const id = Number(item.id);
    if (!Number.isFinite(id) || seen.has(id)) continue;
    seen.add(id);
    results.push({ item, matches: Boolean(exact) || matches(summary) });
  }
  return results;
}

export function collapseSeries(items: BangumiItem[], query = ""): BangumiItem[] {
  return selectSeriesCards(buildSeriesIndex(items), query).map(card => card.item);
}
