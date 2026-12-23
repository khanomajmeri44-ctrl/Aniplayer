import { gunzipSync, gzipSync } from "node:zlib";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { cacheKey, writeLocalCache } from "./localCache";
import { clearCatalogCache, loadCatalogCache, saveCatalogCache, type GzipCodec } from "./catalogCache";

class MemoryStorage {
  private map = new Map<string, string>();
  getItem(key: string): string | null { return this.map.get(key) ?? null; }
  setItem(key: string, value: string): void { this.map.set(key, String(value)); }
  removeItem(key: string): void { this.map.delete(key); }
  key(index: number): string | null { return Array.from(this.map.keys())[index] ?? null; }
  get length(): number { return this.map.size; }
}

const nodeGzip: GzipCodec = {
  compress: (bytes) => Promise.resolve(new Uint8Array(gzipSync(Buffer.from(bytes)))),
  decompress: (bytes) => Promise.resolve(new Uint8Array(gunzipSync(Buffer.from(bytes)))),
};

let storage: MemoryStorage;

beforeEach(() => {
  storage = new MemoryStorage();
  (globalThis as { window?: unknown }).window = { localStorage: storage };
});

afterEach(() => {
  delete (globalThis as { window?: unknown }).window;
});

describe("catalogCache", () => {
  it("round-trips a payload through gzip and drops the v1 raw copy", async () => {
    writeLocalCache("catalog", "user-1", { stale: true });
    expect(await saveCatalogCache("user-1", { items: [1, 2, 3] }, { codec: nodeGzip })).toBe(true);
    expect(storage.getItem("aniplayer:v2:cataloggz:user-1")).not.toBeNull();
    expect(storage.getItem(cacheKey("catalog", "user-1"))).toBeNull();
    const entry = await loadCatalogCache<{ items: number[] }>("user-1", { codec: nodeGzip });
    expect(entry?.value).toEqual({ items: [1, 2, 3] });
    expect(entry?.storedAt).toBeGreaterThan(0);
  });

  it("returns null past the max age", async () => {
    await saveCatalogCache("user-1", { items: [] }, { codec: nodeGzip });
    expect(await loadCatalogCache("user-1", { codec: nodeGzip, maxAgeMs: -1 })).toBeNull();
    expect(await loadCatalogCache("user-1", { codec: nodeGzip, maxAgeMs: 60_000 })).not.toBeNull();
  });

  it("survives corrupt payloads by discarding the entry", async () => {
    await saveCatalogCache("user-1", { a: 1 }, { codec: nodeGzip });
    storage.setItem("aniplayer:v2:cataloggz:user-1", "not-base64!!");
    expect(await loadCatalogCache("user-1", { codec: nodeGzip })).toBeNull();
    expect(storage.getItem("aniplayer:v2:cataloggz:user-1")).toBeNull();
  });

  it("falls back to the v1 raw entry and migrates it on the next save", async () => {
    writeLocalCache("catalog", "user-1", { legacy: true });
    expect(await loadCatalogCache<{ legacy: boolean }>("user-1", { codec: nodeGzip })).not.toBeNull();
    await saveCatalogCache("user-1", { migrated: true }, { codec: nodeGzip });
    expect(storage.getItem(cacheKey("catalog", "user-1"))).toBeNull();
    const entry = await loadCatalogCache<{ migrated: boolean }>("user-1", { codec: nodeGzip });
    expect(entry?.value).toEqual({ migrated: true });
  });

  it("degrades to the v1 raw write when no gzip codec exists", async () => {
    expect(await saveCatalogCache("user-1", { raw: true }, { codec: null })).toBe(true);
    expect(storage.getItem("aniplayer:v2:cataloggz:user-1")).toBeNull();
    const entry = await loadCatalogCache<{ raw: boolean }>("user-1", { codec: null });
    expect(entry?.value).toEqual({ raw: true });
    expect(await loadCatalogCache("user-1", { codec: null })).not.toBeNull();
  });

  it("cannot read a v2 entry without a codec", async () => {
    await saveCatalogCache("user-1", { a: 1 }, { codec: nodeGzip });
    expect(await loadCatalogCache("user-1", { codec: null })).toBeNull();
  });

  it("refuses oversized packed payloads and storage failures", async () => {
    expect(await saveCatalogCache("user-1", { big: "x".repeat(4096) }, { codec: nodeGzip, maxBytes: 32 })).toBe(false);
    storage.setItem = () => {
      throw new Error("quota exceeded");
    };
    expect(await saveCatalogCache("user-1", { a: 1 }, { codec: nodeGzip })).toBe(false);
  });

  it("clears both the compressed and raw entries", async () => {
    writeLocalCache("catalog", "user-1", { raw: true });
    await saveCatalogCache("user-1", { packed: true }, { codec: nodeGzip });
    clearCatalogCache("user-1");
    expect(storage.getItem("aniplayer:v2:cataloggz:user-1")).toBeNull();
    expect(storage.getItem(cacheKey("catalog", "user-1"))).toBeNull();
    expect(await loadCatalogCache("user-1", { codec: nodeGzip })).toBeNull();
  });

  it("is a no-op without a storage backend", async () => {
    delete (globalThis as { window?: unknown }).window;
    expect(await saveCatalogCache("user-1", { a: 1 }, { codec: nodeGzip })).toBe(false);
    expect(await loadCatalogCache("user-1", { codec: nodeGzip })).toBeNull();
    expect(() => clearCatalogCache("user-1")).not.toThrow();
  });
});


describe("catalog cache concurrency", () => {
  it("treats a blocked storage read as a cache miss", async () => {
    storage.getItem = () => { throw new Error("storage blocked"); };
    await expect(loadCatalogCache("user-1", { codec: nodeGzip })).resolves.toBeNull();
  });

  it("keeps the newer catalog when older compression finishes last", async () => {
    let finishOld!: (bytes: Uint8Array) => void;
    const oldWrite = saveCatalogCache("user-1", { title: "old" }, { codec: {
      ...nodeGzip,
      compress: (bytes) => new Promise((resolve) => { finishOld = () => resolve(new Uint8Array(gzipSync(Buffer.from(bytes)))); }),
    } });
    await saveCatalogCache("user-1", { title: "new" }, { codec: nodeGzip });
    finishOld(new Uint8Array());
    await oldWrite;
    expect((await loadCatalogCache<{ title: string }>("user-1", { codec: nodeGzip }))?.value.title).toBe("new");
  });

  it("does not recreate a logged-out account cache when compression finishes", async () => {
    let finish!: (bytes: Uint8Array) => void;
    const write = saveCatalogCache("user-1", { title: "private" }, { codec: {
      ...nodeGzip,
      compress: (bytes) => new Promise((resolve) => { finish = () => resolve(new Uint8Array(gzipSync(Buffer.from(bytes)))); }),
    } });
    clearCatalogCache("user-1");
    finish(new Uint8Array());
    await write;
    expect(await loadCatalogCache("user-1", { codec: nodeGzip })).toBeNull();
  });

  it("abandons a compression write after its request is canceled", async () => {
    const controller = new AbortController();
    let finish!: (bytes: Uint8Array) => void;
    const write = saveCatalogCache("user-1", { title: "canceled" }, { signal: controller.signal, codec: {
      ...nodeGzip,
      compress: (bytes) => new Promise((resolve) => { finish = () => resolve(new Uint8Array(gzipSync(Buffer.from(bytes)))); }),
    } });
    controller.abort();
    finish(new Uint8Array());
    await write;
    expect(await loadCatalogCache("user-1", { codec: nodeGzip })).toBeNull();
  });
});


it("does not delete a newly saved catalog when an older corrupt decode fails", async () => {
  storage.setItem("aniplayer:v2:cataloggz:user-1", "AAAA");
  let fail!: (error: Error) => void;
  const oldRead = loadCatalogCache("user-1", { codec: { ...nodeGzip, decompress: () => new Promise((_, reject) => { fail = reject; }) } });
  await saveCatalogCache("user-1", { title: "new" }, { codec: nodeGzip });
  fail(new Error("old entry is corrupt"));
  await oldRead;
  expect((await loadCatalogCache<{ title: string }>("user-1", { codec: nodeGzip }))?.value.title).toBe("new");
});

it("does not retain an older gzip entry after a successful raw fallback save", async () => {
  await saveCatalogCache("user-1", { title: "old" }, { codec: nodeGzip });
  await saveCatalogCache("user-1", { title: "new" }, { codec: null });
  expect((await loadCatalogCache<{ title: string }>("user-1", { codec: nodeGzip }))?.value.title).toBe("new");
});
