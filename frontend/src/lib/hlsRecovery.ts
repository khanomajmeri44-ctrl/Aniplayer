// HLS 会话恢复控制器：故障周期模型。
//
// 修复的确定性缺陷（第三轮审查）：
//  - 预算在构造时创建且从不重置 → 正常观看超过 budgetMs 后首次故障
//    立即 onGiveUp。现在预算绑定“故障恢复周期”：周期由第一次网络类
//    fatal 开启，达到稳定播放窗口后结束；正常观看不消耗预算。
//  - 重复 fatal 会并行调度多个 startLoad 定时器 → 同一周期内合并调度。
//  - 定时器执行时校验实例存活、故障周期代次与剩余预算。
//  - terminal（auth/forbidden/quota）与 detach 取消挂起恢复。
//  - offline→online 循环不能重置同一故障的预算（预算只在周期开启时
//    创建、稳定播放后随周期结束而消亡；用户显式重试才开全新周期）。
//
// Retry-After 语义：支持秒数与 HTTP 日期；不截断。超过本轮预算时结束
// 自动尝试并提示（提前重试会被服务端再次拒绝）。

import { RecoveryBackoff, RecoveryBudget, type RecoveryKind } from "./playbackRecovery";
import { tNow } from "../i18n";

export type HlsRecoveryOptions = {
  budgetMs?: number;
  maxNetworkRecoveries?: number;
  maxMediaRecoveries?: number;
  /** 稳定播放窗口：恢复后需连续无 fatal 播放该时长才结束故障周期。 */
  stabilityWindowMs?: number;
  isOnline?: () => boolean;
  now?: () => number;
  setTimer?: (callback: () => void, delayMs: number) => number;
  clearTimer?: (handle: number) => void;
};

export type HlsRecoverySignals = {
  startLoad: () => void;
  setRecovering?: (recovering: boolean) => void;
  onGiveUp: (reason: string) => void;
  onOfflinePause?: () => void;
  record?: (kind: string, value?: number, detail?: string) => void;
};

/** 放弃提示的当前语言文案（调用时取值；限流提示复用 WatchPage 同句键）。 */
const networkGiveUpMessage = () => tNow("watch.hlsRecovery.networkGiveUp");
const rateLimitGiveUpMessage = () => tNow("watch.page.rateLimitGiveUp");

/** Only a network give-up may be silently retried when the tab returns.
 * 与 networkGiveUpMessage() 同键重建当前语言文案比较（键化后非中文语言下判定不失效）。 */
export function autoRetryableGiveUp(reason: string): boolean {
  return reason === networkGiveUpMessage();
}

/** 解析 Retry-After：秒数或 HTTP 日期；无效返回 null。 */
export function retryAfterMsFromHeaders(headers: unknown, now: () => number = Date.now): number | null {
  if (!headers || typeof headers !== "object") return null;
  const record = headers as Record<string, unknown>;
  const value = record["retry-after"] ?? record["Retry-After"];
  if (value === undefined || value === null || typeof value !== "string" && typeof value !== "number") return null;
  const raw = typeof value === "string" ? value.trim() : String(value).trim();
  if (!raw) return null;
  // HTTP 日期形式。
  if (/[a-zA-Z]/.test(raw)) {
    const target = Date.parse(raw);
    if (!Number.isFinite(target)) return null;
    const delta = target - now();
    return delta > 0 ? delta : 0;
  }
  const seconds = Number(raw);
  if (!Number.isFinite(seconds) || seconds < 0) return null;
  return seconds * 1_000;
}

/** 每日额度耗尽的机器可读标记（服务端 429 响应体）。 */
export function isQuotaExhaustedBody(bodyText: unknown): boolean {
  return typeof bodyText === "string" && (bodyText.includes("[AB-ERROR:quota-exhausted]") || bodyText.includes("今日流量额度已用完"));
}

type TimerHandle = number | ReturnType<typeof globalThis.setTimeout>;
type TimerEntry = { handle: TimerHandle; episode: number; action: () => void };

export class HlsRecoveryController {
  private initSettled = false;
  private detached = false;
  // 故障周期：0 = 无周期（正常观看，无预算消耗）。
  private episode = 0;
  // 预算耗尽/terminal 放弃后的终止态：只有用户显式重试能退出。
  private givenUp = false;
  private networkRecoveries = 0;
  private mediaRecoveries = 0;
  private lastRecoveryAt = 0;
  private stableSince = 0;
  private pendingRecovery = false;
  private deadlineTimer: TimerHandle | null = null;
  private lastProgressAt = 0;
  private budget: RecoveryBudget | null = null;
  private readonly backoff = new RecoveryBackoff();
  private readonly timers: TimerEntry[] = [];
  readonly opts: HlsRecoveryOptions & Required<Pick<HlsRecoveryOptions, "budgetMs" | "maxNetworkRecoveries" | "maxMediaRecoveries" | "stabilityWindowMs">>;

  constructor(
    private readonly signals: HlsRecoverySignals,
    options: HlsRecoveryOptions = {},
  ) {
    this.opts = {
      budgetMs: options.budgetMs ?? 90_000,
      maxNetworkRecoveries: options.maxNetworkRecoveries ?? 8,
      maxMediaRecoveries: options.maxMediaRecoveries ?? 2,
      stabilityWindowMs: options.stabilityWindowMs ?? 30_000,
      ...options,
    };
  }

  /** 清单解析完成：此后 fatal 进入恢复流程而不是上抛。 */
  markInitSettled(): void {
    this.initSettled = true;
  }

  /** 实例被替换/销毁：取消全部挂起的恢复定时器。 */
  detach(): void {
    this.detached = true;
    this.clearDeadline();
    this.cancelPendingTimers();
  }

  private cancelPendingTimers(): void {
    for (const entry of this.timers) this.clearTimer(entry.handle);
    this.timers.length = 0;
    this.pendingRecovery = false;
  }

  get isDetached(): boolean {
    return this.detached;
  }

  get isGivenUp(): boolean {
    return this.givenUp;
  }

  get hasActiveEpisode(): boolean {
    return this.episode > 0;
  }

  get pendingRecoveryCount(): number {
    return this.timers.length;
  }

  /**
   * fatal 错误入口。init 阶段返回 {handled:false}（调用方上抛/销毁）；
   * playing 阶段按类别处理并返回动作描述（可测）。
   * bodyText：错误响应体文本（用于额度耗尽的机器可读判定）。
   */
  handleFatal(kind: RecoveryKind, detail: string, options: { headers?: unknown; bodyText?: string } = {}): { handled: boolean; action: string } {
    if (this.detached) return { handled: true, action: "detached" };
    if (!this.initSettled) return { handled: false, action: "init-phase" };
    if (this.givenUp) {
      // 预算耗尽后的终止态：后续 fatal 不再自动重开周期，
      // 由用户显式重试（userRetry）退出该状态。
      return { handled: true, action: "given-up" };
    }
    if (kind === "offline") {
      // 离线停止请求，但保留同一故障周期的墙钟预算。
      this.ensureEpisode();
      this.stableSince = 0;
      this.signals.onOfflinePause?.();
      return { handled: true, action: "offline-paused" };
    }
    if (kind === "auth" || kind === "forbidden" || kind === "source-changed") {
      // terminal 锁定终止态：后续 fatal 不会自动重开恢复，
      // 重新登录/授权后由用户显式重试退出。
      this.endEpisode("terminal");
      this.givenUp = true;
      return { handled: true, action: `terminal:${kind}` };
    }
    if (kind === "quota" || (kind === "rate-limited" && isQuotaExhaustedBody(options.bodyText))) {
      // 每日流量额度耗尽：重试无意义，锁定终止态交给上层提示。
      this.endEpisode("quota");
      this.givenUp = true;
      return { handled: true, action: "quota-exhausted" };
    }
    this.stableSince = 0;
    if (kind === "rate-limited") {
      const retryAfterMs = retryAfterMsFromHeaders(options.headers, () => this.now());
      if (retryAfterMs !== null) {
        if (retryAfterMs >= (this.budget?.remainingMs ?? this.opts.budgetMs)) {
          // Retry-After 超出本轮预算：结束自动尝试，不得截短后提前请求。
          this.endEpisode("rate-limit-too-long");
          this.givenUp = true;
          this.signals.onGiveUp(rateLimitGiveUpMessage());
          return { handled: true, action: `give-up-retry-after:${retryAfterMs}` };
        }
        this.cancelPendingTimers();
        this.ensureEpisode();
        this.pendingRecovery = true;
        this.scheduleStartLoad(retryAfterMs, `rate-limited retry-after=${Math.round(retryAfterMs)}ms`);
        return { handled: true, action: `retry-after:${Math.round(retryAfterMs)}` };
      }
      // 无 Retry-After：与其他网络恢复一致，调度前去重。
      this.cancelPendingTimers();
      this.ensureEpisode();
      this.pendingRecovery = true;
      this.scheduleStartLoad(undefined, "rate-limited");
      return { handled: true, action: "rate-limited" };
    }
    if (kind === "media") {
      this.ensureEpisode();
      if (this.mediaRecoveries < this.opts.maxMediaRecoveries) {
        this.mediaRecoveries += 1;
        this.lastRecoveryAt = this.now();
        return { handled: true, action: "recover-media-error" };
      }
      this.endEpisode("media");
      this.givenUp = true;
      this.signals.onGiveUp(tNow("watch.page.mediaError"));
      return { handled: true, action: "media-give-up" };
    }
    // network / missing / unknown：分片 404 是转码前沿未产出，同样等待产出。
    // 重复 fatal 去重：调度新恢复前取消旧的，同一实例只保留一个。
    this.cancelPendingTimers();
    this.ensureEpisode();
    this.pendingRecovery = true;
    this.scheduleStartLoad(undefined, detail || kind);
    return { handled: true, action: kind === "missing" ? "wait-fragments" : "network-backoff" };
  }

  /**
   * 分片缓冲成功信号。故障周期内需连续稳定播放 stabilityWindowMs
   * 才结束周期（预算随之消亡）；正常观看（无周期）不产生状态变化。
   */
  notifyFragmentBuffered(): "episode-ended" | "accumulate" | "ignore" {
    if (this.detached || this.givenUp) return "ignore";
    if (this.episode === 0) return "ignore"; // 正常观看：无周期，无需处理。
    const now = this.now();
    if (this.lastProgressAt && now - this.lastProgressAt > 2_000) this.stableSince = 0;
    this.lastProgressAt = now;
    if (this.stableSince === 0) {
      this.stableSince = now;
      return "accumulate";
    }
    if (now - this.lastRecoveryAt < this.opts.stabilityWindowMs) return "accumulate";
    if (now - this.stableSince < this.opts.stabilityWindowMs) return "accumulate";
    this.endEpisode("stable");
    return "episode-ended";
  }

  /**
   * 用户点击重试按钮：开启全新故障周期（完全重置）。这与 online 事件
   * 不同——用户显式动作理应获得完整预算。
   */
  userRetry(): void {
    if (this.detached) return;
    this.clearDeadline();
    this.givenUp = false;
    this.cancelPendingTimers();
    this.episode = 0;
    this.networkRecoveries = 0;
    this.mediaRecoveries = 0;
    this.stableSince = 0;
    this.lastRecoveryAt = 0;
    this.budget = null;
    this.backoff.reset();
    this.signals.setRecovering?.(false);
  }

  /** online 恢复：只放开 offline 暂停，不重置任何周期/预算。 */
  notifyOnline(): void {
    // 保持原故障周期的预算与计数，不能用 online 事件退出终止态。
    if (this.detached || this.givenUp) return;
    if (!this.pendingRecovery) {
      this.ensureEpisode();
      this.pendingRecovery = true;
      this.scheduleStartLoad(0, "online");
    }
  }

  giveUpRateLimit(): void {
    if (this.detached || this.givenUp) return;
    this.endEpisode("rate-limit-too-long");
    this.givenUp = true;
    this.signals.onGiveUp(rateLimitGiveUpMessage());
  }

  notifyInterrupted(): void {
    this.stableSince = 0;
    this.lastProgressAt = 0;
  }

  private clearDeadline(): void {
    if (this.deadlineTimer !== null) this.clearTimer(this.deadlineTimer);
    this.deadlineTimer = null;
    this.lastProgressAt = 0;
  }

  private nextEpisodeCounter = 0;

  private ensureEpisode(): void {
    if (this.episode === 0) {
      this.nextEpisodeCounter += 1;
      this.episode = this.nextEpisodeCounter;
      this.networkRecoveries = 0;
      this.mediaRecoveries = 0;
      this.stableSince = 0;
      this.budget = new RecoveryBudget(this.opts.budgetMs, this.opts.now);
      const episode = this.episode;
      this.deadlineTimer = this.setTimer(() => {
        this.deadlineTimer = null;
        if (this.detached || this.givenUp || this.episode !== episode) return;
        this.endEpisode("budget");
        this.givenUp = true;
        this.signals.onGiveUp(networkGiveUpMessage());
      }, this.opts.budgetMs);
      this.backoff.reset();
    }
  }

  private endEpisode(reason: string): void {
    this.clearDeadline();
    this.cancelPendingTimers();
    this.episode = 0;
    if (reason !== "budget") this.givenUp = false;
    this.networkRecoveries = 0;
    this.mediaRecoveries = 0;
    this.stableSince = 0;
    this.lastRecoveryAt = 0;
    this.budget = null;
    this.backoff.reset();
    if (reason === "stable") this.signals.setRecovering?.(false);
  }

  private scheduleStartLoad(delayOverrideMs: number | undefined, detail: string): void {
    if (this.detached || this.episode === 0) return;
    const episodeAtSchedule = this.episode;
    if ((this.budget?.expired ?? false) || this.networkRecoveries >= this.opts.maxNetworkRecoveries) {
      this.endEpisode("budget");
      this.givenUp = true;
      this.signals.onGiveUp(networkGiveUpMessage());
      return;
    }
    const delay = delayOverrideMs ?? this.backoff.next() ?? 8_000;
    if (delay >= (this.budget?.remainingMs ?? 0)) {
      this.endEpisode("budget");
      this.givenUp = true;
      this.signals.onGiveUp(rateLimitGiveUpMessage());
      return;
    }
    this.networkRecoveries += 1;
    this.lastRecoveryAt = this.now();
    this.signals.record?.("network_recovery", this.networkRecoveries, detail);
    this.signals.setRecovering?.(true);
    const handle = this.setTimer(() => {
      // 执行时校验：实例存活、仍是同一故障周期、预算未耗尽。
      const entry = this.timers.find((item) => item.handle === handle);
      if (entry) this.timers.splice(this.timers.indexOf(entry), 1);
      if (this.detached) return;
      if (this.episode !== episodeAtSchedule) return; // 周期已被稳定播放结束。
      if (this.givenUp) return;
      if ((this.budget?.expired ?? false) || this.givenUp) {
        this.endEpisode("budget");
        this.givenUp = true;
        this.signals.onGiveUp(networkGiveUpMessage());
        return;
      }
      this.pendingRecovery = false;
      if (this.opts.isOnline && !this.opts.isOnline()) {
        this.signals.onOfflinePause?.();
        return;
      }
      this.pendingRecovery = false;
      this.signals.startLoad();
    }, delay);
    this.timers.push({ handle, episode: episodeAtSchedule, action: () => undefined });
  }

  private setTimer(callback: () => void, delay: number): TimerHandle {
    return this.opts.setTimer ? this.opts.setTimer(callback, delay) : globalThis.setTimeout(callback, delay);
  }

  private clearTimer(handle: TimerHandle): void {
    if (this.opts.clearTimer && typeof handle === "number") this.opts.clearTimer(handle);
    else globalThis.clearTimeout(handle);
  }

  private now(): number {
    return this.opts.now?.() ?? Date.now();
  }
}
