import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { cacheKey, clearLocalCache, readLocalCache, writeLocalCache } from "./localCache";

class MemoryStorage {
  private map = new Map<string, string>();
  getItem(key: string): string | null { return this.map.get(key) ?? null; }
  setItem(key: string, value: string): void { this.map.set(key, String(value)); }
  removeItem(key: string): void { this.map.delete(key); }
  key(index: number): string | null { return Array.from(this.map.keys())[index] ?? null; }
  get length(): number { return this.map.size; }
}

let storage: MemoryStorage;

beforeEach(() => {
  storage = new MemoryStorage();
  (globalThis as { window?: unknown }).window = { localStorage: storage };
});

afterEach(() => {
  delete (globalThis as { window?: unknown }).window;
});

describe("localCache", () => {
  it("round-trips a payload and records the storage time", () => {
    expect(writeLocalCache("catalog", "user-1", { items: [1, 2, 3] })).toBe(true);
    const entry = readLocalCache<{ items: number[] }>("catalog", "user-1");
    expect(entry?.value).toEqual({ items: [1, 2, 3] });
    expect(entry?.storedAt).toBeGreaterThan(0);
  });

  it("returns null past the max age", () => {
    writeLocalCache("catalog", "user-1", { stale: true });
    expect(readLocalCache("catalog", "user-1", { maxAgeMs: -1 })).toBeNull();
    expect(readLocalCache("catalog", "user-1", { maxAgeMs: 60_000 })).not.toBeNull();
  });

  it("refuses to store or serve oversized payloads", () => {
    const huge = "x".repeat(5000);
    expect(writeLocalCache("catalog", "user-1", { huge }, { maxBytes: 1000 })).toBe(false);
    storage.setItem(cacheKey("catalog", "user-2"), JSON.stringify({ storedAt: Date.now(), value: huge }));
    expect(readLocalCache("catalog", "user-2", { maxBytes: 1000 })).toBeNull();
  });

  it("survives corrupt payloads and a missing storage backend", () => {
    storage.setItem(cacheKey("catalog", "user-1"), "{not json");
    expect(readLocalCache("catalog", "user-1")).toBeNull();
    delete (globalThis as { window?: unknown }).window;
    expect(readLocalCache("catalog", "user-1")).toBeNull();
    expect(writeLocalCache("catalog", "user-1", { any: true })).toBe(false);
    expect(() => clearLocalCache("catalog")).not.toThrow();
  });

  it("clears one key or a whole namespace without touching other namespaces", () => {
    writeLocalCache("catalog", "user-1", { a: 1 });
    writeLocalCache("catalog", "user-2", { b: 2 });
    writeLocalCache("watch-progress", "user-1", { c: 3 });
    clearLocalCache("catalog", "user-1");
    expect(readLocalCache("catalog", "user-1")).toBeNull();
    expect(readLocalCache("catalog", "user-2")).not.toBeNull();
    expect(readLocalCache("watch-progress", "user-1")).not.toBeNull();
    clearLocalCache("catalog");
    expect(readLocalCache("catalog", "user-2")).toBeNull();
    expect(readLocalCache("watch-progress", "user-1")).not.toBeNull();
  });
});
