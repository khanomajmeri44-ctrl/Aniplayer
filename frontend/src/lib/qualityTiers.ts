// 清晰度档位收敛 (2026-11-04 用户需求): 展示层固定标签集
// 【原画X / 4K / 1080p / 720p / 自动】, 只显示源真实存在的档位。
// 纯函数, 无 DOM/网络副作用; 选择动作仍路由到既有
// selectPlaybackMode/switchQuality, 不改 ABR 行为。

import { tNow } from "../i18n";

export type QualityTierKind = "original" | "tier" | "auto";

export type QualityTier = {
  key: string;
  kind: QualityTierKind;
  /** tier 档的目标高度; 原画档为源高度(未知时 null); 自动档 null。 */
  height: number | null;
  label: string;
};

/** 自动码率档候选(不含原画): 从高到低。 */
const AUTO_TIER_HEIGHTS = [2160, 1080, 720] as const;

export function tierHeightLabel(height: number): string {
  if (height >= 2000 && height < 3000) return "4K";
  return `${height}P`;
}

/**
 * 源高度 → 展示档位列表(顺序: 原画、自动码率档从高到低、自动)。
 *
 * 规则:
 * - 原画恒显示, 标签带源分辨率(如「原画1080P」「原画480P」), 保留原分辨率与码率。
 * - 自动码率档取 {4K, 1080P, 720P} 中 ≤ 源高度的项。
 * - 源高度 < 720 时额外补一个与源同高的低清档(如 480P 源 → 原画480P/480P/自动)。
 * - 「自动」恒显示(= 现有 ABR 默认)。
 * - 源高度未知(元数据缺失): 展示 1080P/720P 两档(不臆造 4K 或低清档)。
 */
export function qualityTiersForSource(sourceHeight: number | null | undefined): QualityTier[] {
  const height = Number(sourceHeight || 0);
  const known = Number.isFinite(height) && height > 0;
  // 展示标签调用时取当前语言（本函数仅被组件渲染路径调用，语言切换后重渲染即刷新）。
  const originalLabel = known
    ? tNow("watch.qualityTiers.originalWithTier", { tier: tierHeightLabel(height) })
    : tNow("watch.qualityTiers.original");
  const tiers: QualityTier[] = [
    {
      key: "original",
      kind: "original",
      height: known ? height : null,
      label: originalLabel,
    },
  ];
  if (known) {
    for (const candidate of AUTO_TIER_HEIGHTS) {
      if (candidate <= height) {
        tiers.push({ key: `tier-${candidate}`, kind: "tier", height: candidate, label: tierHeightLabel(candidate) });
      }
    }
    if (height < 720) {
      tiers.push({ key: `tier-${height}`, kind: "tier", height, label: tierHeightLabel(height) });
    }
  } else {
    tiers.push({ key: "tier-1080", kind: "tier", height: 1080, label: "1080P" });
    tiers.push({ key: "tier-720", kind: "tier", height: 720, label: "720P" });
  }
  tiers.push({ key: "auto", kind: "auto", height: null, label: tNow("watch.qualityTiers.auto") });
  return tiers;
}

/** 菜单高亮判定: data-saver 属于自动家族(内部模式保留, 入口按用户指令收敛)。 */
export function isTierSelected(
  tier: QualityTier,
  state: { mode: string; manualHeight: number | null; actualHeight: number | null },
): boolean {
  if (tier.kind === "original") return state.mode === "original";
  if (tier.kind === "auto") return state.mode === "auto" || state.mode === "data-saver";
  if (tier.height == null) return false;
  if (state.mode !== "manual") return false;
  return state.manualHeight === tier.height || (state.manualHeight == null && state.actualHeight === tier.height);
}
