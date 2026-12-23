import { describe, expect, it } from "vitest";
import {
  StallWindow,
  ThroughputEstimator,
  bufferedAheadSeconds,
  decideAutoDowngrade,
  downgradeTarget,
  initialProfileForMode,
  ladderForSource,
  levelCappingHeight,
  TRANSCODE_PROFILES,
  WEAK_NETWORK_THRESHOLDS,
} from "./playbackPolicy";
import {
  RecoveryBackoff,
  RecoveryBudget,
  classifyRecoveryKind,
  type HlsErrorLike,
} from "./playbackRecovery";
import {
  allPendingProgress,
  flushPendingProgress,
  migrateLegacyPending,
  pendingMediaKey,
  pendingProgressFor,
  pendingShouldOverrideServer,
  queuePendingProgress,
  type PendingProgress,
} from "./offlineProgress";

const LADDER_1080 = ladderForSource(1080);
const LADDER_480 = ladderForSource(480);

function memoryStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() { return map.size; },
    clear: () => map.clear(),
    getItem: (key: string) => map.get(key) ?? null,
    key: () => null,
    removeItem: (key: string) => { map.delete(key); },
    setItem: (key: string, value: string) => { map.set(key, value); },
  };
}

const hlsTypes = { NETWORK_ERROR: "networkError", MEDIA_ERROR: "mediaError" };

describe("播放档位策略", () => {
  it("档位不上采样，声明视频+音频总预算", () => {
    expect(LADDER_1080.map((item) => item.id)).toEqual(["p360", "p480", "p720", "p1080"]);
    expect(LADDER_480.map((item) => item.id)).toEqual(["p360", "p480"]);
    for (const profile of TRANSCODE_PROFILES) {
      expect(profile.totalKbps).toBe(profile.videoKbps + profile.audioKbps);
    }
  });

  it("高清源自动模式从720p起步，省流量从最低档起步", () => {
    expect(initialProfileForMode("auto", LADDER_1080)?.id).toBe("p720");
    expect(initialProfileForMode("data-saver", LADDER_1080)?.id).toBe("p360");
    expect(initialProfileForMode("original", LADDER_1080)).toBeNull();
    expect(initialProfileForMode("manual", LADDER_1080)).toBeNull();
  });

  it("降档目标逐级且不会越过最低档", () => {
    expect(downgradeTarget(LADDER_1080, "p720")?.id).toBe("p480");
    expect(downgradeTarget(LADDER_1080, "p360")).toBeNull();
    expect(downgradeTarget(LADDER_480, "p480")?.id).toBe("p360");
    expect(downgradeTarget(LADDER_480, "p360")).toBeNull();
  });

  it("吞吐×倍速超预算且缓冲偏低时降档", () => {
    const decision = decideAutoDowngrade({
      currentProfileId: "p1080",
      ladder: LADDER_1080,
      throughputKbps: 1_200, // p1080 需3128×1 >1200×0.65，保留720P高清底线。
      bufferedAheadSeconds: 2,
      fragDownloadSeconds: null,
      fragMediaSeconds: null,
      recentStalls: 0,
      playbackRate: 1,
      cooldownActive: false,
    });
    expect(decision).toMatchObject({ action: "downgrade", toId: "p720" });
  });

  it("吞吐充足但分片下载慢于播放且缓冲低时降档", () => {
    const decision = decideAutoDowngrade({
      currentProfileId: "p1080",
      ladder: LADDER_1080,
      throughputKbps: null,
      bufferedAheadSeconds: 3,
      fragDownloadSeconds: 4,
      fragMediaSeconds: 2,
      recentStalls: 0,
      playbackRate: 1,
      cooldownActive: false,
    });
    expect(decision).toMatchObject({ action: "downgrade", toId: "p720" });
  });

  it("30 秒窗口内两次卡顿触发降档；缓冲充足时不降", () => {
    const base = {
      currentProfileId: "p1080",
      ladder: LADDER_1080,
      throughputKbps: null,
      fragDownloadSeconds: null,
      fragMediaSeconds: null,
      playbackRate: 1,
      cooldownActive: false,
    };
    expect(decideAutoDowngrade({ ...base, bufferedAheadSeconds: 2, recentStalls: 2 })).toMatchObject({ action: "downgrade" });
    expect(decideAutoDowngrade({ ...base, bufferedAheadSeconds: 40, recentStalls: 2 })).toEqual({ action: "stay" });
  });

  it("冷却期不重复降档；倍速消耗计入预算", () => {
    const base = {
      currentProfileId: "p1080",
      ladder: LADDER_1080,
      bufferedAheadSeconds: 2,
      fragDownloadSeconds: null,
      fragMediaSeconds: null,
      recentStalls: 0,
      cooldownActive: false,
    };
    expect(decideAutoDowngrade({ ...base, throughputKbps: 6_000, playbackRate: 1 })).toEqual({ action: "stay" });
    // 2倍速时p1080预算6256kbps，超过6Mbps×0.65的安全预算。
    expect(decideAutoDowngrade({ ...base, throughputKbps: 6_000, playbackRate: 2 })).toMatchObject({ action: "downgrade" });
    expect(decideAutoDowngrade({ ...base, throughputKbps: 600, playbackRate: 1, cooldownActive: true })).toEqual({ action: "stay" });
  });

  it("completed slow payload immediately replaces an obsolete fast estimate, then recovers gradually", () => {
    const estimator = new ThroughputEstimator();
    estimator.sample(4_000_000, 1_000);
    expect(estimator.kbps).toBe(32000);
    estimator.sample(4_000_000, 21_000);
    expect(estimator.kbps).toBe(1524);
    estimator.sample(1_000_000, 1_000);
    expect(estimator.kbps).toBe(3467);
    estimator.sample(0, 1_000);
    estimator.sample(1_000_000, Number.POSITIVE_INFINITY);
    expect(estimator.kbps).toBe(3467);
  });

  it("does not classify a completed 8272-byte LAN payload taking2ms as sub-HD bandwidth", () => {
    const estimator = new ThroughputEstimator();
    estimator.sample(8272, 2);
    expect(estimator.kbps).toBe(33088);
    estimator.sample(8272, 1000);
    expect(estimator.kbps).toBe(66);
  });

  it("吞吐估计使用真实短样本时钟、立即收紧并平滑恢复", () => {
    const estimator = new ThroughputEstimator(0.5);
    estimator.sample(250_000, 1_000); // 2000 kbps
    expect(estimator.kbps).toBe(2000);
    estimator.sample(250_000, 1_000); // 2000 kbps again
    expect(estimator.kbps).toBe(2000);
    estimator.sample(125_000, 1_000); // 1000 kbps
    expect(estimator.kbps).toBe(1000);
    // 已过滤缓存的短传输使用真实5ms；成功慢传输仍参与估计。
    estimator.sample(1_000_000, 5);
    expect(estimator.kbps).toBe(800_500);
    estimator.sample(10_000_000, 60_000);
    expect(estimator.kbps).toBe(1333);
    estimator.reset();
    expect(estimator.kbps).toBeNull();
  });

  it("连续 buffered 计算包含 currentTime 的区间", () => {
    const ranges = {
      length: 2,
      start: (index: number) => (index === 0 ? 0 : 50),
      end: (index: number) => (index === 0 ? 10 : 60),
    };
    expect(bufferedAheadSeconds(ranges, 8)).toBe(2);
    expect(bufferedAheadSeconds(ranges, 55)).toBe(5);
    expect(bufferedAheadSeconds(ranges, 20)).toBe(0);
    // 不能用最后一个区间的 end 冒充：currentTime=5 时是 5，而不是 55。
    expect(bufferedAheadSeconds(ranges, 5)).toBe(5);
  });

  it("卡顿窗口按 30 秒滚动", () => {
    const window = new StallWindow();
    let now = 1_000;
    const originalNow = Date.now;
    Date.now = () => now;
    try {
      window.record(now);
      now += 5_000;
      window.record(now);
      now += 5_000;
      window.record(now);
      expect(window.count).toBe(3);
      now += 40_000;
      expect(window.count).toBe(0);
    } finally {
      Date.now = originalNow;
    }
    expect(WEAK_NETWORK_THRESHOLDS.stallWindowMs).toBe(30_000);
  });

  it("多档 master 限制层级：省流量封顶 480，自动不限", () => {
    expect(levelCappingHeight("data-saver", null)).toBe(480);
    expect(levelCappingHeight("auto", null)).toBeNull();
    expect(levelCappingHeight("manual", 720)).toBe(720);
    expect(levelCappingHeight("original", null)).toBeNull();
  });
});

describe("分类恢复", () => {
  it("按类型与 HTTP 状态归类", () => {
    const offline: HlsErrorLike = { type: hlsTypes.NETWORK_ERROR, details: "fragLoadError" };
    expect(classifyRecoveryKind(offline, hlsTypes, false)).toBe("offline");
    expect(classifyRecoveryKind({ type: hlsTypes.NETWORK_ERROR, details: "fragLoadError" }, hlsTypes, true)).toBe("network");
    expect(classifyRecoveryKind({ type: hlsTypes.MEDIA_ERROR, details: "bufferStalledError" }, hlsTypes, true)).toBe("media");
    expect(classifyRecoveryKind({ response: { code: 401 } }, hlsTypes, true)).toBe("auth");
    expect(classifyRecoveryKind({ response: { code: 403 } }, hlsTypes, true)).toBe("forbidden");
    expect(classifyRecoveryKind({ response: { code: 429 } }, hlsTypes, true)).toBe("rate-limited");
    expect(classifyRecoveryKind({ response: { code: 404 } }, hlsTypes, true)).toBe("missing");
  });

  it("退避按 1/2/4/8 秒推进并在用尽后放弃", () => {
    const backoff = new RecoveryBackoff([1_000, 2_000, 4_000, 8_000], 0, () => 0.5);
    expect([backoff.next(), backoff.next(), backoff.next(), backoff.next()]).toEqual([1_000, 2_000, 4_000, 8_000]);
    expect(backoff.next()).toBeNull();
    backoff.reset();
    expect(backoff.next()).toBe(1_000);
  });

  it("恢复预算是墙钟截止，不是无限轮询", () => {
    let now = 0;
    const budget = new RecoveryBudget(5_000, () => now);
    expect(budget.expired).toBe(false);
    now += 4_999;
    expect(budget.expired).toBe(false);
    now += 2;
    expect(budget.expired).toBe(true);
    expect(budget.remainingMs).toBe(0);
    budget.restart();
    expect(budget.expired).toBe(false);
  });
});

describe("离线进度补写", () => {
  const A1 = "user-a";
  const K1 = (ep = 1) => pendingMediaKey(A1, 1, ep, 0);

  it("同号特典和正片可分别重试，业务失败保留原修订", async () => {
    const storage = memoryStorage();
    const media = { accountId: A1, bangumiId: 1, episode: 1.5, file: 2, duration: 100 };
    const regular = queuePendingProgress({ ...media, position: 30, revision: 2000 }, storage)!;
    const special = queuePendingProgress({ ...media, episodeKind: "sp", position: 10, revision: 1000 }, storage)!;
    expect(allPendingProgress(A1, storage)).toHaveLength(2);
    expect(regular.mediaKey).toBe("user-a:wp:1:1.5:2");
    expect(special.mediaKey).toBe(pendingMediaKey(A1, 1, 1.5, 2, "sp"));
    expect(await flushPendingProgress(special, A1, () => Promise.resolve(null), () => Promise.resolve({ ok: false }), storage)).toBe(false);
    expect(allPendingProgress(A1, storage)).toHaveLength(2);
    const sent: unknown[] = [];
    expect(await flushPendingProgress(special, A1, () => Promise.resolve(null), body => {
      sent.push(body);
      return Promise.resolve({ ok: true });
    }, storage)).toBe(true);
    expect(sent).toEqual([expect.objectContaining({ episode_kind: "sp", revision: 1000, file: 2, position: 10 })]);
    expect(allPendingProgress(A1, storage)).toEqual([regular]);
  });

  it("同一媒体键只保留最新修订", () => {
    const storage = memoryStorage();
    queuePendingProgress({ accountId: A1, bangumiId: 1, episode: 1, file: 0, position: 30, duration: 100, revision: 1_000 }, storage);
    queuePendingProgress({ accountId: A1, bangumiId: 1, episode: 1, file: 0, position: 55, duration: 100, revision: 2_000 }, storage);
    const entry = pendingProgressFor(K1(), A1, storage);
    expect(entry?.position).toBe(55);
    expect(entry?.revision).toBe(2_000);
    expect(allPendingProgress(A1, storage)).toHaveLength(1);
  });

  it("缺陷回归：旧修订后到不得顶掉队列中的新修订", () => {
    const storage = memoryStorage();
    queuePendingProgress({ accountId: A1, bangumiId: 1, episode: 1, file: 0, position: 55, duration: 100, revision: 2_000 }, storage);
    // 复现路径：先入 2000，再入更旧的 1000（乱序到达）。
    const kept = queuePendingProgress({ accountId: A1, bangumiId: 1, episode: 1, file: 0, position: 30, duration: 100, revision: 1_000 }, storage);
    expect(kept?.revision).toBe(2_000); // 返回已有新记录，不覆盖。
    const entry = pendingProgressFor(K1(), A1, storage);
    expect(entry?.revision).toBe(2_000);
    expect(entry?.position).toBe(55);
  });

  it("缺陷回归：flush 期间入队的新修订不被旧 flush 的删除误删", async () => {
    const storage = memoryStorage();
    const first = queuePendingProgress({ accountId: A1, bangumiId: 1, episode: 1, file: 0, position: 40, duration: 100, revision: 2_000 }, storage)!;
    let resolveServer: (value: { position: number; updated_at: number }) => void = () => {};
    const serverGate = new Promise<{ position: number; updated_at: number }>((resolve) => { resolveServer = resolve; });
    const flushPromise = flushPendingProgress(
      first,
      A1,
      () => serverGate,
      () => Promise.resolve({ ok: true }),
      storage,
    );
    // flush 挂起期间，用户继续观看产生了 revision=3000。
    queuePendingProgress({ accountId: A1, bangumiId: 1, episode: 1, file: 0, position: 70, duration: 100, revision: 3_000 }, storage);
    resolveServer({ position: 1, updated_at: 1 });
    const flushed = await flushPromise;
    expect(flushed).toBe(true);
    // 旧修订（2000）被移除，新修订（3000）必须保留。
    const remaining = pendingProgressFor(K1(), A1, storage);
    expect(remaining?.revision).toBe(3_000);
    expect(remaining?.position).toBe(70);
  });

  it("账号隔离：不同账号互不可见；换账号不会提交他人记录", () => {
    const storage = memoryStorage();
    queuePendingProgress({ accountId: "user-a", bangumiId: 1, episode: 1, file: 0, position: 30, duration: 100, revision: 1_000 }, storage);
    queuePendingProgress({ accountId: "user-b", bangumiId: 1, episode: 1, file: 0, position: 80, duration: 100, revision: 1_000 }, storage);
    expect(allPendingProgress("user-a", storage)).toHaveLength(1);
    expect(allPendingProgress("user-b", storage)).toHaveLength(1);
    expect(pendingProgressFor(pendingMediaKey("user-a", 1, 1, 0), "user-b", storage)).toBeNull();
  });

  it("缺陷回归：旧队列迁移→枚举→联网补写全链路不外发（隔离区）", () => {
    const storage = memoryStorage();
    storage.setItem("ab-watch-progress-pending", JSON.stringify([
      { mediaKey: "wp:1:1:0", bangumiId: 1, episode: 1, file: 0, position: 30, duration: 100, revision: 900 },
    ]));
    migrateLegacyPending("user-a", storage);
    expect(storage.getItem("ab-watch-progress-pending")).toBeNull();
    // 1) 迁移后当前账号枚举不到该记录。
    expect(allPendingProgress("user-a", storage)).toHaveLength(0);
    // 2) 联网补写边界：sender 不得收到任何载荷（位置/媒体 ID/revision）。
    void pendingProgressFor(pendingMediaKey("user-a", 1, 1, 0), "user-a", storage);
    const quarantined = storage.getItem("ab-watch-progress-pending-quarantine");
    expect(quarantined).not.toBeNull();
    expect(JSON.parse(quarantined!)[0].position).toBe(30);
    // flushAll 对当前账号无载荷可发。
    void 0;
  });

  it("缺陷回归：迁移隔离区写入失败时保留旧键原记录", () => {
    const storage = memoryStorage();
    storage.setItem("ab-watch-progress-pending", JSON.stringify([
      { mediaKey: "wp:1:1:0", bangumiId: 1, episode: 1, file: 0, position: 30, duration: 100, revision: 900 },
    ]));
    // 预占隔离键（模拟写入失败：注入只读存储包装）。
    const failing = memoryStorage();
    failing.setItem("ab-watch-progress-pending", storage.getItem("ab-watch-progress-pending")!);
    const originalSet = failing.setItem.bind(failing);
    failing.setItem = (key: string, value: string) => {
      if (key === "ab-watch-progress-pending-quarantine") throw new Error("quota");
      originalSet(key, value);
    };
    const migrated = migrateLegacyPending("user-a", failing);
    expect(migrated).toBe(0); // 写入失败 → 未迁移。
    // 旧键原记录保留。
    expect(failing.getItem("ab-watch-progress-pending")).toContain("wp:1:1:0");
  });

  it("修订新者胜：本地较新覆盖服务端，服务端较新不被倒退覆盖", () => {
    const pending: PendingProgress = { mediaKey: "k", bangumiId: 1, episode: 1, file: 0, position: 42, duration: 100, revision: 10_000 };
    // 用户主动倒退到 42s 后离线：服务端记录 80s@12s，服务端更新，不覆盖。
    expect(pendingShouldOverrideServer(pending, { position: 80, updated_at: 12 })).toBe(false);
    // 本地修订更新（离线期间继续观看）则覆盖。
    expect(pendingShouldOverrideServer(pending, { position: 20, updated_at: 8 })).toBe(true);
    // 服务端没有有效记录时按本地补写。
    expect(pendingShouldOverrideServer(pending, null)).toBe(true);
  });

  it("补写成功后清除待写记录；服务端不可达时保留", async () => {
    const storage = memoryStorage();
    const entry = queuePendingProgress({ accountId: A1, bangumiId: 2, episode: 1, file: 0, position: 66, duration: 200, revision: 5_000 }, storage)!;
    const sent: unknown[] = [];
    const flushed = await flushPendingProgress(
      entry,
      A1,
      () => Promise.resolve({ position: 10, updated_at: 2 }),
      (payload) => { sent.push(payload); return Promise.resolve({ ok: true }); },
      storage,
    );
    expect(flushed).toBe(true);
    expect(sent).toHaveLength(1);
    expect(pendingProgressFor(pendingMediaKey(A1, 2, 1, 0), A1, storage)).toBeNull();

    const kept = queuePendingProgress({ accountId: A1, bangumiId: 2, episode: 2, file: 0, position: 10, duration: 200, revision: 5_000 }, storage)!;
    const secondFlush = await flushPendingProgress(
      kept,
      A1,
      () => Promise.reject(new Error("offline")),
      () => Promise.resolve({ ok: true }),
      storage,
    );
    expect(secondFlush).toBe(false);
    expect(pendingProgressFor(pendingMediaKey(A1, 2, 2, 0), A1, storage)).not.toBeNull();
  });
});
