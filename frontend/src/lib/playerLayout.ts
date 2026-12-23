export function shouldRotatePlayer(width: number, height: number, mobile: boolean): boolean {
  return mobile && Number.isFinite(width) && Number.isFinite(height) && height > width;
}

export function fullscreenPresentation(mobile: boolean, nativeSupported: boolean): "native" | "soft" {
  return !mobile && nativeSupported ? "native" : "soft";
}

export function playbackMediaKey(bangumiId: number, episode: number, file: number, kind = "tv"): string {
  return `${bangumiId}:${episode}:${file}${kind === "sp" ? ":sp" : ""}`;
}

export function nextEpisodeAfter<T extends { episode: number; kind?: string; playable: boolean }>(
  episodes: T[],
  currentEpisode: number,
  kind: string = "tv",
): T | undefined {
  // SP 与正片共用集号: 下一集只在同 kind 内寻找, 避免看完特典跳去正片第 2 集。
  const sameKind = episodes.filter((item) => (item.kind || "tv") === kind);
  const index = sameKind.findIndex((item) => item.episode === currentEpisode);
  if (index < 0) return undefined;
  const next = sameKind[index + 1];
  return next?.playable ? next : undefined;
}

export function toggledPlaybackIntent(currentIntent: boolean, loading: boolean, mediaPaused: boolean): boolean {
  return !(currentIntent || (!loading && !mediaPaused));
}
