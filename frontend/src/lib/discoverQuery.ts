import { queryOptions } from "@tanstack/react-query";
import { endpoints } from "./api";
import { clearLocalCache, readLocalCache, writeLocalCache, type LocalCacheEntry } from "./localCache";
import type { MikanCard } from "../types";

const namespace = (userId: string) => `discover:${encodeURIComponent(userId)}`;
export const discoveryQueryKey = (userId: string, kind: "calendar" | "search", term: string) => [`mikan-${kind}`, String(userId), term] as const;
export function discoveryQueryOptions(userId: string, kind: "calendar" | "search", term: string) {
  const cacheNamespace = namespace(userId);
  const cacheKey = JSON.stringify([kind, term]);
  type Listing = { ok: boolean; items: MikanCard[] };
  let cached: LocalCacheEntry<Listing> | null | undefined;
  const read = () => {
    if (cached === undefined) {
      cached = readLocalCache<Listing>(cacheNamespace, cacheKey, { maxAgeMs: 7 * 24 * 60 * 60_000 });
      if (cached && (!Array.isArray(cached.value?.items) || cached.value.items.some((item) => !item || typeof item.title !== "string"))) cached = null;
    }
    return cached;
  };
  return queryOptions({
    queryKey: discoveryQueryKey(userId, kind, term),
    queryFn: async ({ signal }) => {
      const data = await (kind === "search" ? endpoints.search(term, signal) : endpoints.calendar(term, signal));
      signal.throwIfAborted();
      writeLocalCache(cacheNamespace, cacheKey, data);
      return data;
    },
    staleTime: kind === "search" ? 30 * 60_000 : 15 * 60_000,
    gcTime: 24 * 60 * 60_000,
    initialData: () => read()?.value,
    initialDataUpdatedAt: () => read()?.storedAt,
  });
}
export function clearDiscoveryCache(userId: string) { clearLocalCache(namespace(userId)); }
