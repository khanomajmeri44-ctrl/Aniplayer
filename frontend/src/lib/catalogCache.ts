// 片库目录的跨会话缓存。catalog 快照已达 MB 级：原始 JSON 直写 localStorage 会顶到
// 浏览器 ~5MB 配额墙（UTF-16 下 2.6M 字符即 5.2MB），setItem 抛错被吞掉后缓存永远
// 写不进去，页面每次打开都要冷加载并停在「正在读取…」。gzip + base64 后体积降一个
// 数量级，配额墙消失；老版本写入的未压缩条目仍可读，作为迁移兜底。
import { cacheKey, clearLocalCache, readLocalCache, writeLocalCache } from "./localCache";

const GZIP_KEY_PREFIX = "aniplayer:v2:cataloggz:";
const DEFAULT_MAX_PACKED_CHARS = 3_000_000;
// Compression can finish out of order or after logout cleared an account.
const pendingWrites = new Map<string, symbol>();

export interface CatalogCacheEntry<T> {
  value: T;
  storedAt: number;
}

export interface GzipCodec {
  compress(bytes: Uint8Array): Promise<Uint8Array>;
  decompress(bytes: Uint8Array): Promise<Uint8Array>;
}

export interface CatalogCacheOptions {
  codec?: GzipCodec | null;
  maxAgeMs?: number;
  maxBytes?: number;
  signal?: AbortSignal;
}

function nativeCodec(): GzipCodec | null {
  const scope = globalThis as {
    CompressionStream?: new (format: string) => unknown;
    DecompressionStream?: new (format: string) => unknown;
  };
  if (typeof scope.CompressionStream !== "function" || typeof scope.DecompressionStream !== "function") return null;
  const CompressionStreamCtor = scope.CompressionStream;
  const DecompressionStreamCtor = scope.DecompressionStream;
  return {
    async compress(bytes) {
      const stream = new Blob([bytes as BlobPart]).stream().pipeThrough(new CompressionStreamCtor("gzip") as TransformStream);
      return new Uint8Array(await new Response(stream).arrayBuffer());
    },
    async decompress(bytes) {
      const stream = new Blob([bytes as BlobPart]).stream().pipeThrough(new DecompressionStreamCtor("gzip") as TransformStream);
      return new Uint8Array(await new Response(stream).arrayBuffer());
    },
  };
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunkSize = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize));
  }
  return btoa(binary);
}

function base64ToBytes(value: string): Uint8Array {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export async function saveCatalogCache<T>(userId: string, value: T, options: CatalogCacheOptions = {}): Promise<boolean> {
  if (options.signal?.aborted) return false;
  const write = Symbol();
  pendingWrites.set(userId, write);
  const store = storage();
  if (!store) return false;
  const codec = options.codec === undefined ? nativeCodec() : options.codec;
  if (!codec) {
    // 老浏览器不支持 CompressionStream：退回 v1 未压缩写入（超限同样放弃）。
    const saved = writeLocalCache("catalog", userId, value, { maxBytes: options.maxBytes });
    if (saved) {
      try { store.removeItem(`${GZIP_KEY_PREFIX}${userId}`); } catch { /* storage is optional */ }
    }
    return saved;
  }
  try {
    const bytes = new TextEncoder().encode(JSON.stringify({ storedAt: Date.now(), value }));
    const packed = bytesToBase64(await codec.compress(bytes));
    if (options.signal?.aborted || pendingWrites.get(userId) !== write) return false;
    if (packed.length > (options.maxBytes ?? DEFAULT_MAX_PACKED_CHARS)) return false;
    store.setItem(`${GZIP_KEY_PREFIX}${userId}`, packed);
    // 同一份目录不再保留 v1 未压缩副本，避免双份占配额。
    store.removeItem(cacheKey("catalog", userId));
    return true;
  } catch {
    return false;
  }
}

export async function loadCatalogCache<T>(userId: string, options: CatalogCacheOptions = {}): Promise<CatalogCacheEntry<T> | null> {
  const store = storage();
  if (!store) return null;
  const codec = options.codec === undefined ? nativeCodec() : options.codec;
  let packed: string | null;
  try {
    packed = store.getItem(`${GZIP_KEY_PREFIX}${userId}`);
  } catch {
    return null;
  }
  if (packed !== null) {
    if (!codec || packed.length > (options.maxBytes ?? DEFAULT_MAX_PACKED_CHARS)) return null;
    try {
      const parsed = JSON.parse(new TextDecoder().decode(await codec.decompress(base64ToBytes(packed)))) as Partial<CatalogCacheEntry<T>> | null;
      if (typeof parsed?.storedAt !== "number" || !Number.isFinite(parsed.storedAt) || parsed.value === undefined) return null;
      if (options.maxAgeMs !== undefined && Date.now() - parsed.storedAt > options.maxAgeMs) return null;
      return { value: parsed.value as T, storedAt: parsed.storedAt };
    } catch {
      try {
        if (store.getItem(`${GZIP_KEY_PREFIX}${userId}`) === packed) store.removeItem(`${GZIP_KEY_PREFIX}${userId}`);
      } catch {
        // 存储不可用时忽略
      }
      return null;
    }
  }
  // v1 未压缩旧条目兜底（老版本写入的数据），命中后由下次 save 迁移到 v2。
  return readLocalCache<T>("catalog", userId, { maxAgeMs: options.maxAgeMs, maxBytes: options.maxBytes });
}

export function clearCatalogCache(userId: string): void {
  pendingWrites.delete(userId);
  try {
    window.localStorage.removeItem(`${GZIP_KEY_PREFIX}${userId}`);
  } catch {
    return;
  }
  clearLocalCache("catalog", userId);
}
