/**
 * 目录域载荷文案的查看时渲染（B2 目录码）。
 *
 * 载荷语言中立：episode_statuses/剧集行携带 status_code/tooltip_lines/
 * retry_unavailable_reason_code/name_fallback/kind 等码或键，Web 在查看边界
 * 按当前界面语言渲染；旧后端行无码 → 按已存中文文本兜底（与 B1 jobText
 * 同模式）。中文兼容字段（status_text/tooltip/label/name）由服务端继续输出。
 */
import { isMessageKey, type TranslateFn } from "../i18n";
import type { CatalogTooltipLine, EpisodeStatus, SeriesEntry } from "../types";

/** 细粒度状态优先, 旧后端回退存量中文, 再回退粗粒度状态键。 */
export function episodeStatusText(
  row: Pick<EpisodeStatus, "status" | "status_text" | "status_code">,
  t: TranslateFn,
): string {
  if (row.status_code) {
    const key = `catalog.status.${row.status_code}`;
    if (isMessageKey(key)) return t(key);
  }
  if (row.status_text) return row.status_text;
  return coarseEpisodeStatusText(row.status, t) || row.status;
}

/** 旧后端粗粒度 status → 目录键(与原 DetailPage EPISODE_STATE_LABELS 同集)。 */
const COARSE_STATUS_KEYS: Record<string, string> = {
  incomplete: "catalog.status.incomplete",
  missing: "catalog.status.missing",
  downloading: "catalog.status.downloading",
  upcoming: "catalog.status.not_aired",
  ok: "catalog.status.landed",
  partial: "catalog.status.partial",
  unknown: "catalog.status.unknown",
};

/** 旧后端粗粒度 status（DetailPage 原 EPISODE_STATE_LABELS 的键化版本）。 */
export function coarseEpisodeStatusText(status: string | undefined, t: TranslateFn): string {
  if (!status) return "";
  const key = COARSE_STATUS_KEYS[status];
  return key && isMessageKey(key) ? t(key) : "";
}

/** 换源/实时下载阶段（downloads/episode_status.py 的中立 stage 码）。 */
export function stageText(stage: string | null | undefined, t: TranslateFn): string | null {
  if (!stage) return null;
  const key = `catalog.stage.${stage}`;
  return isMessageKey(key) ? t(key) : null;
}

function renderLine(line: CatalogTooltipLine, t: TranslateFn): string | null {
  if (!isMessageKey(line.key)) return null;
  return t(line.key, line.params);
}

/**
 * 状态明细整段：前两行（集号/状态）由行内字段渲染，其余行走 tooltip_lines
 * 键；任一行键未知（服务端比前端新）→ 整段回退中文 tooltip 原文。
 */
export function episodeTooltipText(
  row: Pick<EpisodeStatus, "episode" | "display_episode" | "status" | "status_text" | "status_code" | "tooltip" | "tooltip_lines">,
  t: TranslateFn,
): string {
  const lines = row.tooltip_lines;
  if (!lines || lines.length === 0) return row.tooltip || "";
  const head = [
    t("catalog.tooltip.episode", { n: row.display_episode ?? row.episode }),
    t("catalog.tooltip.status", { status: episodeStatusText(row, t) }),
  ];
  const rendered = lines.map((line) => renderLine(line, t));
  if (rendered.some((value) => value === null)) return row.tooltip || "";
  return [...head, ...rendered].join("\n");
}

/** 重下不可用原因（独立字段；tooltip 已含同文案行时不重复渲染）。 */
export function retryUnavailableReason(
  row: Pick<EpisodeStatus, "retry_unavailable_reason" | "retry_unavailable_reason_code">,
  t: TranslateFn,
): string {
  if (row.retry_unavailable_reason_code) {
    const key = `catalog.tooltip.retryReason.${row.retry_unavailable_reason_code}`;
    if (isMessageKey(key)) return t(key);
  }
  return row.retry_unavailable_reason || "";
}

/** 季度/篇章标签：kind 枚举 + season 参数, 弧段名(上游标题数据)原样随行。 */
export function installmentLabel(
  kind: string | undefined,
  season: number | undefined,
  arc: string | undefined,
  t: TranslateFn,
): string {
  let base: string;
  if (kind === "movie" || kind === "ova" || kind === "reedit" || kind === "recap") {
    base = t(`catalog.installment.${kind}`);
  } else {
    base = t("catalog.installment.season", { season: season ?? 1 });
  }
  return kind === "tv" && arc ? `${base} ${arc}` : base;
}

export function seriesEntryLabel(entry: Pick<SeriesEntry, "kind" | "season" | "arc" | "label">, t: TranslateFn): string {
  // 仅当行携带 arc 字段(新后端)才按码渲染; 旧行/本地缓存(无 arc 但 label 可能
  // 已含弧段名)按存量 label 原样显示, 避免丢弧段。
  if (entry.kind && entry.arc !== undefined) {
    return installmentLabel(entry.kind, entry.season, entry.arc, t);
  }
  return entry.label;
}

/** 系列内篇章标签: 同一 kind+season 组合出现多次时(如两个条目都是第 1 季)
 * 追加各条目标题消歧——通用规则, 不做任何字符串特判。 */
export function seriesEntryLabels(
  entries: ReadonlyArray<SeriesEntry>,
  t: TranslateFn,
): string[] {
  const base = entries.map((entry) => seriesEntryLabel(entry, t));
  const counts = new Map<string, number>();
  for (const label of base) counts.set(label, (counts.get(label) ?? 0) + 1);
  return entries.map((entry, index) => {
    const label = base[index];
    if ((counts.get(label) ?? 0) <= 1) return label;
    const title = String(entry.title || "").trim();
    return title && title !== label ? `${label} · ${title}` : label;
  });
}

/** 集名兜底（episode_catalog name_fallback）：无任何元数据时按 kind 渲染。 */
export function episodeName(
  row: { name?: string; name_fallback?: "tv" | "sp" | null; display_episode?: number; episode: number } | undefined | null,
  t: TranslateFn,
): string {
  if (!row) return "";
  if (row.name_fallback) {
    const key = row.name_fallback === "sp" ? "catalog.episodeName.sp" : "catalog.episodeName.tv";
    return t(key, { n: row.display_episode ?? row.episode });
  }
  return row.name || "";
}

/** 播放来源标签（本地媒体虚拟源的兜底名）。 */
export function sourceLabel(label: string | undefined, kind: string | null | undefined, t: TranslateFn): string {
  if (kind === "local_media") return t("catalog.localMedia");
  return label || t("catalog.localMedia");
}

/** 片库卡字幕组行（本地媒体泛称 / 未记录字幕组兜底）。 */
export function groupName(name: string | undefined, groupKind: string | undefined, t: TranslateFn): string {
  if (groupKind === "local_media") return t("catalog.localMedia");
  return name || t("catalog.noGroup");
}
