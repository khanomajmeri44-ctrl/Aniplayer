// 转码租约会话协议：稳定客户端身份 + 满槽替换。
// 修复的确定性缺陷：旧实现每次 compatiblePlayback 生成新 client_id，
// 服务端 release_exclusive_stale_leases 要求旧任务由“本次请求的
// client_id”独占，身份不一致导致自己的旧槽位永远无法释放。

export type TranscodeLease = {
  key: string;
  clientId: string;
};

/**
 * 一个 WatchPage 挂载期固定的租约身份。服务端以 (key, client_id)
// 记录持有者：同身份反复注册幂等；切档时对旧 key 的 release 精确
 * 移除本身份的持有计数，其他观众不受影响；replace_keys 与请求
 * client_id 一致后，满槽替换才能命中所独占的旧槽。
 */
export class LeaseSession {
  readonly clientId: string;

  constructor(clientId: string) {
    this.clientId = clientId;
  }

  /**
   * 构造 /api/transcode/start 请求体。replaceKeys 只在确实持有租约时
 * 携带；burn 字幕重建等无需替换的场景传空。
   */
  buildStartBody(input: {
    bangumiId: number;
    episode: number;
    file: number;
    episodeKind?: "tv" | "sp";
    sourceVersion?: string;
    startTime: number;
    burnSubtitleId?: string | null;
    audioStream?: number;
    profileId?: string | null;
    qualityHeight?: number | null;
    replaceKeys?: string[];
    packaging?: 'original-hls';
  }): Record<string, unknown> {
    const body: Record<string, unknown> = {
      bangumi_id: input.bangumiId,
      episode: input.episode,
      file: input.file,
      episode_kind: input.episodeKind ?? "tv",
      start_time: input.startTime,
      subtitle_id: input.burnSubtitleId ?? null,
      client_id: this.clientId,
    };
    if (input.profileId) {
      body.profile_id = input.profileId;
      body.quality_height = input.qualityHeight ?? null;
    } else {
      body.quality_height = input.qualityHeight ?? null;
    }
    if (input.replaceKeys && input.replaceKeys.length > 0) {
      body.replace_keys = input.replaceKeys.slice(0, 4);
    }
    if (input.audioStream !== undefined) body.audio_stream = input.audioStream;
    if (input.sourceVersion !== undefined) body.source_version = input.sourceVersion;
    if (input.packaging) body.packaging = input.packaging;
    return body;
  }

  /**
   * 换租约决策：同 key 重复注册（幂等，无需 stop）；不同 key 释放旧
   * key 上本身份的持有（服务端确认无人共享才真正停止）。返回需要
   * 发送 stop 的旧租约（可能为 null）。
   */
  leaseToRelease(previous: TranscodeLease | null, next: TranscodeLease): TranscodeLease | null {
    if (!previous) return null;
    if (previous.key === next.key) return null; // 同 key：注册幂等。
    return previous;
  }
}

/**
 * 独占替换候选：只有当前活动租约（本身份持有）才作为 replace_keys。
 * 传入非本会话的 key 是协议错误，直接丢弃。
 */
export function replaceKeysFor(activeLease: TranscodeLease | null, session: LeaseSession): string[] {
  if (!activeLease || activeLease.clientId !== session.clientId) return [];
  return [activeLease.key];
}


/**
 * 失败/取消路径的统一 stop 决策（审查五.5：覆盖所有 attemptCanceled
 * 分支与 catch 分支，不只 activeTranscodeRef 清空）。
 *
 * - 本 attempt 仍是最新：停自己启动的租约（独占失败清理，不泄漏）。
 * - 已被更新 attempt 取代：
 *   - 同 key（新 attempt 正在用/将复用同一 key，activeLeaseKey 或
 *     newestStartedLeaseKey 命中）：跳过 stop——同 client_id 下 A 的
 *     stop 会释放 B 正在使用的持有关系。
 *   - 不同 key：A 的 key 上已无本会话使用者，由 A 及时发 stop
 *     （"A 晚到 B 先成功"的清理）；服务端按 (key, client_id) 持有
 *     计数释放，其他观众共享同一 key 不受影响。
 *   - B 尚未上报 key（start 仍在途，可能复用同 key）：保守不 stop，
 *   由 idle 回收兜底，避免打断在途的新 attempt。
 */
export function decideStopOnSupersede(input: {
  attempt: number;
  currentAttempt: number;
  startedLeaseKey: string;
  activeLeaseKey: string | null;
  /** 最新 attempt 已上报的 start key（尚未成功激活也算）。 */
  newestStartedLeaseKey?: string | null;
}): boolean {
  if (input.attempt === input.currentAttempt) return true; // 最新 attempt：停。
  if (input.activeLeaseKey === input.startedLeaseKey) return false; // 同 key 在用。
  if (input.newestStartedLeaseKey === input.startedLeaseKey) return false; // 新 attempt 复用同 key。
  if (input.newestStartedLeaseKey == null) return false; // B 在途未上报 key：保守不停。
  return true; // 不同 key：及时释放，服务端持有计数保证共享安全。
}
