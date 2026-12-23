import type { EpisodeDownloadStatus, EpisodeMedia, EpisodeStatus } from "../types";

export function formatEpisodeDownloadPercent(ratio: number, digits = 0): string {
  const percent = Number.isFinite(ratio) ? Math.max(0, ratio) * 100 : 0;
  const limit = ratio >= 1 ? 100 : 100 - 10 ** -digits;
  return Math.min(percent, limit).toFixed(digits);
}

export function episodeDownloadKey(row: Pick<EpisodeStatus, "episode" | "episode_kind">): string {
  return `${row.episode_kind || "tv"}:${Number(row.episode)}`;
}

export function needsEpisodeDownloadStatus(row: EpisodeStatus): boolean {
  return row.status === "downloading" || (row.status === "complete" && row.playable === false);
}

export function episodeCanPlay(row: EpisodeStatus, media?: EpisodeMedia, download?: EpisodeDownloadStatus): boolean {
  if (download?.playable === true) return true;
  if (row.playable != null) return row.playable;
  return media?.playable ?? false;
}

/** Keep the last live observation for the card and modal, including on close. */
export function episodeWithDownload(row: EpisodeStatus, download?: EpisodeDownloadStatus): EpisodeStatus {
  if (!download || (download.source !== "live" && !download.playable) || row.playable === true) return row;
  // Empty is authoritative after a switch. Only older servers omit this field.
  const group = download.source === "live" ? download.fansub_group : undefined;
  const downloading = download.status === "downloading";
  return {
    ...row,
    status: download.status,
    status_code: download.status === row.status ? row.status_code : undefined,
    status_text: download.status === row.status ? row.status_text : undefined,
    playable: download.playable ?? row.playable,
    progress: download.progress,
    qb_tasks: download.qb_tasks ?? row.qb_tasks,
    primary_qb_hash: download.primary_qb_hash || row.primary_qb_hash,
    replacement_pending: false,
    download_card: group === undefined
      ? row.download_card && { ...row.download_card, downloading }
      : group ? { group, downloading, forecast: null } : null,
  };
}

export function episodeDownloadStage(row: EpisodeStatus, download?: EpisodeDownloadStatus): string | undefined {
  if (row.playable || download?.playable) return "complete";
  if (download?.source === "live" && download.stage) return download.stage;
  return row.status === "complete" && row.playable === false ? "awaiting_media" : undefined;
}
