// SMB 共享名多选选择器的纯逻辑: 勾选切换/手动添加/候选合并/批量命名与重试队列。
// 组件(MediaRootsPanel SmbRootEditor)只做渲染与网络, 决策全部在这里, 便于单测。
// 展示文案约定: comment 标注是用户可见文案, 调用时经 tNow 以当前语言解析。
import { tNow } from "../i18n";

export type SmbShareOption = { name: string; comment?: string };

/** 点选切换: 已选则移除, 未选则追加。保持首次选择的顺序, 去重按精确匹配。 */
export function toggleShare(selected: string[], share: string): string[] {
  const name = share.trim();
  if (!name) return selected;
  return selected.includes(name) ? selected.filter((item) => item !== name) : [...selected, name];
}

/**
 * 手动输入加入选择: 去首尾空白, 空输入原样返回(accepted=false),
 * 与已有选择精确重复时不重复加入(accepted=false 但保序)。
 */
export function addManualShare(
  selected: string[],
  text: string,
): { selected: string[]; accepted: boolean } {
  const name = text.trim();
  if (!name) return { selected, accepted: false };
  if (selected.includes(name)) return { selected, accepted: false };
  return { selected: [...selected, name], accepted: true };
}

/**
 * 渲染用的候选芯片: 服务器发现的共享在前(保持服务器返回顺序), 手动输入
 * 但服务器列表里没有的追加在后(comment 标注「手动输入」), 便于反选。
 */
export function mergeShareOptions(
  shares: SmbShareOption[],
  selected: string[],
): SmbShareOption[] {
  const known = new Set(shares.map((share) => share.name));
  const extras = selected
    .filter((name) => !known.has(name))
    .map((name) => ({ name, comment: tNow("set.shares.manualEntry") }));
  return [...shares, ...extras];
}

/** 批量创建时的显示名: 多选共享时逐个追加共享名后缀, 单选保持原名。 */
export function smbRootName(base: string, share: string, multiple: boolean): string {
  const trimmed = base.trim();
  return multiple ? `${trimmed} · ${share}` : trimmed;
}

/**
 * 创建后是否设为首要目录: 只有单选共享时才有明确目标; 批量创建多个共享
 * 时后端会逐个创建, 不能把同一个 is_primary 意图套到多个目录上。
 */
export function smbMakePrimary(selected: readonly string[], draftPrimary: boolean): boolean {
  return selected.length === 1 && draftPrimary;
}

/** 本轮仍需创建的共享 = 全部选择 - 已成功(重试只补失败的)。 */
export function shareCreationQueue(selected: string[], succeeded: string[]): string[] {
  const done = new Set(succeeded);
  return selected.filter((share) => !done.has(share));
}
