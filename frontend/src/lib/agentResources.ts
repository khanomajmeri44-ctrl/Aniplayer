/**
 * 从小寻回复文本中通用提取可一键复制的资源链接（磁力链接、.torrent 种子、ed2k、夸克分享链接）。
 * 不依赖模型是否使用 render_ui 或代码块包裹，只要回复中给出了资源链接就自动呈现复制入口。
 */
import { tNow } from "../i18n";

export type CopyableResourceKind = "magnet" | "torrent" | "ed2k" | "quark";

export interface CopyableResource {
  kind: CopyableResourceKind;
  value: string;
  label: string;
  detail?: string;
}

const RESOURCE_PATTERN =
  /(magnet:\?xt=urn:[^\s`"'<>()[\]]+|ed2k:\/\/\|file\|[^\s`"'<>()[\]]+|https?:\/\/[^\s`"'<>()[\]]+\.torrent(?:\?[^\s`"'<>()[\]]*)?|https?:\/\/pan\.quark\.cn\/s\/[A-Za-z0-9_-]+(?:\?[^\s`"'<>()[\]]*)?)/gi;

function trimTrailingPunctuation(raw: string): string {
  return raw.replace(/[.,;!?。，；！？、]+$/, "");
}

function extractMagnetDisplayName(magnet: string): string | undefined {
  const match = magnet.match(/[?&]dn=([^&]+)/i);
  if (!match?.[1]) return undefined;
  try {
    const decoded = decodeURIComponent(match[1].replace(/\+/g, " ")).trim();
    if (!decoded) return undefined;
    return decoded.length > 36 ? `${decoded.slice(0, 35)}…` : decoded;
  } catch {
    return undefined;
  }
}

function classifyResource(value: string): CopyableResourceKind {
  const low = value.toLowerCase();
  if (low.startsWith("magnet:")) return "magnet";
  if (low.startsWith("ed2k:")) return "ed2k";
  if (low.includes("pan.quark.cn/s/")) return "quark";
  return "torrent";
}

function kindTitle(kind: CopyableResourceKind): string {
  switch (kind) {
    case "magnet":
      return tNow("agent.resources.copyMagnet");
    case "torrent":
      return tNow("agent.resources.copyTorrent");
    case "ed2k":
      return tNow("agent.resources.copyEd2k");
    case "quark":
      return tNow("agent.resources.copyQuark");
  }
}

export function extractCopyableResources(content: string, limit = 8): CopyableResource[] {
  if (!content) return [];
  const seen = new Set<string>();
  const raw: { kind: CopyableResourceKind; value: string; detail?: string }[] = [];
  for (const match of content.matchAll(RESOURCE_PATTERN)) {
    const cleaned = trimTrailingPunctuation(match[1] || "");
    if (!cleaned) continue;
    const dedupKey = cleaned.toLowerCase().startsWith("magnet:")
      ? (cleaned.match(/btih:([0-9a-zA-Z]{32,40})/i)?.[1]?.toLowerCase() || cleaned.toLowerCase())
      : cleaned;
    if (seen.has(dedupKey)) continue;
    seen.add(dedupKey);
    const kind = classifyResource(cleaned);
    const detail = kind === "magnet" ? extractMagnetDisplayName(cleaned) : undefined;
    raw.push({ kind, value: cleaned, detail });
    if (raw.length >= limit) break;
  }

  const kindCounts = new Map<CopyableResourceKind, number>();
  for (const item of raw) {
    kindCounts.set(item.kind, (kindCounts.get(item.kind) ?? 0) + 1);
  }
  const kindIndex = new Map<CopyableResourceKind, number>();

  return raw.map((item) => {
    const idx = (kindIndex.get(item.kind) ?? 0) + 1;
    kindIndex.set(item.kind, idx);
    const total = kindCounts.get(item.kind) ?? 1;
    const base = kindTitle(item.kind);
    const label = total > 1 ? `${base} #${idx}` : base;
    return {
      kind: item.kind,
      value: item.value,
      label,
      ...(item.detail ? { detail: item.detail } : {}),
    };
  });
}
