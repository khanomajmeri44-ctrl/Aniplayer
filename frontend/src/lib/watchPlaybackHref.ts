/** Selecting an episode requests playback; opening /watch directly still
 * keeps its explicit autoplay opt-in and room playback remains host-owned.
 * SP N 与正片第 N 集共用集号: kind=sp 让服务端候选组只取特典文件。 */
export function watchPlaybackHref(
  bangumiId: number, episode: number, file = 0, kind: "tv" | "sp" = "tv", roomId?: string,
): string {
  const kindQuery = kind === "sp" ? "&kind=sp" : "";
  const roomQuery = roomId ? `&room=${encodeURIComponent(roomId)}` : "";
  return `/watch?bangumi_id=${bangumiId}&episode=${episode}&file=${file}${kindQuery}&autoplay=1${roomQuery}`;
}
