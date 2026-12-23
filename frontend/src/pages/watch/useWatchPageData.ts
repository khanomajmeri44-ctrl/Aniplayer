import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient, type QueryKey } from "@tanstack/react-query";
import { endpoints } from "../../lib/api";
import { useCatalogQuery, useWatchProgressQuery } from "../../lib/catalogQuery";
import { readLocalCache, writeLocalCache } from "../../lib/localCache";
import type { WatchProgress } from "../../types";

type Kind = "cast" | "staff" | "episodes";
const CACHE_MAX_AGE_MS = 7 * 24 * 60 * 60_000;
type PagePayload = { ok: boolean; items: unknown[] };

// Persistent data is account-scoped. Validate the arrays consumed by rendering
// before restoring optional storage; failed/aborted responses never replace it.
function validPayload(value: PagePayload, kind: Kind): boolean {
  const record = (item: unknown): item is Record<string, unknown> => Boolean(item) && typeof item === "object" && !Array.isArray(item);
  const finite = (item: unknown): item is number => typeof item === "number" && Number.isFinite(item);
  const optionalText = (item: unknown) => item === undefined || item === null || typeof item === "string";
  if (!value || value.ok !== true || !Array.isArray(value.items)) return false;
  if (kind !== "episodes" && (!("state" in value) || !["ready", "warming", "unmatched"].includes(String(value.state)))) return false;
  if ("series_entries" in value && (!Array.isArray(value.series_entries) || !value.series_entries.every(entry => record(entry) && finite(entry.id) && typeof entry.label === "string"))) return false;
  return value.items.every((item) => {
    if (!record(item) || typeof item.name !== "string") return false;
    if (kind === "episodes") return finite(item.episode) && Number.isInteger(item.file) && Number(item.file) >= 0
      && typeof item.playable === "boolean" && typeof item.status === "string" && optionalText(item.thumbnail);
    if (!finite(item.id) || !optionalText(item.avatar)) return false;
    const nested = item[kind === "cast" ? "roles" : "credits"];
    return Array.isArray(nested) && nested.every(entry => record(entry) && (kind === "cast"
      ? finite(entry.id) && typeof entry.name === "string" && optionalText(entry.avatar)
      : typeof entry.relation === "string" && optionalText(entry.episodes)));
  });
}

function useCachedPageQuery<T extends PagePayload>(
  userId: string, bangumiId: number, kind: Kind, queryKey: QueryKey,
  fetchData: (signal: AbortSignal) => Promise<T>, staleTime: number,
) {
  const client = useQueryClient();
  const namespace = `watch-page-${kind}`;
  const scope = `${userId}:${bangumiId}`;
  const saved = useMemo(() => {
    const entry = readLocalCache<T>(namespace, scope, { maxAgeMs: CACHE_MAX_AGE_MS, maxBytes: 500_000 });
    return entry && validPayload(entry.value, kind) ? entry : null;
  }, [kind, namespace, scope]);
  return useQuery({
    queryKey,
    queryFn: async ({ signal }) => {
      const data = await fetchData(signal);
      signal.throwIfAborted();
      if ("state" in data && data.state === "warming" && data.items.length === 0) {
        const previous = client.getQueryData<T>(queryKey);
        if (previous && validPayload(previous, kind) && previous.items.length > 0) {
          // Keep real cards while retrying warm-up. The warming state still
          // prevents diagnostics from claiming refreshed content is complete.
          return { ...data, items: previous.items };
        }
      }
      if (validPayload(data, kind) && data.ok && !("state" in data && data.state === "warming")) {
        writeLocalCache(namespace, scope, data, { maxBytes: 500_000 });
      }
      return data;
    },
    enabled: bangumiId > 0,
    staleTime,
    gcTime: CACHE_MAX_AGE_MS,
    refetchOnMount: (query) => query.state.data && "state" in query.state.data && query.state.data.state === "warming" ? "always" : true,
    refetchInterval: (query) => query.state.data && "state" in query.state.data && query.state.data.state === "warming" ? 1000 : false,
    // Existing queries own their retry/error state. Restore only a new query.
    initialData: () => client.getQueryState(queryKey) === undefined ? saved?.value : undefined,
    initialDataUpdatedAt: saved?.storedAt,
  });
}

/** Page information starts immediately and never owns a playback admission
 * gate. Query cancellation, account caches and progress merging live here. */
export function useWatchPageData(userId: string, bangumiId: number) {
  const catalog = useCatalogQuery(userId, { enabled: bangumiId > 0 });
  const catalogItem = useMemo(
    () => catalog.data?.items.find((entry) => Number(entry.id) === bangumiId),
    [bangumiId, catalog.data],
  );
  const cast = useCachedPageQuery(userId, bangumiId, "cast", ["voice-cast", userId, bangumiId],
    (signal) => endpoints.voiceCast(bangumiId, signal), 24 * 60 * 60_000);
  const staff = useCachedPageQuery(userId, bangumiId, "staff", ["production-staff", userId, bangumiId],
    (signal) => endpoints.productionStaff(bangumiId, signal), 24 * 60 * 60_000);
  const episodeMedia = useCachedPageQuery(userId, bangumiId, "episodes", ["episode-media", userId, bangumiId],
    (signal) => endpoints.episodeMedia(bangumiId, signal), 30_000);
  const allWatchProgress = useWatchProgressQuery(userId);
  const [watchProgress, setWatchProgress] = useState<Record<string, WatchProgress>>({});
  useEffect(() => {
    const items = allWatchProgress.data?.items;
    if (!items) return;
    setWatchProgress((prev) => {
      const merged = { ...prev };
      for (const [key, item] of Object.entries(items)) {
        const existing = merged[key];
        if (!existing || Number(item.updated_at || 0) >= Number(existing.updated_at || 0)) merged[key] = item;
      }
      return merged;
    });
  }, [allWatchProgress.data]);
  const episodes = useMemo(() => episodeMedia.data?.items || [], [episodeMedia.data]);
  const seriesEntries = useMemo(() => episodeMedia.data?.series_entries || [], [episodeMedia.data]);
  // B2 目录码: 篇章标签的数据中立形态(kind/season/arc), 渲染由 WatchPage 按语言
  // 组合; label 保留为旧后端兜底(缺 kind 时原样显示)。
  const currentEntry = seriesEntries.find((entry) => entry.id === bangumiId);
  return {
    catalogItem, cast, staff, episodeMedia, episodes, seriesEntries, watchProgress, setWatchProgress,
    watchProgressReady: allWatchProgress.data !== undefined,
    seriesKey: episodeMedia.data?.series_key || "",
    installmentLabel: episodeMedia.data?.installment_label || "",
    installmentKind: episodeMedia.data?.installment_kind,
    installmentSeason: currentEntry?.season,
    installmentArc: currentEntry?.arc,
  };
}
