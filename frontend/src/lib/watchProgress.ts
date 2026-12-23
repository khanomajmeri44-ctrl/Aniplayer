export interface WatchProgress {
  revision?: number;
  bangumi_id: number;
  episode: number;
  episode_kind?: "tv" | "sp";
  file: number;
  position: number;
  duration: number;
  completed?: boolean;
  updated_at: number;
}

/** Keep existing regular-episode keys stable across storage and server API versions. */
export function watchMediaKey(bangumiId: number, episode: number, file: number, kind: "tv" | "sp" = "tv"): string {
  return `${bangumiId}:${episode}:${file}${kind === "sp" ? "::sp" : ""}`;
}

export function localWatchKey(account: string, bangumiId: number, episode: number, file: number, kind?: "tv" | "sp"): string {
  return `ab-watch:${account}:${watchMediaKey(bangumiId, episode, file, kind)}`;
}

/** Historical servers and cached payloads only encode specials in the map key. */
export function progressRows(items: Record<string, WatchProgress>): WatchProgress[] {
  return Object.entries(items).map(([key, row]) => key.endsWith("::sp") ? { ...row, episode_kind: "sp" } : row);
}
