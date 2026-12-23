export type AiSubtitleTrackRole = "dialogue" | "op" | "ed" | "lyric" | "ambient";
export type AiSubtitleSpeakerVariant = "primary" | "alt" | "alt2" | "ambient";

export type AiSubtitleCue = {
  id: string;
  start: number;
  end: number;
  track: AiSubtitleTrackRole;
  speaker: AiSubtitleSpeakerVariant;
  zh: string;
  src?: string;
  region?: "top" | "middle" | "bottom";
  writing?: "horizontal-tb" | "vertical-rl" | "vertical-lr";
};

const TIMING_RE = /^(?<start>(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s+-->\s+(?<end>(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})(?<settings>[^\r\n]*)$/;

function parseTimestamp(raw: string): number | null {
  const parts = raw.trim().replace(",", ".").split(":");
  if (parts.length < 2 || parts.length > 3) return null;
  const nums = parts.map((p) => Number(p));
  if (nums.some((n) => !Number.isFinite(n) || n < 0)) return null;
  if (nums.length === 3) return nums[0] * 3600 + nums[1] * 60 + nums[2];
  return nums[0] * 60 + nums[1];
}

function decodeHtmlEntities(input: string): string {
  return input
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&nbsp;/g, " ");
}

function stripVttTags(line: string): string {
  return decodeHtmlEntities(line.replace(/<\/?(?:c(?:\.[^>\s]+)*|i|b|u|v(?:\s+[^>]*)?|lang(?:\s+[^>]*)?|ruby|rt)>/gi, "")).trim();
}

function detectTrackRole(settings: string, body: string): AiSubtitleTrackRole {
  const trackMatch = settings.match(/(?:^|\s)x-track:(op|ed|lyric|dialogue|ambient)\b/i);
  if (trackMatch) {
    return trackMatch[1].toLowerCase() as AiSubtitleTrackRole;
  }
  if (/<c\.ani-op\b/i.test(body)) return "op";
  if (/<c\.ani-ed\b/i.test(body)) return "ed";
  if (/<c\.ani-lyric\b/i.test(body)) return "lyric";
  if (/(?:^|\s)x-role:song\b/i.test(settings)) return "op";
  return "dialogue";
}

function detectSpeaker(settings: string, track: AiSubtitleTrackRole): AiSubtitleSpeakerVariant {
  if (track === "ambient") return "ambient";
  const match = settings.match(/(?:^|\s)x-speaker:(primary|alt|alt2|ambient)\b/i);
  if (match) return match[1].toLowerCase() as AiSubtitleSpeakerVariant;
  return "primary";
}

function detectRegion(settings: string): "top" | "middle" | "bottom" | undefined {
  const match = settings.match(/(?:^|\s)x-region:(top|middle|bottom)\b/i);
  return match ? (match[1].toLowerCase() as "top" | "middle" | "bottom") : undefined;
}

function detectWriting(settings: string): "horizontal-tb" | "vertical-rl" | "vertical-lr" | undefined {
  const match = settings.match(/(?:^|\s)x-writing:(horizontal-tb|vertical-rl|vertical-lr)\b/i);
  return match ? (match[1].toLowerCase() as "horizontal-tb" | "vertical-rl" | "vertical-lr") : undefined;
}

export function parseAiSubtitleVtt(vttText: string): AiSubtitleCue[] {
  const normalized = String(vttText || "").replace(/^\uFEFF/, "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const blocks = normalized.split(/\n\s*\n/);
  const cues: AiSubtitleCue[] = [];
  let seq = 0;

  for (const rawBlock of blocks) {
    const lines = rawBlock.split("\n").map((l) => l.trimEnd());
    let timingIdx = -1;
    let match: RegExpMatchArray | null = null;
    for (let i = 0; i < lines.length; i += 1) {
      const m = lines[i].trim().match(TIMING_RE);
      if (m) {
        timingIdx = i;
        match = m;
        break;
      }
    }
    if (!match || timingIdx < 0) continue;
    const start = parseTimestamp(match.groups?.start ?? "");
    const end = parseTimestamp(match.groups?.end ?? "");
    if (start === null || end === null || end <= start) continue;

    const settings = (match.groups?.settings ?? "").trim();
    const rawBodyLines = lines.slice(timingIdx + 1).filter((l) => l.trim().length > 0);
    if (rawBodyLines.length === 0) continue;

    const joinedRawBody = rawBodyLines.join("\n");
    const track = detectTrackRole(settings, joinedRawBody);
    const speaker = detectSpeaker(settings, track);
    const region = detectRegion(settings);
    const writing = detectWriting(settings);

    const zhLines: string[] = [];
    const srcLines: string[] = [];
    let hasExplicitRoleClasses = false;
    for (const rawLine of rawBodyLines) {
      const clean = stripVttTags(rawLine);
      if (!clean) continue;
      if (/<c\.[^>\s]*-zh\b/i.test(rawLine)) {
        hasExplicitRoleClasses = true;
        zhLines.push(clean);
      } else if (/<c\.[^>\s]*-src\b/i.test(rawLine)) {
        hasExplicitRoleClasses = true;
        srcLines.push(clean);
      } else {
        zhLines.push(clean);
      }
    }

    let zh: string;
    let src: string | undefined;
    if (hasExplicitRoleClasses) {
      zh = zhLines.join("\n") || srcLines.join("\n");
      src = zhLines.length > 0 && srcLines.length > 0 ? srcLines.join("\n") : undefined;
    } else if (zhLines.length >= 2) {
      // Backend ass_to_vtt merges bilingual CN (above) + JP (below) into one cue.
      zh = zhLines[0];
      src = zhLines.slice(1).join("\n");
    } else {
      zh = zhLines[0] ?? "";
    }
    if (!zh) continue;

    seq += 1;
    cues.push({
      id: `ai-cue-${seq}`,
      start,
      end,
      track,
      speaker,
      zh,
      src,
      region,
      writing,
    });
  }

  return cues;
}

export function activeAiSubtitleCues(cues: readonly AiSubtitleCue[], currentTimeSec: number): AiSubtitleCue[] {
  if (!Number.isFinite(currentTimeSec) || cues.length === 0) return [];
  const active: AiSubtitleCue[] = [];
  for (const cue of cues) {
    if (currentTimeSec >= cue.start && currentTimeSec < cue.end) {
      active.push(cue);
    }
  }
  return active;
}
