export type PlayerSubtitleRenderMode = "track" | "burn";
export type SubtitleTrackLoadState = "pending" | "loaded" | "failed";

export type SubtitleCandidate = {
  id: string;
  name?: string;
  language?: string;
  language_code?: string;
  render_mode?: string;
  image?: boolean;
  related?: boolean;
  role?: string;
  usable?: boolean;
};

export function normalizeSubtitleRenderMode(value?: string | null): PlayerSubtitleRenderMode {
  return value === "burn" ? "burn" : "track";
}

export function subtitleTrackLoadState(readyState: number, cuesAvailable: boolean): SubtitleTrackLoadState {
  if (readyState === 3) return "failed";
  if (readyState === 2 || cuesAvailable) return "loaded";
  return "pending";
}

function subtitleLanguageRank(item: SubtitleCandidate): number {
  const text = `${item.language || ""} ${item.language_code || ""} ${item.name || ""}`.toLowerCase();
  if (/(简体|简中|简日|simplified|zh-cn|zh-hans|\bchs\b|\bjpsc\b)/i.test(text)) return 0;
  if (/(中文|chinese|\bzho\b|\bchi\b|\bzh\b)/i.test(text) && !/(繁体|繁中|繁日|traditional|zh-tw|zh-hant|\bcht\b|\bjptc\b)/i.test(text)) return 1;
  if (/(繁体|繁中|繁日|traditional|zh-tw|zh-hant|\bcht\b|\bjptc\b)/i.test(text)) return 2;
  return 3;
}

function subtitleLanguageKey(item: SubtitleCandidate): string {
  const rank = subtitleLanguageRank(item);
  if (rank < 3) return `zh-${rank}`;
  return String(item.language_code || item.language || "unknown").trim().toLowerCase() || "unknown";
}

function isSupplementalSubtitle(item: SubtitleCandidate): boolean {
  if (item.role === "supplemental") return true;
  const text = `${item.name || ""} ${item.language || ""}`.toLowerCase();
  return /(annotation|commentary|comments?|signs?\s*(?:&|and|\+)?\s*songs?|歌词|注释|註釋|评论|評論|解说|解說)/i.test(text);
}

/** Keep only usable, related and semantically distinct tracks for one media file. */
export function normalizeSubtitleCandidates<T extends SubtitleCandidate>(items: T[]): T[] {
  const valid = items.filter((item) => Boolean(String(item.id || "").trim()) && item.usable !== false && item.related !== false);
  const primaryLanguages = new Set(valid.filter((item) => !isSupplementalSubtitle(item)).map(subtitleLanguageKey));
  const seen = new Set<string>();
  const result: T[] = [];
  for (const item of valid) {
    if (isSupplementalSubtitle(item) && primaryLanguages.has(subtitleLanguageKey(item))) continue;
    const name = String(item.name || "").toLowerCase().replace(/\.[a-z0-9]{2,5}$/i, "").replace(/[^\p{L}\p{N}]+/gu, " ").trim();
    const key = `${item.id.toLowerCase()}|${name}`;
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(item);
  }
  return result;
}

export function preferredSubtitle<T extends SubtitleCandidate>(items: T[]): T | undefined {
  return normalizeSubtitleCandidates(items)
    .map((item, index) => ({
      item,
      index,
      related: item.related === false ? 1 : 0,
      language: subtitleLanguageRank(item),
      rendering: normalizeSubtitleRenderMode(item.render_mode) === "burn" ? 0 : 1,
    }))
    .sort((left, right) => left.related - right.related || left.language - right.language || left.rendering - right.rendering || left.index - right.index)
    .find((candidate) => candidate.related === 0)?.item;
}

/** Late soft subtitles can attach without changing the media source or user choice. */
export function lateDefaultSubtitle<T extends SubtitleCandidate>(items: T[], userSelected: boolean): T | undefined {
  return lateDefaultSubtitleWithMode(items, userSelected)?.item;
}

export type LateSubtitleSelection<T> = { item: T; renderMode: "track" };

/**
 * 晚到字幕的自动挂载选择。优先软字幕；仅有烧录（内嵌 ASS 等）字幕时也返回它，
 * 但 renderMode 固定 "track"：调用方用服务端 VTT 软挂即时显示，绝不因晚到
 * 字幕重启转码（烧录高保真仍是用户手动选择时的行为）。否则内嵌字幕作品在
 * 目录慢于 1.2s 时会整集没有字幕。
 */
export function lateDefaultSubtitleWithMode<T extends SubtitleCandidate>(items: T[], userSelected: boolean): LateSubtitleSelection<T> | undefined {
  if (userSelected) return undefined;
  const soft = preferredSubtitle(items.filter((item) => !item.image && normalizeSubtitleRenderMode(item.render_mode) === "track"));
  if (soft) return { item: soft, renderMode: "track" };
  const burn = preferredSubtitle(items.filter((item) => !item.image && normalizeSubtitleRenderMode(item.render_mode) === "burn"));
  return burn ? { item: burn, renderMode: "track" } : undefined;
}

type MutableTextTrack = { mode: TextTrackMode };

export function activateSelectedSubtitleTrack(
  tracks: ArrayLike<MutableTextTrack>,
  selectedTrack: MutableTextTrack | undefined,
  enabled: boolean,
): void {
  for (let index = 0; index < tracks.length; index += 1) {
    const track = tracks[index];
    track.mode = enabled && track === selectedTrack ? "showing" : "disabled";
  }
  if (enabled && selectedTrack) selectedTrack.mode = "showing";
}
