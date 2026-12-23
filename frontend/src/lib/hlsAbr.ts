// hls.js ABR 配置与层级决策：纯逻辑，可测。
// 关键约束：保守起播只能用 startLevel（设置 currentLevel 会进入
// manualLevel 手动固定层级，关闭自动选档——那不是 ABR）。

export type HlsLevelLike = { height?: number; bitrate?: number; maxBitrate?: number; uri?: string; url?: string[];
  details?: { live: boolean; fragments: readonly ({ start: number; duration: number; gap?: boolean } | null)[] };
};

export type HlsInstanceLike = {
  levels?: HlsLevelLike[];
  startLevel: number;
  currentLevel: number;
  autoLevelCapping: number;
  autoLevelEnabled: boolean;
  nextAutoLevel: number;
  /** Public hls.js smooth selector. -1 retains automatic mode. */
  nextLevel?: number;
  config?: { minAutoBitrate: number };
};

/** Native ABR must not descend into the legacy master's sub-HD tier. */
export function applyAutoHdFloor(hls: HlsInstanceLike, sourceHeight: number): boolean {
  if (!hls.config) return false;
  if (sourceHeight > 0 && sourceHeight < 720) { hls.config.minAutoBitrate = 0; return true; }
  const levels = hls.levels || [];
  const allowed = levels.map((level, index) => ({ ...level, index }))
    .filter((level) => Number(level.height) >= 720 && Number(level.height) <= 1080);
  if (!allowed.length) return false;
  const minimum = Math.min(...allowed.map((level) => Number(level.maxBitrate || level.bitrate || 0)));
  if (!(minimum > 0)) return false;
  const first = allowed[0].index, last = allowed.at(-1)!.index;
  if (levels.slice(first, last + 1).some((level) => Number(level.height) < 720 || Number(level.height) > 1080)
    || levels.slice(0, first).some((level) => Number(level.maxBitrate || level.bitrate || 0) >= minimum)) return false;
  hls.config.minAutoBitrate = minimum;
  if (hls.autoLevelCapping >= 0 && hls.autoLevelCapping < first) hls.autoLevelCapping = -1;
  if (last < levels.length - 1) hls.autoLevelCapping = last;
  return true;
}

/** Keep server-advertised source-height variants on hls.js native ABR.
 * The legacy HD cap and fixed-profile recovery cannot describe this ladder. */
export function configureSourceHeightAuto(hls: HlsInstanceLike, sourceHeight: number, initialBudgetKbps?: number): boolean {
  const ceiling = Math.floor(sourceHeight / 2) * 2;
  const floor = ceiling < 720 ? ceiling : ceiling === 720 ? 480 : ceiling > 1080 ? 1080 : 720;
  const levels = hls.levels ?? [];
  if (!Number.isFinite(ceiling) || ceiling < 2 || sourceHeight > 2160 || levels.length !== 2
    || !levels.some(level => level.height === ceiling)
    || levels.some(level => !level.height || level.height < floor || level.height > ceiling
      || !Number.isFinite(Number(level.maxBitrate || level.bitrate))
      || !(Number(level.maxBitrate || level.bitrate) > 0))) return false;
  const cost = (level: HlsLevelLike) => Number(level.maxBitrate || level.bitrate);
  if (hls.config) hls.config.minAutoBitrate = 0;
  const cheap = cost(levels[0]) <= cost(levels[1]) ? 0 : 1;
  const expensive = 1 - cheap;
  hls.startLevel = initialBudgetKbps !== undefined && Number.isFinite(initialBudgetKbps)
    && cost(levels[expensive]) <= initialBudgetKbps * 1000 ? expensive : cheap;
  hls.autoLevelCapping = -1;
  return true;
}

export type HlsEventsLike = {
  MANIFEST_PARSED: string;
  LEVEL_SWITCHED: string;
};

/** 起播层级：高度 ≤ startMaxHeight 的最高层；无匹配返回 -1（hls.js 默认）。 */
export function conservativeStartLevel(levels: HlsLevelLike[], startMaxHeight: number): number {
  const candidates = levels
    .map((level, index) => ({ index, height: Number(level.height || 0) }))
    .filter((level) => level.height > 0 && level.height <= startMaxHeight);
  if (candidates.length === 0) return -1;
  return Math.max(...candidates.map((level) => level.index));
}

/**
 * 自动模式保守起播：只设置 startLevel，绝不触碰 currentLevel。
 * 返回是否配置成功（层级不足时保持 hls.js 默认行为）。
 */
export function applyConservativeStart(hls: HlsInstanceLike, startMaxHeight: number): boolean {
  const levels = hls.levels || [];
  const startIndex = conservativeStartLevel(levels, startMaxHeight);
  if (startIndex < 0) return false;
  hls.startLevel = startIndex;
  return true;
}

/** capping：限制自动选档的最高层（-1 表示不限制）。 */
export function applyLevelCapping(hls: HlsInstanceLike, maxHeight: number): boolean {
  const levels = hls.levels || [];
  const allowed = levels
    .map((level, index) => ({ index, height: Number(level.height || 0) }))
    .filter((level) => level.height > 0 && level.height <= maxHeight);
  if (allowed.length === 0) return false;
  hls.autoLevelCapping = Math.max(...allowed.map((level) => level.index));
  return true;
}

/**
 * 自动降档在 ABR 会话中的语义：把 capping 收紧到“当前活动层的下一层”，
 * hls.js 仍在允许的层级间自适应（这是真实 ABR，不是重建）。
 * 已在最低层时返回 null（由应用层决定是否走重建路径并明确告知重新缓冲）。
 */
export function tightenCappingForDowngrade(
  hls: HlsInstanceLike,
  levels: HlsLevelLike[],
  minimumHeight = 0,
): number | null {
  const activeHeight = Number(levels[hls.currentLevel]?.height || 0);
  if (!activeHeight) return null;
  const sorted = levels
    .map((level, index) => ({ index, height: Number(level.height || 0) }))
    .filter((level) => level.height > 0)
    .sort((left, right) => left.height - right.height);
  if (sorted.length < 2) return null;
  const activeIndex = sorted.findIndex((level) => level.height === activeHeight);
  const position = activeIndex >= 0 ? activeIndex : sorted.length - 1;
  if (position <= 0) return null; // 已在最低层
  const target = sorted[position - 1];
  if (target.height < minimumHeight) return null;
  hls.autoLevelCapping = target.index;
  return target.height;
}

/** 当前活动层级对应的高度（用于应用层把 ABR 层映射回档位阶梯）。 */
export function activeLevelHeight(hls: HlsInstanceLike): number {
  const levels = hls.levels || [];
  return Number(levels[hls.currentLevel]?.height || 0);
}
