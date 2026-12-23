import type { BangumiItem } from "../types";

// 作品封面的解析顺序: 后端已代理的 cover 优先, 再退 Bangumi 原图, 最后占位图。
export function coverOf(item: BangumiItem): string {
  if (item.cover) return item.cover;
  const subject = item.bangumi_tv?.subject;
  return subject?.images?.large || subject?.images?.common || subject?.images?.medium || subject?.image || "/static/monitor-hero.png";
}

// 封面加载失败后的下一个 src；返回 null 表示停止重试。
// 剧集封面先退回作品封面，再退回占位图；重新赋同一个 src 会再次触发
// onError，没有终态守卫就会变成无限网络重试循环。
export function nextImageFallback(currentSrc: string, coverFallback: string, lastResort: string): string | null {
  if (currentSrc.endsWith(lastResort)) return null;
  if (coverFallback && !currentSrc.endsWith(coverFallback)) return coverFallback;
  return lastResort;
}
