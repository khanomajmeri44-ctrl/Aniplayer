import { progressRows } from "../../lib/watchProgress";
import type { EpisodeMedia, WatchProgress } from "../../types";

export function installmentResumeTarget(
  items: EpisodeMedia[],
  progressItems: Record<string, WatchProgress>,
  bangumiId: number,
): EpisodeMedia | undefined {
  const recent = progressRows(progressItems)
    .filter((progress) => Number(progress.bangumi_id) === Number(bangumiId))
    .sort((left, right) => Number(right.updated_at || 0) - Number(left.updated_at || 0));
  for (const progress of recent) {
    const matching = items.filter(item => item.playable && (item.kind ?? "tv") === (progress.episode_kind ?? "tv"));
    const exact = matching.find((item) => Number(item.file) === Number(progress.file)
      && Number(item.episode) === Number(progress.episode));
    if (exact) return exact;
    const sameEpisode = matching.find((item) => Number(item.episode) === Number(progress.episode));
    if (sameEpisode) return sameEpisode;
  }
  return items.find((item) => item.playable) || items[0];
}

