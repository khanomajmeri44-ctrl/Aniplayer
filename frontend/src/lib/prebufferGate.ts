// 连续缓冲门槛：首播、弱网首播、seek、再缓冲统一经过“包含
// currentTime 的连续可播秒数”判断，替代直接 play()。
// 阈值按方案 §3.2 的起点值；考虑倍速消耗与尾段不足。
//
// 第三轮修复：
//  - 尾段不再“剩余不足就无条件放行”：所需缓冲缩小到真实剩余内容，
//    且必须已有实际可播数据（ahead>0）——否则播放只会立即卡死。
//  - EVENT HLS 的 video.duration 只是当前编码前沿：调用方传入
//    knownDurationSeconds（源真实时长）；前沿 < 已知时长说明内容
//    仍在产出，尾段放宽不生效（后面会有更多数据）。
//  - max-wait 是明确的降级策略：至少 1 秒可播数据 + 记录触发原因，
//    不是“达到目标缓冲”。

export type BufferGateContext = {
  /** 连续前向缓冲秒数（包含当前播放位置的区间）。 */
  bufferedAheadSeconds: number;
  playbackRate: number;
  /**
   * 源媒体真实总时长（秒，**绝对坐标**）——来自元数据，
   * 不能用 HLS 编码前沿替代。
   */
  contentDurationSeconds: number;
  /**
   * 本次转码起点（秒，**绝对坐标**）。直传/完整 VOD 为 0；
   * 从 75s 起的转码传 75。
   */
  contentStartSeconds: number;
  /**
   * 当前局部播放时间（秒，**转码后坐标**，相对本次转码起点）。
   * 直传时等于绝对播放位置。
   */
  localPlaybackSeconds: number;
  /**
   * 已编码前沿（秒，**局部坐标**，相对本次转码起点）；
   * 直传/完整 VOD 传 undefined（编码已完成）。
   */
  encodedFrontierSeconds?: number;
  /** 弱网判定：吞吐不足或近期有效卡顿。 */
  weakNetwork?: boolean;
  /** 再缓冲场景（曾进入 playing 后再次等待）。 */
  recovering?: boolean;
  /** Healthy same-source user continuation, never actual starvation recovery. */
  resuming?: boolean;
  waitedMs?: number;
  maxWaitMs?: number;
};

export type BufferGateThresholds = {
  normalStart: number;
  weakStart: number;
  recover: number;
};

export const BUFFER_GATE_THRESHOLDS: BufferGateThresholds = {
  // 首播门槛 2s（原 3s）：好网络下点开→流畅播放 ≤4s 的主要让步；
  // hls.js maxBufferLength 60 会在起播后继续补足，卡顿风险有限。
  normalStart: 2,
  weakStart: 6,
  recover: 8,
};

/**
 * 是否允许开始/恢复播放。倍速按速率放大门槛；尾段把所需缓冲缩小到
 * 真实剩余内容且要求已有可播数据；编码前沿未到片尾时不放宽。
 * maxWaitMs：弱网下门槛可能永远达不到（缓冲增长 < 消耗），等待超过
 * 该时长后降级放行——这是明确的降级策略（至少 1 秒可播数据），
 * 调用方必须记录触发原因。
 */
export function bufferGateAllows(
  context: BufferGateContext,
  thresholds: BufferGateThresholds = BUFFER_GATE_THRESHOLDS,
): { allowed: boolean; reason: string; requiredSeconds: number } {
  let required = context.recovering
    ? thresholds.recover
    : context.weakNetwork
      ? thresholds.weakStart
      : thresholds.normalStart;
  const rate = Number.isFinite(context.playbackRate) && context.playbackRate > 0 ? context.playbackRate : 1;
  required = required * Math.max(1, rate);

  const ahead = Math.max(0, context.bufferedAheadSeconds);
  // A deliberate pause did not consume or invalidate this source's buffered
  // media. Request play instead of manufacturing a startup/recovery refill.
  // Decoder, seek, resume authority and prior-underflow guards stay in the owner.
  if (context.resuming && !context.recovering && ahead > 0) {
    return { allowed: true, reason: "resume-buffered", requiredSeconds: 0 };
  }
  // MPEG audio/video start alignment can leave 6s of segments at 5.97s.
  // A bounded 50ms rounding allowance avoids downloading an extra whole segment.
  // This is not the max-wait fallback and never admits empty/short buffers.
  const bufferedEnough = ahead > 0 && ahead + 0.05 >= required;
  // 统一绝对坐标：源真实总时长、本次转码起点、已编码前沿（绝对）。
  const contentDuration = Math.max(0, context.contentDurationSeconds || 0);
  const contentStart = Math.max(0, context.contentStartSeconds || 0);
  const frontierLocal = context.encodedFrontierSeconds;
  // 编码中 = 前沿（绝对）尚未到达片尾：内容仍在产出——不进入尾段放宽
  // （放宽的前提是"后面不会有更多数据"，编码中不成立）。
  const encodingOngoing = frontierLocal !== undefined
    && contentDuration > 0
    && contentStart + frontierLocal < contentDuration - 0.5;
  // 当前播放的绝对位置 = 转码起点 + 局部播放时间。
  const absolutePosition = contentStart + context.localPlaybackSeconds;
  const remainingKnown = Math.max(0, contentDuration - absolutePosition);

  // Encoding excludes only the true-end relaxation. Its unfinished frontier
  // must not disable the explicit bounded-wait policy for real buffered data.
  // 尾段（真实片尾）：所需缓冲缩小到真实剩余内容，且必须已有可播数据。
  // 分片边界向下取整会让 HLS 实际可播终点比源时长短零点几秒
  // （源 90.0s、末分片到 89.9s）：精确比较会让片尾 seek 永远差
  // 0.1s 而只能等 max-wait 降级。留 0.5s 容差，但仍要求有真实数据。
  const tailRequired = Math.min(required, remainingKnown);
  if (!encodingOngoing && remainingKnown < required && tailRequired > 0 && ahead > 0 && ahead >= tailRequired - 0.5) {
    return { allowed: true, reason: "tail-short", requiredSeconds: tailRequired };
  }

  if (bufferedEnough) {
    return { allowed: true, reason: "buffered", requiredSeconds: required };
  }
  if (context.maxWaitMs !== undefined && (context.waitedMs ?? 0) >= context.maxWaitMs) {
    // 降级策略：至少 1 秒可播数据（有画面）才放行；完全无数据时
    // 播放只会黑屏卡死，继续等待。
    if (ahead >= 1) {
      return { allowed: true, reason: "max-wait", requiredSeconds: required };
    }
  }
  return { allowed: false, reason: encodingOngoing ? "encoding-ongoing" : "waiting-buffer", requiredSeconds: required };
}

/**
 * Admission for a play() request, not proof of advancing playback.
 * A paused decoder can stay at HAVE_CURRENT_DATA despite enough buffered
 * media. Let play() advance it instead of waiting for HAVE_FUTURE_DATA.
 * Preserve the buffer policy and wait for an in-flight media seek to settle.
 */
export function bufferGateCanRequestPlay(
  gate: { allowed: boolean },
  video: Pick<HTMLVideoElement, "readyState" | "seeking">,
): boolean {
  return gate.allowed && !video.seeking && video.readyState >= 2;
}

/** 从 video 元素读取连续前向缓冲（包含 currentTime 的区间）。 */
export function videoBufferedAhead(video: HTMLVideoElement): number {
  const buffered = video.buffered;
  const current = video.currentTime;
  for (let index = 0; index < buffered.length; index += 1) {
    if (current >= buffered.start(index) - 0.25 && current <= buffered.end(index)) {
      return Math.max(0, buffered.end(index) - current);
    }
  }
  return 0;
}

/**
 * 缓冲门槛饥饿看门狗（纯决策）：门槛等待期间，若心跳前沿已覆盖所需
 * 媒体（内容已在服务端编码完成）而缓冲持续零增长，且没有进行中的
 * 媒体请求／重试，才判断 hls.js 加载引擎静默停摆。正在下载的分片交由
 * 传输层有限超时／重试处理，避免 startLoad 中断慢下载。恢复控制器等不到错误、呈现看门狗
 * 只认播放态，这类死态没有任何现有机制能发现。阶梯处置：连续饥饿
 * 6 秒先 startLoad 复活；18 秒仍饿且复活无效则整会话重建（服务端
 * 覆盖复用会原样命中同一成品缓存，重建代价极小），上限 2 次防循环。
 */
export type GateStarvationState = {
  lastAhead: number;
  sinceAt: number;
  escalatedAt: number;
  rebuilds: number;
};

export function initialGateStarvation(): GateStarvationState {
  return { lastAhead: -1, sinceAt: 0, escalatedAt: 0, rebuilds: 0 };
}

export type GateStarvationInput = {
  /** 当前包含播放位置的连续前向缓冲秒数。 */
  ahead: number;
  /** 已编码前沿（局部坐标）覆盖 currentTime + 门槛所需缓冲。 */
  coversPosition: boolean;
  seeking: boolean;
  /** An HLS media request/retry still owns a bounded transport deadline. */
  requestPending?: boolean;
  now: number;
};

export function gateStarvationStep(
  state: GateStarvationState,
  input: GateStarvationInput,
): "none" | "start-load" | "rebuild" {
  if (!input.coversPosition || input.seeking || input.requestPending) {
    state.lastAhead = -1;
    state.sinceAt = 0;
    state.escalatedAt = 0;
    return "none";
  }
  const grew = Math.abs(input.ahead - state.lastAhead) > 0.05;
  if (grew || state.sinceAt === 0) {
    state.lastAhead = input.ahead;
    state.sinceAt = input.now;
    state.escalatedAt = 0;
    return "none";
  }
  const starvedMs = input.now - state.sinceAt;
  if (starvedMs >= 6_000 && state.escalatedAt === 0) {
    state.escalatedAt = input.now;
    return "start-load";
  }
  if (starvedMs >= 18_000 && input.now - state.escalatedAt >= 12_000 && state.rebuilds < 2) {
    state.rebuilds += 1;
    state.sinceAt = input.now;
    state.escalatedAt = 0;
    return "rebuild";
  }
  return "none";
}

/**
 * 统一播放入口状态：用户暂停是独立意图；程序等待缓冲不得清除
 * “恢复后继续播放”的意图。返回是否应发起 play()。
 */
export function shouldAttemptPlay(input: {
  intent: boolean;
  userPaused: boolean;
  gateAllowed: boolean;
}): boolean {
  if (input.userPaused) return false;
  return input.intent && input.gateAllowed;
}
