import { tNow } from "../i18n";

/** Display only. URLs, progress, downloads and watch rooms use `episode`. */
export function episodeDisplayNumber(row: { episode: number; display_episode?: number } | undefined, fallback = 0): number {
  const display = row?.display_episode;
  return typeof display === "number" && Number.isFinite(display) && display > 0
    ? display : row?.episode ?? fallback;
}

export function episodeRange(row: { episode: number; display_episode?: number; episode_end?: number }): string | null {
  const end = row.episode_end;
  if (end === undefined || !Number.isInteger(end) || end <= row.episode) return null;
  const start = episodeDisplayNumber(row);
  return `${start}–${start + end - row.episode}`;
}

/** Stable list identity: TV and SP can share the same episode number. */
export function episodeEntryKey(row: { kind?: string; episode: number; file?: number }): string {
  return `${row.kind || "tv"}:${Number(row.episode)}:${Number(row.file ?? 0)}`;
}

/** 播放页标题/侧栏用: SP 显示「SP N」, 正片显示「第 N 集」。 */
export function episodeDisplayLabel(
  kind: string | undefined,
  row: { episode: number; display_episode?: number } | undefined,
  fallback = 0,
): string {
  const number = (row && episodeRange(row)) ?? episodeDisplayNumber(row, fallback);
  return (kind || "tv") === "sp" ? `SP ${number}` : tNow("catalog.episodeName.tv", { n: number });
}

/** 同号 TV/SP 共存: 行匹配必须带 kind, 否则 SP 播放页会高亮到正片。 */
export function sameEpisodeRow(
  row: { kind?: string; episode: number },
  episode: number,
  kind: string | undefined,
): boolean {
  return (row.kind || "tv") === (kind || "tv") && Number(row.episode) === Number(episode);
}

/** Bulk/replacement dialogs only receive raw resource episode numbers; resolve
 * the season display number from the item's status rows. Identity stays raw. */
export function episodeDisplayNumberOf(
  rows: ReadonlyArray<{ episode: number; display_episode?: number }> | undefined,
  episode: number,
): number {
  const row = rows?.find((entry) => Number(entry.episode) === Number(episode));
  return episodeDisplayNumber(row, episode);
}

export function isOutsideSeason(row: object): boolean {
  return "outside_season" in row && row.outside_season === true;
}
