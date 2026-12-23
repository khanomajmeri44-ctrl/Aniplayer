import type { BangumiItem } from "../types";
import { tNow } from "../i18n";

export function officialCompleted(item: BangumiItem): boolean {
  if (typeof item.official_completed === "boolean") return item.official_completed;
  const expected = Number(item.bangumi_tv?.expected_count || item.summary?.expected_count || 0);
  const aired = Number(item.bangumi_tv?.aired_count || 0);
  return expected > 0 && aired >= expected;
}

export function pendingMovie(item: BangumiItem): boolean {
  return item.installment_kind === "movie" && isMediaLibraryItem(item)
    && ["pending", "review", "unmatched"].includes(item.scrape_state ?? "")
    && (item.series_entries ?? []).every((entry) => entry.kind === "movie");
}

export function followedByCurrentUser(item: BangumiItem): boolean {
  return item.followed ?? item.user_followed ?? false;
}

/** Manual rescrape/override endpoints only own scanned media-library rows
 * (`media-*`). Subscription rows use `ab-*` keys and would 404. */
export function isMediaLibraryItem(item: Pick<BangumiItem, "library_key">): boolean {
  return Boolean(item.library_key?.startsWith("media-"));
}

export function catalogTone(item: BangumiItem): string {
  if (item.episode_statuses.some((episode) => episode.status === "missing")) return "missing";
  if (item.episode_statuses.some((episode) => episode.status === "downloading") || Number(item.qb?.active_count || 0) > 0) return "downloading";
  if (item.status === "complete" || item.status === "ok") return "complete";
  return "partial";
}

function localDate(value: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return null;
  return new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
}

export function catalogBadge(item: BangumiItem, now = new Date()): { tone: string; label: string } {
  // B2 目录码: 角标文案经 i18n 目录渲染(tNow 非响应式, 消费组件经 useT() 订阅
  // 语言切换重渲染); zh-Hans 输出与既有字面量逐字节一致。
  if (["pending", "unmatched", "review"].includes(String(item.scrape_state || ""))) {
    return { tone: "pending", label: tNow(item.scrape_state === "review" ? "catalog.badge.pendingReview" : "catalog.badge.pendingScrape") };
  }
  const tone = catalogTone(item);
  if (tone === "missing") return { tone, label: tNow("catalog.badge.missing") };
  if (tone === "downloading") return { tone, label: tNow("catalog.badge.downloading") };
  if (officialCompleted(item)) return { tone, label: tNow(tone === "complete" ? "catalog.badge.landed" : "catalog.badge.completed") };
  const next = item.episode_statuses
    .filter((episode) => episode.status === "upcoming" && episode.official_airdate)
    .map((episode) => localDate(String(episode.official_airdate)))
    .filter((date): date is Date => !!date)
    .sort((left, right) => left.getTime() - right.getTime())[0];
  if (!next) return { tone: "partial", label: tNow("catalog.badge.waitUpdate") };
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const days = Math.max(0, Math.ceil((next.getTime() - today.getTime()) / 86_400_000));
  return {
    tone: "partial",
    label: days === 0 ? tNow("catalog.badge.nextUpdateToday") : tNow("catalog.badge.nextUpdateDays", { days }),
  };
}
