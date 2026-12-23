import { ladderForSource } from "./playbackPolicy";

type StorageLike = Pick<Storage, "getItem" | "setItem">;

const KEY_PREFIX = "ab-player-quality:";

export function manualQualityKey(userId: string): string {
  return `${KEY_PREFIX}${userId || "anonymous"}`;
}

export function readManualQuality(userId: string, storage?: StorageLike): number | null {
  try {
    const target = storage || (typeof localStorage !== "undefined" ? localStorage : null);
    const value = Number(target?.getItem(manualQualityKey(userId)));
    return Number.isInteger(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
}

export function writeManualQuality(userId: string, height: number | null, storage?: StorageLike): void {
  if (!Number.isInteger(height) || Number(height) <= 0) return;
  try {
    const target = storage || (typeof localStorage !== "undefined" ? localStorage : null);
    target?.setItem(manualQualityKey(userId), String(height));
  } catch {
    // Private mode/quota failures must not affect playback.
  }
}

/** A stored height only applies when this source can actually deliver it. */
export function startupManualHeight(
  stored: number | null,
  sourceHeight: number,
  options?: ReadonlyArray<{ height: number }>,
): number | null {
  if (stored === null || !Number.isInteger(stored) || stored <= 0) return null;
  if (!Number.isFinite(sourceHeight) || sourceHeight <= 0 || stored > sourceHeight) return null;
  const available = (options || []).map((item) => Number(item.height)).filter((height) => Number.isFinite(height) && height > 0);
  if (available.length > 0 && !available.includes(stored)) return null;
  return stored;
}

export type ManualStartupPlan = {
  height: number | null;
  profile: string | null;
  /** A lower stored height needs a transcode; equal height can stay direct. */
  downgrade: boolean;
};

export function planManualStartup(
  stored: number | null,
  sourceHeight: number,
  options?: ReadonlyArray<{ height: number }>,
): ManualStartupPlan {
  const height = startupManualHeight(stored, sourceHeight, options);
  if (height === null) return { height: null, profile: null, downgrade: false };
  const downgrade = height < sourceHeight;
  const profile = downgrade
    ? ladderForSource(sourceHeight).find((item) => item.height === height)?.id ?? null
    : null;
  return { height, profile, downgrade };
}
