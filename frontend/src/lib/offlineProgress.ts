import { watchMediaKey, type WatchProgress } from "./watchProgress";

// 离线进度补写：本地进度带媒体键与修订时间戳，联网后按
// “新修订优先”合并（不取最大位置——用户可能主动倒退）。
//
// 修复的确定性缺陷：
//  1) 全局队列键没有账号维度 → 换账号后可能把上一账号的进度提交给
//     当前账号。现在存储键与 mediaKey 都带 accountId。
//  2) 入队不比较修订：先入 revision=2000 再入旧的 1000 会把新记录
//     顶掉。现在入队按修订保留新者。
//  3) flush 完成按 mediaKey 删除：flush 期间入队的新修订会被旧 flush
//     的删除误删。现在删除只移除“本次确认成功的那一版修订”。
//  4) 修订时间在进度事件产生时固定，不是网络失败时。

export type PendingProgress = {
  /** 含账号与媒体：`{accountId}:wp:{bangumiId}:{episode}:{file}`。 */
  mediaKey: string;
  bangumiId: number;
  episode: number;
  episodeKind?: "tv" | "sp";
  file: number;
  position: number;
  duration: number;
  /** 墙钟毫秒。代表进度产生时间；比较修订用它而不是位置。 */
  revision: number;
};

export type ProgressStorage = {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
};

const MAX_PENDING = 100;
/** 无归属旧记录的隔离键：不会被任何账号的自动补写枚举上传。 */
const QUARANTINE_KEY = "ab-watch-progress-pending-quarantine";

/** 隔离区记录（人工核查用）。 */
export function quarantinedPending(storage?: ProgressStorage): PendingProgress[] {
  const target = safeStorage(storage);
  if (!target) return [];
  try {
    const raw = target.getItem(QUARANTINE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

export function pendingStorageKey(accountId: string): string {
  return `ab-watch-progress-pending:${accountId}`;
}

export function pendingMediaKey(accountId: string, bangumiId: number, episode: number, file: number, kind?: "tv" | "sp"): string {
  return `${accountId}:wp:${watchMediaKey(bangumiId, episode, file, kind)}`;
}

function safeStorage(storage?: ProgressStorage): ProgressStorage | null {
  if (storage) return storage;
  try {
    if (typeof localStorage !== "undefined") return localStorage;
  } catch {
    // 隐私模式等场景 localStorage 可能直接抛错。
  }
  return null;
}

function readPending(storage: ProgressStorage, accountId: string): PendingProgress[] {
  try {
    const raw = storage.getItem(pendingStorageKey(accountId));
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (entry): entry is PendingProgress =>
        entry && typeof entry === "object" && typeof entry.mediaKey === "string" && Number.isFinite(Number(entry.revision)),
    );
  } catch {
    return [];
  }
}

function writePending(storage: ProgressStorage, accountId: string, entries: PendingProgress[]): void {
  try {
    storage.setItem(pendingStorageKey(accountId), JSON.stringify(entries.slice(-MAX_PENDING)));
  } catch {
    // 空间不足时静默丢弃，进度仍有服务端/旧本地备份。
  }
}

/**
 * 记录一条待补写进度。同一 mediaKey 只保留修订更新的那一条
 * （旧修订入队不会顶掉已在队列中的新修订）。
 */
export function queuePendingProgress(
  entry: Omit<PendingProgress, "revision" | "mediaKey"> & { revision?: number; accountId?: string },
  storage?: ProgressStorage,
): PendingProgress | null {
  const target = safeStorage(storage);
  if (!target) return null;
  const accountId = String(entry.accountId || "anonymous");
  const revision = Number.isFinite(entry.revision) ? Number(entry.revision) : Date.now();
  const mediaKey = pendingMediaKey(accountId, entry.bangumiId, entry.episode, entry.file, entry.episodeKind);
  const next: PendingProgress = {
    mediaKey,
    bangumiId: entry.bangumiId,
    episode: entry.episode,
    file: entry.file,
    ...(entry.episodeKind === "sp" ? { episodeKind: "sp" as const } : {}),
    position: Math.max(0, Number(entry.position) || 0),
    duration: Math.max(0, Number(entry.duration) || 0),
    revision,
  };
  const entries = readPending(target, accountId);
  const existing = entries.find((item) => item.mediaKey === next.mediaKey);
  if (existing && existing.revision >= next.revision) return existing; // 队列中已是新修订。
  const rest = entries.filter((item) => item.mediaKey !== next.mediaKey);
  rest.push(next);
  writePending(target, accountId, rest);
  return next;
}

export function pendingProgressFor(mediaKey: string, accountId = "anonymous", storage?: ProgressStorage): PendingProgress | null {
  const target = safeStorage(storage);
  if (!target) return null;
  return readPending(target, accountId).find((item) => item.mediaKey === mediaKey) || null;
}

/** 只删除“这一 mediaKey 的指定修订”；更新修订的记录保留。 */
export function dropPendingRevision(mediaKey: string, revision: number, accountId = "anonymous", storage?: ProgressStorage): void {
  const target = safeStorage(storage);
  if (!target) return;
  const entries = readPending(target, accountId);
  const kept = entries.filter((item) => !(item.mediaKey === mediaKey && item.revision === revision));
  if (kept.length !== entries.length) writePending(target, accountId, kept);
}

export function allPendingProgress(accountId = "anonymous", storage?: ProgressStorage): PendingProgress[] {
  const target = safeStorage(storage);
  if (!target) return [];
  return readPending(target, accountId);
}

/** 兼容旧数据：迁移无账号前缀的历史队列（一次性）。 */
export function migrateLegacyPending(accountId: string, storage?: ProgressStorage): number {
  const target = safeStorage(storage);
  if (!target) return 0;
  const raw = target.getItem("ab-watch-progress-pending");
  if (!raw) return 0;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return 0;
    const migrated: PendingProgress[] = [];
    for (const entry of parsed as Record<string, unknown>[]) {
      if (!entry || typeof entry !== "object" || typeof entry.mediaKey !== "string") continue;
      if (String(entry.mediaKey).includes(":wp:")) continue; // 已带账号。
      // 无账号归属的旧记录无法确认属于当前登录账号：写入隔离区，
      // 不自动归给当前账号（避免导入另一账号的历史）。
      migrated.push({
        mediaKey: `unattributed:${String(entry.mediaKey)}`,
        bangumiId: Number(entry.bangumiId) || 0,
        episode: Number(entry.episode) || 0,
        file: Number(entry.file) || 0,
        position: Math.max(0, Number(entry.position) || 0),
        duration: Math.max(0, Number(entry.duration) || 0),
        revision: Number(entry.revision) || 0,
      });
    }
    // 写入独立隔离键（不进入任何账号的待上传队列）；写入成功才
    // 移除旧键——写入失败时保留原记录不丢失。
    if (migrated.length > 0) {
      try {
        const quarantineRaw = target.getItem(QUARANTINE_KEY);
        const existing: PendingProgress[] = quarantineRaw ? JSON.parse(quarantineRaw) : [];
        const knownKeys = new Set(existing.map((row) => row.mediaKey));
        const additions = migrated.filter((row) => !knownKeys.has(row.mediaKey));
        target.setItem(QUARANTINE_KEY, JSON.stringify([...existing, ...additions].slice(-MAX_PENDING)));
      } catch {
        return 0; // 隔离区写入失败：保留旧键，不丢原记录。
      }
      target.removeItem("ab-watch-progress-pending");
    }
    return migrated.length;
  } catch {
    return 0; // 解析失败保留原记录，不冒险迁移。
  }
}

export type ServerProgressLike = {
  position?: number | string;
  updated_at?: number | string | null;
  /** 服务端持久化的事件修订（毫秒）；存在时优先于接收时间比较。 */
  revision?: number | string | null;
} | null | undefined;

/**
 * 服务端记录与本地待补写记录冲突时，以事件修订新者为准。
 * 服务端已持久化 revision（新协议）时直接比较事件修订；
 * 旧记录无 revision 时回退接收时间比较。两侧都未知时保守保留
 * 服务端数据（不覆盖有效历史）。
 */
export function pendingShouldOverrideServer(
  pending: PendingProgress,
  server: ServerProgressLike,
): boolean {
  const serverEventRevision = Number(server?.revision || 0);
  if (serverEventRevision > 0) {
    return pending.revision > serverEventRevision;
  }
  const serverRevisionMs = Number(server?.updated_at || 0) * 1000;
  if (!Number.isFinite(serverRevisionMs) || serverRevisionMs <= 0) return true;
  return pending.revision > serverRevisionMs + 500;
}

export type PendingFlushSender = (payload: {
  bangumi_id: number;
  episode: number;
  episode_kind?: "tv" | "sp";
  file: number;
  position: number;
  duration: number;
  /** 事件产生时固定的修订；服务端原子冲突判断依据。 */
  revision: number;
}) => Promise<{ ok: boolean; item?: ServerProgressLike }>;

/**
 * 把一条待补写进度推到服务端：先取服务端当前值比较修订，
 * 本地较新才 PUT；成功后只移除本次确认的那一版修订。
 */
export async function flushPendingProgress(
  entry: PendingProgress,
  accountId: string,
  fetchServer: () => Promise<ServerProgressLike>,
  sender: PendingFlushSender,
  storage?: ProgressStorage,
): Promise<boolean> {
  let server: ServerProgressLike;
  try {
    server = await fetchServer();
  } catch {
    return false; // 服务端暂不可达，保留待写记录等下一次。
  }
  if (!pendingShouldOverrideServer(entry, server)) {
    dropPendingRevision(entry.mediaKey, entry.revision, accountId, storage);
    return false;
  }
  try {
    const response = await sender({
      bangumi_id: entry.bangumiId,
      episode: entry.episode,
      file: entry.file,
      ...(entry.episodeKind === "sp" ? { episode_kind: "sp" as const } : {}),
      position: entry.position,
      duration: entry.duration,
      revision: entry.revision, // 事件时间，不是发送时间。
    });
    if (!response.ok) return false;
  } catch {
    return false;
  }
  // 只删本次成功的修订；flush 期间入队的新修订保留。
  dropPendingRevision(entry.mediaKey, entry.revision, accountId, storage);
  return true;
}

/** 页面加载/联网时调用：把当前账号的待写记录按序补写（有界，避免风暴）。 */
export async function flushAllPendingProgress(
  accountId: string,
  fetchSingle: (entry: PendingProgress) => Promise<ServerProgressLike>,
  sender: PendingFlushSender,
  storage?: ProgressStorage,
  limit = 20,
): Promise<{ flushed: number; kept: number }> {
  const entries = allPendingProgress(accountId, storage).slice(0, limit);
  let flushed = 0;
  let kept = 0;
  for (const entry of entries) {
    const ok = await flushPendingProgress(entry, accountId, () => fetchSingle(entry), sender, storage);
    if (ok) flushed += 1;
    else kept += 1;
  }
  return { flushed, kept };
}

type ProgressEvent = Omit<WatchProgress, "completed" | "updated_at"> & { revision: number };

export function queueWatchEvent(accountId: string, event: ProgressEvent): void {
  queuePendingProgress({
    accountId, bangumiId: event.bangumi_id, episode: event.episode, episodeKind: event.episode_kind,
    file: event.file, position: event.position, duration: event.duration, revision: event.revision,
  });
}

/** Unload and source switches cannot await a response. Queue the original event on failure. */
export function persistWatchKeepalive(accountId: string, event: ProgressEvent): void {
  const retry = () => queueWatchEvent(accountId, event);
  try {
    void fetch("/api/v1/watch-progress", {
      method: "PUT", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(event), keepalive: true,
    }).then(response => { if (!response.ok) retry(); }, retry);
  } catch { retry(); }
}
