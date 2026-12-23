// Weak-network playback policy: bounded-bitrate ladder, throughput
// estimation and conservative auto-downgrade decisions. Pure logic only —
// DOM/网络副作用留在 WatchPage / playerRuntime。

import { tNow } from "../i18n";

export type PlaybackMode = "auto" | "data-saver" | "original" | "manual";

export type PlaybackProfile = {
  id: string;
  height: number;
  label: string;
  videoKbps: number;
  audioKbps: number;
  /** 视频+音频总预算（不含容器开销），客户端选档依据。 */
  totalKbps: number;
};

export const TRANSCODE_PROFILES: PlaybackProfile[] = [
  { id: "p360", height: 360, label: "360P", videoKbps: 450, audioKbps: 64, totalKbps: 514 },
  { id: "p480", height: 480, label: "480P", videoKbps: 800, audioKbps: 96, totalKbps: 896 },
  { id: "p720", height: 720, label: "720P", videoKbps: 1500, audioKbps: 96, totalKbps: 1596 },
  { id: "p1080", height: 1080, label: "1080P", videoKbps: 3000, audioKbps: 128, totalKbps: 3128 },
];

export function profileById(id: string | null | undefined): PlaybackProfile | null {
  if (!id) return null;
  return TRANSCODE_PROFILES.find((profile) => profile.id === id) || null;
}

/** 不上采样：档位高于源高度时跳过。 */
export function ladderForSource(sourceHeight: number | null | undefined): PlaybackProfile[] {
  const height = Number(sourceHeight || 0);
  if (!Number.isFinite(height) || height <= 0) return TRANSCODE_PROFILES;
  return TRANSCODE_PROFILES.filter((profile) => profile.height <= height);
}

/** Unmeasured automatic fallback, never a claim about a measured R-D envelope. */
export function automaticProfilesForSource(ladder: PlaybackProfile[], sourceHeight?: number | null): PlaybackProfile[] {
  const height = Number(sourceHeight || Math.max(0, ...ladder.map((profile) => profile.height)));
  return height > 0 && height < 720
    ? ladder.filter((profile) => profile.height <= height)
    : ladder.filter((profile) => profile.height >= 720 && profile.height <= 1080);
}

export function downgradeTarget(ladder: PlaybackProfile[], currentId: string | null): PlaybackProfile | null {
  if (ladder.length === 0) return null;
  if (!currentId) return ladder[0];
  const index = ladder.findIndex((profile) => profile.id === currentId);
  // 已在最低档：没有更低的档位可降。
  if (index === 0) return null;
  if (index < 0) return ladder[0];
  return ladder[index - 1] || ladder[0];
}

/**
 * 未测量时的兼容起播：高清源自动模式从720P起步，
 * 省流量从最低可用档起步；原画/手动模式不走转码档位（返回 null）。
 */
export function initialProfileForMode(
  mode: PlaybackMode,
  ladder: PlaybackProfile[],
): PlaybackProfile | null {
  if (mode === "manual" || mode === "original") return null;
  if (ladder.length === 0) return null;
  if (mode === "data-saver") return ladder[0];
  const automatic = automaticProfilesForSource(ladder);
  return automatic.find((profile) => profile.id === "p720") || automatic.at(-1) || null;
}

/**
 * 平滑吞吐估计。输入应为“成功分片”的传输样本；
 * 缓存命中、失败传输、尚未生成的分片不应喂进来。
 */
export class ThroughputEstimator {
  private smoothedKbps: number | null = null;

  constructor(private readonly alpha = 0.3) {}

  sample(bytes: number, durationMs: number): void {
    if (!Number.isFinite(bytes) || bytes <= 0 || !Number.isFinite(durationMs) || durationMs <= 0) return;
    // Completed uncached payload clocks are already validated by the caller.
    // Bound timer quantization at1ms; a100ms floor makes small fast segments
    // look like network pressure purely because they contain fewer bytes.
    const kbps = (bytes * 8) / Math.max(durationMs, 1); // kbit/s
    // Completed uncached payloads remain evidence even when slow. Lower the
    // budget immediately; require sustained faster delivery to raise it again.
    this.smoothedKbps = this.smoothedKbps === null || kbps < this.smoothedKbps
      ? kbps : this.smoothedKbps * (1 - this.alpha) + kbps * this.alpha;
  }

  get kbps(): number | null {
    return this.smoothedKbps === null ? null : Math.round(this.smoothedKbps);
  }

  reset(): void {
    this.smoothedKbps = null;
  }
}

export type AutoDowngradeInput = {
  currentProfileId: string | null;
  sourceHeight?: number;
  ladder: PlaybackProfile[];
  /** 平滑吞吐（kbit/s），未知时为 null。 */
  throughputKbps: number | null;
  /** currentTime 所在连续区间的可播秒数。 */
  bufferedAheadSeconds: number;
  /** 最近一个分片的“下载秒数/媒体秒数”，赶不上时下载秒数更大。 */
  fragDownloadSeconds: number | null;
  fragMediaSeconds: number | null;
  /** 观察窗口内的有效卡顿次数（排除 seek/手动暂停）。 */
  recentStalls: number;
  playbackRate: number;
  /** 降档冷却中不再继续降。 */
  cooldownActive: boolean;
  saveDataHint?: boolean;
};

export type AutoDowngradeDecision =
  | { action: "stay" }
  | { action: "downgrade"; toId: string; reason: string };

export const WEAK_NETWORK_THRESHOLDS = {
  /** 目标码率×倍速占估计吞吐的比例上限（65%~75% 取保守端）。 */
  throughputRatio: 0.65,
  /** 剩余缓冲低于该秒数才考虑降档。 */
  lowBufferSeconds: 6,
  /** 窗口内两次有效卡顿即降档。 */
  stallCount: 2,
  stallWindowMs: 30_000,
};

export function decideAutoDowngrade(input: AutoDowngradeInput): AutoDowngradeDecision {
  if (input.cooldownActive) return { action: "stay" };
  const ladder = automaticProfilesForSource(input.ladder, input.sourceHeight);
  if (input.currentProfileId && !ladder.some((profile) => profile.id === input.currentProfileId)) return { action: "stay" };
  const target = input.currentProfileId ? downgradeTarget(ladder, input.currentProfileId)
    : ladder.filter((profile) => profile.height < Number(input.sourceHeight || ladder.at(-1)?.height || 0)).at(-1)
      || ladder.at(-1) || null;
  if (!target) return { action: "stay" };
  const rate = Number.isFinite(input.playbackRate) && input.playbackRate > 0 ? input.playbackRate : 1;
  const lowBuffer = Number.isFinite(input.bufferedAheadSeconds)
    ? input.bufferedAheadSeconds < WEAK_NETWORK_THRESHOLDS.lowBufferSeconds
    : false;

  if (input.throughputKbps !== null) {
    const current = input.ladder.find((profile) => profile.id === input.currentProfileId);
    if (current && current.totalKbps * rate > input.throughputKbps * WEAK_NETWORK_THRESHOLDS.throughputRatio && lowBuffer) {
      return { action: "downgrade", toId: target.id, reason: tNow("watch.playbackPolicy.throughputShortfall", { kbps: Math.round(input.throughputKbps) }) };
    }
  }

  const fallingBehind =
    input.fragDownloadSeconds !== null &&
    input.fragMediaSeconds !== null &&
    input.fragMediaSeconds > 0 &&
    input.fragDownloadSeconds * rate > input.fragMediaSeconds;
  if (fallingBehind && lowBuffer) {
    return { action: "downgrade", toId: target.id, reason: tNow("watch.playbackPolicy.fragmentsSlow") };
  }

  if (input.recentStalls >= WEAK_NETWORK_THRESHOLDS.stallCount && lowBuffer) {
    return { action: "downgrade", toId: target.id, reason: tNow("watch.playbackPolicy.frequentStalls") };
  }

  // saveData 只作提示，不单独触发降档：仅在缓冲同时偏低时加重判断。
  if (input.saveDataHint && lowBuffer && input.throughputKbps !== null) {
    const current = input.ladder.find((profile) => profile.id === input.currentProfileId);
    if (current && current.totalKbps > input.throughputKbps * 0.8) {
      return { action: "downgrade", toId: target.id, reason: tNow("watch.playbackPolicy.dataSaverHint") };
    }
  }
  return { action: "stay" };
}

/** 卡顿窗口计数：30 秒内有效 waiting 次数。 */
export class StallWindow {
  private times: Array<{ at: number; source?: string; rate: number }> = [];

  record(now = Date.now(), source?: string, rate = 1): number {
    this.times = [...this.times.filter((value) => now - value.at <= WEAK_NETWORK_THRESHOLDS.stallWindowMs), { at: now, source, rate }];
    return source === undefined ? this.times.length : this.countFor(source, rate);
  }

  countFor(source: string, rate: number): number {
    this.prune();
    return this.times.filter((value) => value.source === source && value.rate === rate).length;
  }

  private prune(): void {
    const now = Date.now();
    this.times = this.times.filter((value) => now >= value.at && now - value.at <= WEAK_NETWORK_THRESHOLDS.stallWindowMs);
  }

  get count(): number {
    this.prune();
    return this.times.length;
  }

  reset(): void {
    this.times = [];
  }
}

/** 计算包含 currentTime 的连续 buffered 前向秒数；不能取最后一个区间的 end。 */
export function bufferedAheadSeconds(
  buffered: { length: number; start: (index: number) => number; end: (index: number) => number },
  currentTime: number,
): number {
  if (!buffered || !Number.isFinite(currentTime)) return 0;
  for (let index = 0; index < buffered.length; index += 1) {
    const start = buffered.start(index);
    const end = buffered.end(index);
    if (currentTime >= start - 0.25 && currentTime <= end) {
      return Math.max(0, end - currentTime);
    }
  }
  return 0;
}

/** hls.js master playlist 多档时用 capping 限制可选层级。 */
export function levelCappingHeight(mode: PlaybackMode, manualHeight: number | null): number | null {
  if (mode === "data-saver") return 480;
  if (mode === "manual") return manualHeight;
  return null;
}
