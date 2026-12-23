// 分类恢复：把 HLS/媒体/HTTP 错误归类，按退避计划有限重试，
// 有明确截止时间；离线时暂停重试风暴。

import { tNow } from "../i18n";

export type RecoveryKind =
  | "offline"
  | "network"
  | "media"
  | "auth"
  | "forbidden"
  | "source-changed"
  | "rate-limited"
  | "quota"
  | "missing"
  | "unknown";

export type HlsErrorLike = {
  type?: string;
  details?: string;
  response?: { code?: number } | null;
  fatal?: boolean;
};

export type HlsErrorTypesLike = {
  NETWORK_ERROR: string;
  MEDIA_ERROR: string;
};

const NETWORK_FRAG_DETAILS = new Set([
  "fragLoadError",
  "manifestLoadError",
  "playlistLoadError",
  "levelLoadError",
  "manifestLoadTimeout",
  "fragLoadTimeout",
  "levelLoadTimeout",
  "gapToggle",
]);

export function classifyRecoveryKind(
  error: HlsErrorLike | null,
  errorTypes: HlsErrorTypesLike,
  navigatorOnline = true,
): RecoveryKind {
  if (!navigatorOnline) return "offline";
  if (!error) return "unknown";
  const httpCode = Number(error.response?.code || 0);
  if (httpCode === 401 || httpCode === 403) return httpCode === 401 ? "auth" : "forbidden";
  if (httpCode === 429) return "rate-limited";
  if (httpCode === 404 || httpCode === 410) return "missing";
  if (error.type === errorTypes.NETWORK_ERROR) {
    if (!NETWORK_FRAG_DETAILS.has(String(error.details || "")) && httpCode === 0) {
      // 网络类型但非分片/清单错误（如自定义异常）仍按网络处理。
      return "network";
    }
    return "network";
  }
  if (error.type === errorTypes.MEDIA_ERROR) return "media";
  return "unknown";
}

/** 指数退避 1/2/4/8 秒 ±20% 抖动；共享恢复预算。 */
export class RecoveryBackoff {
  private attempt = 0;

  constructor(
    private readonly stepsMs: number[] = [1_000, 2_000, 4_000, 8_000],
    private readonly jitterRatio = 0.2,
    private readonly random: () => number = Math.random,
  ) {}

  /** 下一次重试延迟；超过步数后返回 null（本轮放弃，交给用户/离线恢复）。 */
  next(): number | null {
    if (this.attempt >= this.stepsMs.length) return null;
    const base = this.stepsMs[this.attempt];
    this.attempt += 1;
    const jitter = base * this.jitterRatio * (this.random() * 2 - 1);
    return Math.max(250, Math.round(base + jitter));
  }

  get attempts(): number {
    return this.attempt;
  }

  reset(): void {
    this.attempt = 0;
  }
}

/**
 * 恢复操作预算：轮询次数不是墙钟时间，必须显式给 deadline。
 * 例如转码重试总预算 90 秒，到点后停止重复操作并提示用户。
 */
export class RecoveryBudget {
  private deadline: number;

  constructor(
    private readonly budgetMs: number,
    private readonly now: () => number = Date.now,
  ) {
    this.deadline = this.now() + budgetMs;
  }

  get expired(): boolean {
    return this.now() >= this.deadline;
  }

  get remainingMs(): number {
    return Math.max(0, this.deadline - this.now());
  }

  restart(): void {
    this.deadline = this.now() + this.budgetMs;
  }
}

export type PlayerNotificationState = {
  kind: "buffering" | "offline" | "preparing" | "recovering" | "downgraded" | "error" | "idle";
  message: string;
};

export function offlineRecoveryMessage(secondsOffline: number): string {
  if (secondsOffline >= 45) return tNow("watch.playbackRecovery.offlineLong");
  return tNow("watch.playbackCommand.networkResuming");
}
