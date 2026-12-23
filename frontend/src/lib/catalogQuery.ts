import { useEffect } from "react";
import { queryOptions, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import type { CatalogPayload, EpisodeStatus, WatchProgress } from "../types";
import { tNow } from "../i18n";
import { endpoints } from "./api";
import { loadCatalogCache, saveCatalogCache, type CatalogCacheOptions } from "./catalogCache";
import { readLocalCache, writeLocalCache, type LocalCacheEntry } from "./localCache";

const CACHE_MAX_AGE_MS = 7 * 24 * 60 * 60_000;
export const catalogQueryKey = (userId: string) => ["catalog", String(userId)] as const;
export const watchProgressQueryKey = (userId: string) => ["watch-progress", String(userId)] as const;
export const episodeMediaQueryKey = (userId: string, itemId: number) => ["episode-media", String(userId), itemId] as const;

/** Replacement changes file indexes/thumbnails; the 6h detail cache must not
 * keep serving the pre-replacement media card. */
export function invalidateEpisodeMedia(client: QueryClient, userId: string, itemId: number): void {
  void client.invalidateQueries({ queryKey: episodeMediaQueryKey(userId, itemId) });
}

/** Optimistically show a just-submitted replacement as downloading.
 *
 * The catalog snapshot is rebuilt in the background; without this the old
 * "missing" row (and its stale qB line) stays visible until a fresh snapshot
 * arrives. The live download endpoint fills in the real progress/stage.
 */
export function markEpisodesReplacing(
  client: QueryClient,
  userId: string,
  itemId: number,
  episodes: number[],
  episodeKind: "tv" | "sp" = "tv",
): void {
  const wanted = new Set(episodes.map(Number));
  client.setQueryData<CatalogPayload>(catalogQueryKey(userId), (current) => {
    if (!current?.items?.length) return current;
    let changed = false;
    const markRows = (rows?: EpisodeStatus[]) => rows?.map((row) => {
      if (!wanted.has(Number(row.episode)) || row.status === "complete") return row;
      changed = true;
      return {
        ...row,
        status: "downloading" as const,
        replacement_pending: true,
        progress: { ratio: 0, percent: 0, total_size: 0, completed_size: 0, download_speed: 0, eta_seconds: null },
        tooltip: [tNow("catalog.tooltip.replaceSubmitted"), row.tooltip].filter(Boolean).join("\n"),
        // B2 目录码: 乐观态提示同步写入结构化行(旧 tooltip 兼容字段照旧, 经同一 i18n 键本地化)。
        tooltip_lines: [{ key: "catalog.tooltip.replaceSubmitted" }, ...(row.tooltip_lines || [])],
      };
    });
    const items = current.items.map((item) => {
      if (Number(item.id) !== Number(itemId)) return item;
      return episodeKind === "sp"
        ? { ...item, special_episode_statuses: markRows(item.special_episode_statuses) }
        : { ...item, episode_statuses: markRows(item.episode_statuses) || [] };
    });
    return changed ? { ...current, items } : current;
  });
}
type ProgressPayload = { ok: boolean; items: Record<string, WatchProgress> };

export function catalogQueryOptions(userId: string) {
  return queryOptions({
    queryKey: catalogQueryKey(userId),
    queryFn: async ({ signal }) => {
      const data = await endpoints.catalog(false, signal);
      signal.throwIfAborted();
      void saveCatalogCache(userId, data, { signal });
      return data;
    },
    staleTime: 30_000,
    refetchInterval: 60_000,
  });
}

export async function hydrateCatalogQuery(client: QueryClient, userId: string, signal: AbortSignal, options: CatalogCacheOptions & { deferCache?: boolean } = {}): Promise<void> {
  const key = catalogQueryKey(userId);
  const query = client.getQueryCache().find<CatalogPayload>({ queryKey: key, exact: true });
  if (!query || query.state.data !== undefined || signal.aborted || options.deferCache) return;
  try {
    const entry = await loadCatalogCache<CatalogPayload>(userId, { maxAgeMs: CACHE_MAX_AGE_MS, ...options });
    if (!entry || signal.aborted || query.state.data !== undefined || client.getQueryCache().find({ queryKey: key, exact: true }) !== query) return;
    if (!entry.value || !Array.isArray(entry.value.items) || entry.value.items.some((item) => !item || typeof item.title !== "string" || !Array.isArray(item.episode_statuses))) return;
    // setQueryData resets error/retry fields. Hydration changes only the missing
    // data: an in-flight request, its retry, or its failure keeps its own state.
    query.setState({
      data: entry.value,
      dataUpdatedAt: entry.storedAt,
      dataUpdateCount: query.state.dataUpdateCount + 1,
      status: query.state.status === "pending" ? "success" : query.state.status,
    });
  } catch {
    // Storage and decompression are optional; neither can block network data.
  }
}

export function useCatalogQuery(userId: string, options: { enabled?: boolean; refetchInterval?: number | false; deferCache?: boolean } = {}) {
  const { deferCache = false, ...queryOptionsOverride } = options;
  const client = useQueryClient();
  const query = useQuery({ ...catalogQueryOptions(userId), ...queryOptionsOverride });
  useEffect(() => {
    const controller = new AbortController();
    void hydrateCatalogQuery(client, userId, controller.signal, { deferCache });
    return () => controller.abort();
  }, [client, deferCache, userId]);
  return query;
}

export function watchProgressQueryOptions(userId: string, cacheOptions: { maxAgeMs?: number; deferCache?: boolean } = {}, client?: QueryClient) {
  let cached: LocalCacheEntry<ProgressPayload> | null | undefined;
  const read = () => {
    // Query.setOptions applies initialData as a new success state even after
    // an error. Existing queries hydrate separately so retries stay intact.
    if (cacheOptions.deferCache || (client && client.getQueryState(watchProgressQueryKey(userId)) !== undefined)) return null;
    if (cached === undefined) cached = readLocalCache<ProgressPayload>("watch-progress", userId, { maxAgeMs: cacheOptions.maxAgeMs ?? CACHE_MAX_AGE_MS });
    return cached;
  };
  return queryOptions({
    queryKey: watchProgressQueryKey(userId),
    queryFn: async ({ signal }) => {
      const data = await endpoints.watchProgress(signal);
      signal.throwIfAborted();
      writeLocalCache("watch-progress", userId, data);
      return data;
    },
    staleTime: 15_000,
    initialData: () => read()?.value,
    initialDataUpdatedAt: () => read()?.storedAt,
  });
}

export async function hydrateWatchProgressQuery(client: QueryClient, userId: string, signal: AbortSignal, options: { maxAgeMs?: number; deferCache?: boolean } = {}): Promise<void> {
  if (options.deferCache || signal.aborted) return;
  await Promise.resolve();
  const key = watchProgressQueryKey(userId);
  const query = client.getQueryCache().find<ProgressPayload>({ queryKey: key, exact: true });
  if (!query || query.state.data !== undefined || signal.aborted || options.deferCache) return;
  const entry = readLocalCache<ProgressPayload>("watch-progress", userId, { maxAgeMs: options.maxAgeMs ?? CACHE_MAX_AGE_MS });
  if (!entry || signal.aborted || query.state.data !== undefined || client.getQueryCache().find({ queryKey: key, exact: true }) !== query) return;
  if (!entry.value?.items || typeof entry.value.items !== "object" || Array.isArray(entry.value.items)) return;
  query.setState({
    data: entry.value,
    dataUpdatedAt: entry.storedAt,
    dataUpdateCount: query.state.dataUpdateCount + 1,
    status: query.state.status === "pending" ? "success" : query.state.status,
  });
}

export function useWatchProgressQuery(userId: string, options: { enabled?: boolean; staleTime?: number; deferCache?: boolean } = {}) {
  const { deferCache = false, ...queryOptionsOverride } = options;
  const client = useQueryClient();
  const query = useQuery({ ...watchProgressQueryOptions(userId, { deferCache }, client), ...queryOptionsOverride });
  useEffect(() => {
    const controller = new AbortController();
    void hydrateWatchProgressQuery(client, userId, controller.signal, { deferCache });
    return () => controller.abort();
  }, [client, deferCache, userId]);
  return query;
}


export async function sleep(ms: number): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * 有界轮询目录快照直至「新鲜」(换源/重试/上传等用户动作后调用):
 * 后台重建需 30-180s, 期间 catalog 只能返回旧快照——每 intervalMs 拉一次,
 * 出现「动作开始之后才发布」的新快照即失效缓存让 UI 刷新。
 * 返回是否等到了新快照。超时后失效一次缓存, 交回 60s 常规轮询。
 */
export async function pollCatalogUntilFresh(
  client: QueryClient,
  userId: string,
  options: { intervalMs?: number; maxPolls?: number; freshMaxAgeSeconds?: number; initialDelayMs?: number } = {},
): Promise<boolean> {
  const { intervalMs = 5000, maxPolls = 45, freshMaxAgeSeconds = 90, initialDelayMs = 0 } = options;
  const startedAt = Date.now();
  await sleep(initialDelayMs);
  for (let poll = 0; poll < maxPolls; poll++) {
    if (poll > 0) await sleep(intervalMs);
    try {
      const data = await client.fetchQuery({ ...catalogQueryOptions(userId), staleTime: 0 });
      const fetchedAt = Date.now();
      const age = typeof data.cache_age_seconds === "number" ? data.cache_age_seconds : Number.MAX_SAFE_INTEGER;
      // 快照年龄是服务端时钟测的, 换算回客户端时间线可与动作起点直接比较;
      // 5s 余量覆盖年龄取整与请求时延。只有绝对年龄达标 AND 发布时间晚于
      // 动作起点的快照才算新——否则动作前 90s 内发布的旧快照会第一轮秒过。
      const generatedAt = fetchedAt - age * 1000;
      if (age <= freshMaxAgeSeconds && generatedAt >= startedAt - 5_000) {
        await client.invalidateQueries({ queryKey: catalogQueryKey(userId) });
        return true;
      }
    } catch {
      // 单次拉取失败(网络/刷新中): 继续下一轮
    }
  }
  await client.invalidateQueries({ queryKey: catalogQueryKey(userId) });
  return false;
}
