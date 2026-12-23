import { describe, expect, it, vi } from "vitest";
import {
  activeLevelHeight,
  applyConservativeStart,
  conservativeStartLevel,
  tightenCappingForDowngrade,
  type HlsInstanceLike,
} from "./hlsAbr";
import { HlsRecoveryController, retryAfterMsFromHeaders } from "./hlsRecovery";
import { decideStopOnSupersede, LeaseSession, replaceKeysFor, type TranscodeLease } from "./transcodeLease";

const LEVELS = [
  { height: 240 },
  { height: 480 },
  { height: 720 },
  { height: 1080 },
];

function fakeHls(overrides: Partial<HlsInstanceLike> = {}): HlsInstanceLike {
  return {
    levels: LEVELS,
    startLevel: -1,
    currentLevel: -1,
    autoLevelCapping: -1,
    autoLevelEnabled: true,
    nextAutoLevel: 3,
    ...overrides,
  };
}

describe("ABR 保守起播（缺陷一回归：不得触碰 currentLevel）", () => {
  it("applyConservativeStart 只设置 startLevel，绝不设置 currentLevel/manualLevel", () => {
    const hls = fakeHls();
    const applied = applyConservativeStart(hls, 480);
    expect(applied).toBe(true);
    expect(hls.startLevel).toBe(1); // 480p 层索引
    // 关键回归断言：currentLevel 保持 -1，autoLevelEnabled 不受影响。
    expect(hls.currentLevel).toBe(-1);
    expect(hls.autoLevelEnabled).toBe(true);
  });

  it("consecutive 起播层选择：≤480 的最高层；无匹配返回 -1", () => {
    expect(conservativeStartLevel(LEVELS, 480)).toBe(1);
    expect(conservativeStartLevel(LEVELS, 200)).toBe(-1);
    expect(conservativeStartLevel([{ height: 720 }, { height: 1080 }], 480)).toBe(-1);
  });

  it("降档收紧 capping 到下一低层且保留自动模式；已在最低层返回 null", () => {
    const hls = fakeHls({ currentLevel: 2, nextAutoLevel: 0 }); // 当前 720p，下一计划层不能冒充已播放层
    expect(tightenCappingForDowngrade(hls, LEVELS)).toBe(480);
    expect(hls.autoLevelCapping).toBe(1);
    expect(hls.autoLevelEnabled).toBe(true); // 仍是 ABR，不是手动锁层
    const lowest = fakeHls({ currentLevel: 0, nextAutoLevel: 3 });
    expect(tightenCappingForDowngrade(lowest, LEVELS)).toBeNull();
    expect(tightenCappingForDowngrade(fakeHls(), LEVELS)).toBeNull();
  });

  it("activeLevelHeight 读取实际播放层，不能把下一计划层显示为当前画质", () => {
    expect(activeLevelHeight(fakeHls({ currentLevel: 2, nextAutoLevel: 0 }))).toBe(720);
    expect(activeLevelHeight(fakeHls({ nextAutoLevel: 2 }))).toBe(0);
    expect(activeLevelHeight(fakeHls({ autoLevelEnabled: false, currentLevel: 1 }))).toBe(480);
  });
});

describe("HLS 恢复控制器（缺陷二回归：settled 不得拦截播放期恢复）", () => {
  function makeController(overrides: Partial<ConstructorParameters<typeof HlsRecoveryController>[1]> = {}) {
    let clock = 1_000_000;
    const timers: Array<{ handle: number; due: number; fire: () => void }> = [];
    let nextHandle = 100;
    const startLoad = vi.fn();
    const onGiveUp = vi.fn();
    const controller = new HlsRecoveryController(
      { startLoad, onGiveUp },
      {
        now: () => clock,
        setTimer: (callback, delay) => {
          const handle = nextHandle++;
          const entry = {
            handle,
            due: clock + delay,
            fire: () => {
              callback();
              const index = timers.indexOf(entry);
              if (index >= 0) timers.splice(index, 1);
            },
          };
          timers.push(entry);
          void delay;
          return handle;
        },
        clearTimer: (handle) => {
          const index = timers.findIndex((timer) => timer.handle === handle);
          if (index >= 0) timers.splice(index, 1);
        },
        isOnline: () => true,
        ...overrides,
      },
    );
    return {
      controller, startLoad, onGiveUp, timers,
      advance: (ms: number) => { clock += ms; },
      fireAll: () => {
        if (!timers.length) return;
        clock = Math.max(clock, Math.min(...timers.map((timer) => timer.due)));
        for (const timer of [...timers].filter((entry) => entry.due <= clock)) {
          if (timers.includes(timer)) timer.fire();
        }
      },
      clockRef: () => clock,
    };
  }

  it("初始化 settle 后，播放期 fatal 网络错误的恢复定时器真实执行 startLoad", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    // 旧缺陷：settled=true 让恢复定时器直接 return。修复后必须执行。
    const handled = kit.controller.handleFatal("network", "fragLoadError");
    expect(handled).toEqual({ handled: true, action: "network-backoff" });
    expect(kit.timers.length).toBe(2); // 恢复调度 + 故障周期截止。
    kit.fireAll();
    expect(kit.startLoad).toHaveBeenCalledTimes(1);
  });

  it("init 阶段 fatal 不被恢复控制器吞掉（调用方上抛）", () => {
    const kit = makeController();
    expect(kit.controller.handleFatal("network", "manifestLoadError")).toEqual({ handled: false, action: "init-phase" });
    expect(kit.timers.length).toBe(0);
  });

  it("detach 取消恢复与截止定时器；离线保持原预算", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    kit.controller.handleFatal("network", "fragLoadError");
    kit.controller.handleFatal("offline", "networkChange");
    expect(kit.timers.length).toBe(2); // 恢复调度 + 故障周期截止。
    kit.controller.detach();
    expect(kit.timers.length).toBe(0);
    kit.controller.handleFatal("network", "x");
    expect(kit.timers.length).toBe(0);
    expect(kit.startLoad).not.toHaveBeenCalled();
  });

  it("退避序列推进；预算耗尽后放弃并提示", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    for (let round = 0; round < 8; round += 1) {
      kit.controller.handleFatal("network", "e");
      kit.fireAll();
    }
    // 第 9 次达到 maxNetworkRecoveries → 放弃。
    kit.controller.handleFatal("network", "e");
    expect(kit.onGiveUp).toHaveBeenCalledWith("网络恢复播放失败，请点击重试继续播放");
  });

  it("正常观看两分钟后首次故障：预算全额可用（旧缺陷回归）", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    // 正常播放 120 秒：分片持续缓冲成功，从未发生恢复。
    for (let i = 0; i < 24; i += 1) {
      kit.advance(5_000);
      kit.controller.notifyFragmentBuffered();
    }
    expect(kit.controller.hasActiveEpisode).toBe(false); // 正常观看不进故障周期。
    // 首次网络故障：必须得到完整预算与退避调度，而非立即放弃。
    const outcome = kit.controller.handleFatal("network", "first failure after long healthy playback");
    expect(outcome.action).toBe("network-backoff");
    expect(kit.timers.length).toBe(2); // 恢复调度 + 故障周期截止。
    kit.fireAll();
    expect(kit.startLoad).toHaveBeenCalledTimes(1);
    expect(kit.onGiveUp).not.toHaveBeenCalled();
  });

  it("同一故障周期的重复 fatal 合并调度，不产生并行 startLoad 定时器", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    kit.controller.handleFatal("network", "e1");
    const timersAfterFirst = kit.timers.length;
    kit.controller.handleFatal("network", "e2");
    kit.controller.handleFatal("network", "e3");
    // 重复 fatal 不新增并行定时器（合并为一个恢复调度）。
    expect(kit.timers.length).toBe(timersAfterFirst);
    expect(kit.controller.pendingRecoveryCount).toBeLessThanOrEqual(1);
  });

  it.each(["auth", "source-changed"] as const)("terminal（%s）取消挂起恢复并锁定终止态", (kind) => {
    const kit = makeController();
    kit.controller.markInitSettled();
    kit.controller.handleFatal("network", "e");
    expect(kit.timers.length).toBe(2); // 恢复调度 + 故障周期截止。
    expect(kit.controller.handleFatal(kind, "unavailable").action).toBe(`terminal:${kind}`);
    expect(kit.timers.length).toBe(0); // terminal 取消挂起恢复。
    // 终止态：后续 network fatal 不再自动重开恢复（审查五.2）。
    kit.controller.handleFatal("network", "e");
    expect(kit.timers.length).toBe(0);
    // 用户显式重试后恢复能力恢复。
    kit.controller.userRetry();
    kit.controller.handleFatal("network", "e");
    expect(kit.timers.length).toBe(2); // 恢复调度 + 故障周期截止。
    kit.controller.detach();
    expect(kit.timers.length).toBe(0);
  });

  it("额度耗尽锁定终止态；自动路径不能绕过", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    const quota = kit.controller.handleFatal("quota", "daily traffic");
    expect(quota.action).toBe("quota-exhausted");
    kit.controller.handleFatal("network", "e");
    expect(kit.timers.length).toBe(0); // given-up：不自动重开。
    kit.controller.userRetry();
    const after = kit.controller.handleFatal("network", "e");
    expect(after.action).toBe("network-backoff");
  });

  it("预算过期回调触发 given-up 终止态（审查五.3 回归）", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    kit.controller.handleFatal("network", "e");
    // 推进时钟使预算在回调执行前过期 → onGiveUp + givenUp 终止态。
    kit.advance(91_000);
    kit.fireAll();
    expect(kit.onGiveUp).toHaveBeenCalledWith("网络恢复播放失败，请点击重试继续播放");
    // 无用户重试：再来一个 network fatal 不得重新安排恢复（旧缺陷）。
    kit.controller.handleFatal("network", "again");
    expect(kit.timers.length).toBe(0);
    expect(kit.startLoad).not.toHaveBeenCalled();
    // 用户显式重试后才恢复。
    kit.controller.userRetry();
    kit.controller.handleFatal("network", "after retry");
    expect(kit.timers.length).toBe(2); // 恢复调度 + 故障周期截止。
  });

  it("重复 rate-limited fatal 合并调度（审查五.2 去重回归）", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    kit.controller.handleFatal("rate-limited", "429");
    const afterFirst = kit.timers.length;
    kit.controller.handleFatal("rate-limited", "429");
    expect(kit.timers.length).toBe(afterFirst); // 不叠加。
  });

  it("故障周期使用递增代次（审查五.5 回归）", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    kit.controller.handleFatal("network", "e1");
    const firstEpisode = (kit.controller as unknown as { episode: number }).episode;
    kit.fireAll();
    // 首个分片置 stableSince，再稳定播放超过窗口 → 周期结束。
    kit.advance(1_000);
    expect(kit.controller.notifyFragmentBuffered()).toBe("accumulate");
    for (let second = 0; second < 29; second += 1) {
      kit.advance(1_000);
      kit.controller.notifyFragmentBuffered();
    }
    kit.advance(1_000);
    expect(kit.controller.notifyFragmentBuffered()).toBe("episode-ended");
    // 第二次独立故障：全新周期，代次递增（不能 0/1 反复）。
    kit.controller.handleFatal("network", "e2");
    const secondEpisode = (kit.controller as unknown as { episode: number }).episode;
    expect(secondEpisode).toBeGreaterThan(firstEpisode);
  });

  it("offline→online 循环不重置同一故障周期的预算", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    // 第一轮：故障 → 恢复 → 离线暂停 → 上线 → 又故障（未达稳定窗口）。
    kit.controller.handleFatal("network", "e1");
    kit.fireAll();
    kit.controller.handleFatal("offline", "down");
    kit.controller.notifyOnline();
    kit.controller.handleFatal("network", "e2");
    kit.fireAll();
    // 未达稳定窗口：周期仍在，计数继续累积（不因 online 重置）。
    const used = kit.controller.pendingRecoveryCount;
    void used;
    // 继续故障直到耗尽 8 次 → 放弃（若 online 无限重置预算则永不放弃）。
    for (let round = 0; round < 10; round += 1) {
      kit.controller.handleFatal("network", `e${round}`);
      kit.fireAll();
      kit.controller.handleFatal("offline", "down");
      kit.controller.notifyOnline();
    }
    expect(kit.onGiveUp).toHaveBeenCalledWith("网络恢复播放失败，请点击重试继续播放");
  });

  it("稳定恢复后第二次独立故障获得全新预算", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    kit.controller.handleFatal("network", "first");
    kit.fireAll();
    // 首个分片置 stableSince，再稳定播放 35 秒结束第一周期。
    kit.advance(1_000);
    expect(kit.controller.notifyFragmentBuffered()).toBe("accumulate");
    for (let second = 0; second < 29; second += 1) {
      kit.advance(1_000);
      kit.controller.notifyFragmentBuffered();
    }
    kit.advance(1_000);
    expect(kit.controller.notifyFragmentBuffered()).toBe("episode-ended");
    expect(kit.controller.hasActiveEpisode).toBe(false);
    // 第二次独立故障：全新周期，预算与退避全部重置。
    kit.controller.handleFatal("network", "second");
    expect(kit.timers.length).toBe(2); // 恢复调度 + 故障周期截止。
    expect(kit.onGiveUp).not.toHaveBeenCalled();
  });

  it("429 临时限流尊重 Retry-After（不截断）；超预算时放弃并提示", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    // 短 Retry-After：按原值调度。
    const short = kit.controller.handleFatal("rate-limited", "429", { headers: { "retry-after": "3" } });
    expect(short.action).toBe("retry-after:3000");
    expect(kit.timers.length).toBe(2); // 恢复调度 + 故障周期截止。
    // 长 Retry-After（120s > 90s 预算）：结束自动尝试并提示。
    const tooLong = kit.controller.handleFatal("rate-limited", "429", { headers: { "retry-after": "120" } });
    expect(tooLong.action).toBe("give-up-retry-after:120000");
    expect(kit.onGiveUp).toHaveBeenCalledWith("服务端限流等待时间过长，请稍后点击重试继续播放");
    expect(kit.timers.length).toBe(0);
  });

  it("Retry-After 支持 HTTP 日期形式", () => {
    const clock = 1_700_000_000_000;
    const kit = makeController({ now: () => clock });
    kit.controller.markInitSettled();
    const httpDate = new Date(clock + 5_000).toUTCString();
    const outcome = kit.controller.handleFatal("rate-limited", "429", { headers: { "retry-after": httpDate } });
    expect(outcome.action).toBe("retry-after:5000");
  });

  it("额度耗尽（服务端响应体机器可读）不重试并结束周期", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    const quotaByBody = kit.controller.handleFatal("rate-limited", "429", { bodyText: "今日流量额度已用完，请联系管理员调整额度" });
    expect(quotaByBody.action).toBe("quota-exhausted");
    expect(kit.timers.length).toBe(0);
  });

  it("retryAfterMsFromHeaders：秒数/HTTP 日期/非法值", () => {
    expect(retryAfterMsFromHeaders({ "retry-after": "2" })).toBe(2_000);
    expect(retryAfterMsFromHeaders({ "retry-after": "abc" })).toBeNull();
    expect(retryAfterMsFromHeaders(null)).toBeNull();
    const base = 1_700_000_000_000;
    expect(retryAfterMsFromHeaders({ "retry-after": new Date(base + 7_000).toUTCString() }, () => base)).toBe(7_000);
  });

  it("media 错误最多两次 recoverMediaError，之后放弃", () => {
    const kit = makeController();
    kit.controller.markInitSettled();
    expect(kit.controller.handleFatal("media", "m").action).toBe("recover-media-error");
    expect(kit.controller.handleFatal("media", "m").action).toBe("recover-media-error");
    expect(kit.controller.handleFatal("media", "m").action).toBe("media-give-up");
    expect(kit.onGiveUp).toHaveBeenCalled();
  });
});

describe("租约会话（缺陷三回归：稳定身份与替换协议）", () => {
  it("同一 LeaseSession 的所有 start 请求携带相同 client_id", () => {
    const session = new LeaseSession("stable-web-0001");
    const first = session.buildStartBody({ bangumiId: 1, episode: 1, file: 0, startTime: 0, profileId: "p480", qualityHeight: 480 });
    const second = session.buildStartBody({ bangumiId: 1, episode: 1, file: 0, startTime: 60, profileId: "p360", qualityHeight: 360, replaceKeys: ["aa"] });
    expect(first.client_id).toBe("stable-web-0001");
    expect(second.client_id).toBe("stable-web-0001");
    expect(second.replace_keys).toEqual(["aa"]);
    expect(first.profile_id).toBe("p480");
    expect(second.profile_id).toBe("p360");
  });

  it("同 key 重复注册不触发 stop；不同 key 释放旧租约", () => {
    const session = new LeaseSession("stable-web-0001");
    const previous: TranscodeLease = { key: "key-a", clientId: "stable-web-0001" };
    expect(session.leaseToRelease(previous, { key: "key-a", clientId: "stable-web-0001" })).toBeNull();
    expect(session.leaseToRelease(previous, { key: "key-b", clientId: "stable-web-0001" })).toBe(previous);
    expect(session.leaseToRelease(null, { key: "key-b", clientId: "stable-web-0001" })).toBeNull();
  });

  it("replace_keys 只携带本会话当前持有的租约", () => {
    const session = new LeaseSession("stable-web-0001");
    expect(replaceKeysFor(null, session)).toEqual([]);
    expect(replaceKeysFor({ key: "kk", clientId: "stable-web-0001" }, session)).toEqual(["kk"]);
    // 他人租约（client_id 不匹配）不得进入替换列表。
    expect(replaceKeysFor({ key: "kk", clientId: "someone-else" }, session)).toEqual([]);
  });

  it("supersede stop 决策：本 attempt 仍是最新 → 停自己启动的租约", () => {
    // deadline abort / 页面卸载等同 attempt 取消：独占清理，不泄漏。
    expect(decideStopOnSupersede({
      attempt: 3, currentAttempt: 3, startedLeaseKey: "key-a", activeLeaseKey: null,
    })).toBe(true);
    expect(decideStopOnSupersede({
      attempt: 3, currentAttempt: 3, startedLeaseKey: "key-a", activeLeaseKey: "key-a",
    })).toBe(true);
  });

  it("supersede stop 决策：A 晚到、B 先成功且不同 key → A 及时停 K_A", () => {
    // 审查场景"可控时序回归·A 晚到 B 先成功"：B 的 K_b 已激活，
    // A 的取消此时才到达。A 的 K_a 上已无本会话使用者，由 A 停
    // （服务端持有计数保证其他观众共享 K_a 不受影响）。
    expect(decideStopOnSupersede({
      attempt: 1, currentAttempt: 2, startedLeaseKey: "key-a", activeLeaseKey: "key-b", newestStartedLeaseKey: "key-b",
    })).toBe(true);
    // B 已上报 key 但尚未激活（active 仍是 null）：同样及时停。
    expect(decideStopOnSupersede({
      attempt: 1, currentAttempt: 2, startedLeaseKey: "key-a", activeLeaseKey: null, newestStartedLeaseKey: "key-b",
    })).toBe(true);
  });

  it("supersede stop 决策：同 key 复用 → 不停（避免误释放 B 的持有）", () => {
    // B 激活了与 A 相同的 key（同 seek 目标复用缓存）。
    expect(decideStopOnSupersede({
      attempt: 1, currentAttempt: 2, startedLeaseKey: "key-a", activeLeaseKey: "key-a", newestStartedLeaseKey: "key-a",
    })).toBe(false);
    // B 已上报同 key 但尚未激活：也不能停。
    expect(decideStopOnSupersede({
      attempt: 1, currentAttempt: 2, startedLeaseKey: "key-a", activeLeaseKey: null, newestStartedLeaseKey: "key-a",
    })).toBe(false);
    // B 在途未上报 key（newest 未知）：保守不停，idle 回收兜底。
    expect(decideStopOnSupersede({
      attempt: 1, currentAttempt: 2, startedLeaseKey: "key-a", activeLeaseKey: null, newestStartedLeaseKey: null,
    })).toBe(false);
    // B 在途，active 还挂在 A 自己的 key 上（A 曾短暂激活）：不停。
    expect(decideStopOnSupersede({
      attempt: 1, currentAttempt: 2, startedLeaseKey: "key-a", activeLeaseKey: "key-a", newestStartedLeaseKey: null,
    })).toBe(false);
  });

  it("supersede stop 决策：attachHls 等待中被替代 → 不同 key 由 A 停", () => {
    // attachHls 等待清单加载时被新 seek 取代：A 的 attach 被 abort，
    // catch 分支决策与 attemptCanceled 分支一致。
    expect(decideStopOnSupersede({
      attempt: 4, currentAttempt: 5, startedLeaseKey: "key-a4", activeLeaseKey: "key-a5", newestStartedLeaseKey: "key-a5",
    })).toBe(true);
  });

  it("profileId 为 null 时退回 quality_height 路径（手动/原画兼容）", () => {
    const session = new LeaseSession("stable-web-0001");
    const body = session.buildStartBody({ bangumiId: 1, episode: 1, file: 0, startTime: 0, profileId: null, qualityHeight: 1080 });
    expect(body.profile_id).toBeUndefined();
    expect(body.quality_height).toBe(1080);
  });
});
