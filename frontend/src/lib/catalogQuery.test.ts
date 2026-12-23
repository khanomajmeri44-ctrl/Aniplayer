import { gunzipSync, gzipSync } from "node:zlib";
import { createServer } from "node:http";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CatalogPayload } from "../types";
import { catalogQueryOptions, catalogQueryKey, hydrateCatalogQuery, hydrateWatchProgressQuery, invalidateEpisodeMedia, markEpisodesReplacing, pollCatalogUntilFresh, watchProgressQueryKey, watchProgressQueryOptions } from "./catalogQuery";
import { loadCatalogCache, saveCatalogCache, type GzipCodec } from "./catalogCache";
import { cacheKey } from "./localCache";

class MemoryStorage {
  map = new Map<string, string>();
  getItem(key: string) { return this.map.get(key) ?? null; }
  setItem(key: string, value: string) { this.map.set(key, value); }
  removeItem(key: string) { this.map.delete(key); }
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}
const codec: GzipCodec = {
  compress: (bytes) => Promise.resolve(new Uint8Array(gzipSync(bytes))),
  decompress: (bytes) => Promise.resolve(new Uint8Array(gunzipSync(bytes))),
};
const catalog = (title: string): CatalogPayload => ({ ok: true, items: [{ id: 1, title, status: "ok", episode_statuses: [] }] });
const response = (data: unknown) => new Response(JSON.stringify(data), { headers: { "Content-Type": "application/json" } });
let storage: MemoryStorage;
let client: QueryClient;
const cleanups: Array<() => void> = [];
beforeEach(() => {
  storage = new MemoryStorage();
  vi.stubGlobal("window", { localStorage: storage });
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
});
afterEach(() => { cleanups.splice(0).forEach((stop) => stop()); client.clear(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function observe(userId = "account-a", enabled = true) {
  const observer = new QueryObserver(client, { ...catalogQueryOptions(userId), enabled });
  cleanups.push(observer.subscribe(() => {}));
  return observer;
}
async function delayedHydration(userId = "account-a") {
  await saveCatalogCache(userId, catalog("disk"), { codec });
  const disk = deferred<Uint8Array>();
  const packed = storage.getItem(`aniplayer:v2:cataloggz:${userId}`)!;
  const bytes = new Uint8Array(gunzipSync(Buffer.from(packed, "base64")));
  const controller = new AbortController();
  const hydration = hydrateCatalogQuery(client, userId, controller.signal, { codec: { ...codec, decompress: () => disk.promise } });
  return { finish: () => disk.resolve(bytes), hydration, controller, storedAt: JSON.parse(new TextDecoder().decode(bytes)).storedAt as number };
}

describe("catalog loading races", () => {  it("starts the request while disk hydration is still waiting", async () => {
    const network = deferred<Response>();
    const requests: string[] = [];
    vi.stubGlobal("fetch", (url: string) => { requests.push(url); return network.promise; });
    const observer = observe();
    const disk = await delayedHydration();
    expect(requests).toEqual(["/api/v1/catalog"]);
    expect(observer.getCurrentResult().isFetching).toBe(true);
    network.resolve(response(catalog("network")));
    await vi.waitFor(() => expect(observer.getCurrentResult().data?.items[0].title).toBe("network"));
    disk.finish();
    await disk.hydration;
    expect(observer.getCurrentResult().data?.items[0].title).toBe("network");
  });

  it("shows disk data with its original freshness while a slower request continues", async () => {
    const network = deferred<Response>();
    vi.stubGlobal("fetch", () => network.promise);
    const observer = observe();
    const disk = await delayedHydration();
    disk.finish();
    await disk.hydration;
    expect(observer.getCurrentResult().data?.items[0].title).toBe("disk");
    expect(observer.getCurrentResult().dataUpdatedAt).toBe(disk.storedAt);
    expect(observer.getCurrentResult().isFetching).toBe(true);
    expect(observer.getCurrentResult().isPending).toBe(false);
    network.resolve(response(catalog("network")));
    await vi.waitFor(() => expect(observer.getCurrentResult().data?.items[0].title).toBe("network"));
  });

  it("shows late disk data after a network failure without hiding that failure", async () => {
    const network = deferred<Response>();
    vi.stubGlobal("fetch", () => network.promise);
    const observer = observe();
    const disk = await delayedHydration();
    network.reject(new Error("offline"));
    await vi.waitFor(() => expect(observer.getCurrentResult().status).toBe("error"));
    const failed = client.getQueryState(catalogQueryKey("account-a"))!;
    disk.finish();
    await disk.hydration;
    expect(observer.getCurrentResult().data?.items[0].title).toBe("disk");
    expect(observer.getCurrentResult().error?.message).toBe("offline");
    expect(client.getQueryState(catalogQueryKey("account-a"))).toMatchObject({ status: "error", fetchStatus: "idle", fetchFailureCount: failed.fetchFailureCount, errorUpdatedAt: failed.errorUpdatedAt });
  });

  it("preserves a pending retry and lets its response replace disk data", async () => {
    const retry = deferred<Response>();
    let attempts = 0;
    vi.stubGlobal("fetch", () => ++attempts === 1 ? Promise.reject(new Error("temporary")) : retry.promise);
    const observer = new QueryObserver(client, { ...catalogQueryOptions("account-a"), retry: 1, retryDelay: 1 });
    cleanups.push(observer.subscribe(() => {}));
    const disk = await delayedHydration();
    await vi.waitFor(() => expect(attempts).toBe(2));
    disk.finish();
    await disk.hydration;
    expect(observer.getCurrentResult()).toMatchObject({ isFetching: true, failureCount: 1, failureReason: { message: "temporary" } });
    retry.resolve(response(catalog("retry")));
    await vi.waitFor(() => expect(observer.getCurrentResult().data?.items[0].title).toBe("retry"));
  });

  it("keeps warm route data and avoids another fresh request", async () => {
    client.setQueryData(catalogQueryKey("account-a"), catalog("warm"));
    const observer = observe();
    const disk = await delayedHydration();
    disk.finish();
    await disk.hydration;
    expect(observer.getCurrentResult()).toMatchObject({ data: catalog("warm"), isFetching: false });
  });

  it("discards hydration when the route or account has changed", async () => {
    observe("account-a", false);
    const disk = await delayedHydration();
    disk.controller.abort();
    observe("account-b", false);
    disk.finish();
    await disk.hydration;
    expect(client.getQueryData(catalogQueryKey("account-b"))).toBeUndefined();
    expect(client.getQueryData(catalogQueryKey("account-a"))).toBeUndefined();
  });

  it("cannot recreate an account query after logout cleared the client", async () => {
    observe("account-a", false);
    const disk = await delayedHydration();
    client.clear();
    disk.finish();
    await disk.hydration;
    expect(client.getQueryData(catalogQueryKey("account-a"))).toBeUndefined();
  });

  it("ignores a corrupt catalog shape while the request can still finish", async () => {
    storage.setItem(cacheKey("catalog", "account-a"), JSON.stringify({ storedAt: Date.now(), value: { ok: true, items: null } }));
    const network = deferred<Response>();
    vi.stubGlobal("fetch", () => network.promise);
    const observer = observe();
    await hydrateCatalogQuery(client, "account-a", new AbortController().signal, { codec: null });
    expect(observer.getCurrentResult().data).toBeUndefined();
    network.resolve(response(catalog("valid")));
    await vi.waitFor(() => expect(observer.getCurrentResult().data?.items[0].title).toBe("valid"));
  });

  it("does not persist a request canceled before its response", async () => {
    const network = deferred<Response>();
    vi.stubGlobal("fetch", () => network.promise);
    observe();
    await client.cancelQueries({ queryKey: catalogQueryKey("account-a") });
    network.resolve(response(catalog("canceled")));
    await new Promise((done) => setTimeout(done, 0));
    expect(await loadCatalogCache("account-a", { codec })).toBeNull();
  });
});

describe("watch progress loading", () => {
  it("reads disk only when a scoped query is first created and retains storedAt", () => {
    const progress = { ok: true, items: {} };
    storage.setItem(cacheKey("watch-progress", "account-a"), JSON.stringify({ storedAt: 1000, value: progress }));
    const reads = vi.spyOn(storage, "getItem");
    const options = watchProgressQueryOptions("account-a", { maxAgeMs: Infinity });
    const first = new QueryObserver(client, { ...options, enabled: false });
    const second = new QueryObserver(client, { ...watchProgressQueryOptions("account-a"), enabled: false });
    expect(first.getCurrentResult()).toMatchObject({ data: progress, dataUpdatedAt: 1000 });
    expect(second.getCurrentResult().data).toEqual(progress);
    expect(reads).toHaveBeenCalledTimes(1);
    const anotherAccount = new QueryObserver(client, { ...watchProgressQueryOptions("account-b"), enabled: false });
    expect(anotherAccount.getCurrentResult().data).toBeUndefined();
  });

  it("persists progress fetched on the detail route too", async () => {
    const progress = { ok: true, items: { "1:2:0": { bangumi_id: 1, episode: 2, file: 0, position: 90, duration: 1400, updated_at: 100 } } };
    vi.stubGlobal("fetch", () => Promise.resolve(response(progress)));
    await client.fetchQuery(watchProgressQueryOptions("account-a"));
    expect(JSON.parse(storage.getItem(cacheKey("watch-progress", "account-a"))!).value).toEqual(progress);
    expect(storage.getItem(cacheKey("watch-progress", "account-b"))).toBeNull();
  });
});


it("closes the real HTTP request when navigation cancels the catalog query", async () => {
  const nativeFetch = globalThis.fetch;
  const received = deferred<void>();
  let closed = false;
  const server = createServer((request) => {
    request.on("close", () => { closed = true; });
    received.resolve();
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("missing test server address");
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => nativeFetch(`http://127.0.0.1:${address.port}${url}`, init));
    const pending = client.fetchQuery(catalogQueryOptions("account-a")).catch(() => undefined);
    await received.promise;
    await client.cancelQueries({ queryKey: catalogQueryKey("account-a") });
    await pending;
    await vi.waitFor(() => expect(closed).toBe(true), { timeout: 1000, interval: 10 });
    expect(client.getQueryData(catalogQueryKey("account-a"))).toBeUndefined();
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
});


describe("deferred player disk cache", () => {
  it("does not read or decompress the catalog until the player opens the data gate", async () => {
    await saveCatalogCache("account-a", catalog("disk"), { codec });
    const observer = observe("account-a", false);
    const reads = vi.spyOn(storage, "getItem");
    const decompress = vi.fn((bytes: Uint8Array) => codec.decompress(bytes));
    const signal = new AbortController().signal;
    await hydrateCatalogQuery(client, "account-a", signal, { codec: { ...codec, decompress }, deferCache: true });
    expect(reads).not.toHaveBeenCalled();
    expect(decompress).not.toHaveBeenCalled();
    expect(observer.getCurrentResult().data).toBeUndefined();
    await hydrateCatalogQuery(client, "account-a", signal, { codec: { ...codec, decompress }, deferCache: false });
    expect(decompress).toHaveBeenCalledTimes(1);
    expect(observer.getCurrentResult().data?.items[0].title).toBe("disk");
  });

  it("retains warm memory immediately and does not parse full progress while deferred", () => {
    const payload = { ok: true, items: {} };
    storage.setItem(cacheKey("watch-progress", "account-a"), JSON.stringify({ storedAt: Date.now(), value: payload }));
    const reads = vi.spyOn(storage, "getItem");
    const cold = new QueryObserver(client, { ...watchProgressQueryOptions("account-a", { deferCache: true }), enabled: false });
    expect(reads).not.toHaveBeenCalled();
    expect(cold.getCurrentResult().data).toBeUndefined();
    client.setQueryData(watchProgressQueryKey("account-b"), payload);
    const warm = new QueryObserver(client, { ...watchProgressQueryOptions("account-b", { deferCache: true }), enabled: false });
    expect(warm.getCurrentResult().data).toEqual(payload);
    expect(reads).not.toHaveBeenCalled();
  });

  it("hydrates a previously deferred progress query after enabling and preserves cache age and in-flight network", async () => {
    const payload = { ok: true, items: {} };
    const storedAt = Date.now() - 60_000;
    storage.setItem(cacheKey("watch-progress", "account-a"), JSON.stringify({ storedAt, value: payload }));
    const reads = vi.spyOn(storage, "getItem");
    const observer = new QueryObserver(client, { ...watchProgressQueryOptions("account-a", { deferCache: true }), enabled: false });
    cleanups.push(observer.subscribe(() => {}));
    expect(reads).not.toHaveBeenCalled();
    const network = deferred<Response>();
    vi.stubGlobal("fetch", () => network.promise);
    observer.setOptions({ ...watchProgressQueryOptions("account-a", { deferCache: false }), enabled: true });
    await hydrateWatchProgressQuery(client, "account-a", new AbortController().signal);
    expect(observer.getCurrentResult()).toMatchObject({ data: payload, dataUpdatedAt: storedAt, isFetching: true });
    const next = { ok: true, items: { "1:2:0": { bangumi_id: 1, episode: 2, file: 0, position: 90, duration: 1400, updated_at: 100 } } };
    network.resolve(response(next));
    await vi.waitFor(() => expect(observer.getCurrentResult().data).toEqual(next));
  });

  it("does not clear a progress failure when deferred disk data is later exposed", async () => {
    const payload = { ok: true, items: {} };
    const storedAt = Date.now() - 60_000;
    storage.setItem(cacheKey("watch-progress", "account-a"), JSON.stringify({ storedAt, value: payload }));
    vi.stubGlobal("fetch", () => Promise.reject(new Error("offline")));
    const observer = new QueryObserver(client, { ...watchProgressQueryOptions("account-a", { deferCache: true }, client), enabled: true });
    cleanups.push(observer.subscribe(() => {}));
    await vi.waitFor(() => expect(observer.getCurrentResult().status).toBe("error"));
    const failed = client.getQueryState(watchProgressQueryKey("account-a"))!;
    observer.setOptions({ ...watchProgressQueryOptions("account-a", { deferCache: false }, client), enabled: false });
    expect(observer.getCurrentResult()).toMatchObject({ status: "error", error: { message: "offline" } });
    await hydrateWatchProgressQuery(client, "account-a", new AbortController().signal);
    expect(observer.getCurrentResult()).toMatchObject({ data: payload, dataUpdatedAt: storedAt, error: { message: "offline" } });
    expect(client.getQueryState(watchProgressQueryKey("account-a"))).toMatchObject({ status: "error", fetchStatus: "idle", fetchFailureCount: failed.fetchFailureCount, errorUpdatedAt: failed.errorUpdatedAt });
  });

  it("keeps account data absent if a deferred progress hydration was canceled or logout removed its query", async () => {
    storage.setItem(cacheKey("watch-progress", "account-a"), JSON.stringify({ storedAt: Date.now(), value: { ok: true, items: {} } }));
    const observer = new QueryObserver(client, { ...watchProgressQueryOptions("account-a", { deferCache: true }), enabled: false });
    cleanups.push(observer.subscribe(() => {}));
    const reads = vi.spyOn(storage, "getItem");
    const controller = new AbortController();
    controller.abort();
    await hydrateWatchProgressQuery(client, "account-a", controller.signal);
    client.clear();
    await hydrateWatchProgressQuery(client, "account-a", new AbortController().signal);
    expect(reads).not.toHaveBeenCalled();
    expect(client.getQueryData(watchProgressQueryKey("account-a"))).toBeUndefined();
  });
});

describe("pollCatalogUntilFresh", () => {
  const catalogWithAge = (ageSeconds: number): CatalogPayload => ({ ...catalog("fresh"), cache_age_seconds: ageSeconds });

  it("waits until a snapshot published after the action, then invalidates once", async () => {
    // 600s 旧快照 ×2 后出现刚发布(age 0)的新快照。
    const ages = [600, 600, 0];
    const fetchMock = vi.fn(() => response(catalogWithAge(ages.shift() ?? 0)));
    vi.stubGlobal("fetch", fetchMock);
    const fresh = await pollCatalogUntilFresh(client, "account-a", { intervalMs: 1, maxPolls: 5, initialDelayMs: 1 });
    expect(fresh).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    // 失效让挂载中的 catalogQuery 立即用新快照重取, 交回常规 60s 轮询。
    expect(client.getQueryState(catalogQueryKey("account-a"))?.isInvalidated).toBe(true);
  });

  it("does not accept a snapshot published shortly before the action started", async () => {
    // 动作前 42s 发布的旧快照虽然绝对年龄 <90s, 也不得第一轮秒过。
    const fetchMock = vi.fn(() => response(catalogWithAge(42)));
    vi.stubGlobal("fetch", fetchMock);
    const fresh = await pollCatalogUntilFresh(client, "account-a", { intervalMs: 1, maxPolls: 3, initialDelayMs: 1 });
    expect(fresh).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(client.getQueryState(catalogQueryKey("account-a"))?.isInvalidated).toBe(true);
  });

  it("gives up after maxPolls on a stale backend but still invalidates for the regular poller", async () => {
    const fetchMock = vi.fn(() => response(catalogWithAge(900)));
    vi.stubGlobal("fetch", fetchMock);
    const fresh = await pollCatalogUntilFresh(client, "account-a", { intervalMs: 1, maxPolls: 3, initialDelayMs: 1 });
    expect(fresh).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(client.getQueryState(catalogQueryKey("account-a"))?.isInvalidated).toBe(true);
  });
});

it("optimistically marks replaced episodes as downloading without touching complete rows", () => {
  const payload: CatalogPayload = {
    ok: true,
    items: [
      {
        id: 1,
        title: "Show",
        status: "ok",
        episode_statuses: [
          { episode: 5, status: "missing", tooltip: "旧快照" },
          { episode: 6, status: "complete", tooltip: "已落盘" },
        ],
      },
      { id: 2, title: "Other", status: "ok", episode_statuses: [{ episode: 5, status: "missing" }] },
    ],
  };
  client.setQueryData(catalogQueryKey("account-a"), payload);

  markEpisodesReplacing(client, "account-a", 1, [5, 6]);

  const updated = client.getQueryData<CatalogPayload>(catalogQueryKey("account-a"));
  const [item, other] = updated!.items;
  expect(item.episode_statuses[0]).toMatchObject({
    status: "downloading",
    replacement_pending: true,
    progress: { ratio: 0, percent: 0 },
  });
  expect(item.episode_statuses[0].tooltip).toContain("换源已提交");
  // 已完成集不因换源代码被降级; 其他番剧也不受影响。
  expect(item.episode_statuses[1]).toMatchObject({ status: "complete", tooltip: "已落盘" });
  expect(other).toEqual(payload.items[1]);
});

it("invalidates the replaced item's episode media cache", () => {
  const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue(undefined);
  invalidateEpisodeMedia(client, "account-a", 77);
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["episode-media", "account-a", 77] });
});
