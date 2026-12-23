// 跨会话的 localStorage 查询水合缓存：弱网或离线时先渲染上次的数据，
// React Query 随后在后台重新拉取（stale-while-revalidate）。
const CACHE_VERSION = "v1";
const PREFIX = `aniplayer:${CACHE_VERSION}:`;
const DEFAULT_MAX_BYTES = 3_000_000;

export interface LocalCacheEntry<T> {
  value: T;
  storedAt: number;
}

export interface LocalCacheOptions {
  maxAgeMs?: number;
  maxBytes?: number;
}

export function cacheKey(namespace: string, key: string): string {
  return `${PREFIX}${namespace}:${key}`;
}

export function readLocalCache<T>(namespace: string, key: string, options: LocalCacheOptions = {}): LocalCacheEntry<T> | null {
  try {
    const raw = window.localStorage.getItem(cacheKey(namespace, key));
    if (!raw || raw.length > (options.maxBytes ?? DEFAULT_MAX_BYTES)) return null;
    const parsed = JSON.parse(raw) as Partial<LocalCacheEntry<T>> | null;
    if (typeof parsed?.storedAt !== "number" || !Number.isFinite(parsed.storedAt) || parsed.value === undefined) return null;
    if (options.maxAgeMs !== undefined && Date.now() - parsed.storedAt > options.maxAgeMs) return null;
    return { value: parsed.value as T, storedAt: parsed.storedAt };
  } catch {
    return null;
  }
}

export function writeLocalCache<T>(namespace: string, key: string, value: T, options: LocalCacheOptions = {}): boolean {
  try {
    const payload = JSON.stringify({ storedAt: Date.now(), value });
    if (payload.length > (options.maxBytes ?? DEFAULT_MAX_BYTES)) return false;
    window.localStorage.setItem(cacheKey(namespace, key), payload);
    return true;
  } catch {
    return false;
  }
}

export function clearLocalCache(namespace: string, key?: string): void {
  try {
    if (key !== undefined) {
      window.localStorage.removeItem(cacheKey(namespace, key));
      return;
    }
    const doomed: string[] = [];
    for (let index = 0; index < window.localStorage.length; index += 1) {
      const name = window.localStorage.key(index);
      if (name?.startsWith(`${PREFIX}${namespace}:`)) doomed.push(name);
    }
    doomed.forEach((name) => window.localStorage.removeItem(name));
  } catch {
    return;
  }
}
