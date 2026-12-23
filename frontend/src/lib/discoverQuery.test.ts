import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearDiscoveryCache, discoveryQueryOptions } from "./discoverQuery";

let data: Map<string, string>;
let client: QueryClient;
beforeEach(() => {
  data = new Map();
  vi.stubGlobal("window", { localStorage: {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => data.set(key, value),
    removeItem: (key: string) => data.delete(key),
    key: (index: number) => Array.from(data.keys())[index] ?? null,
    get length() { return data.size; },
  } });
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
});
afterEach(() => { client.clear(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
const payload = { ok: true, items: [{ id: 42, title: "cached discovery", rating_state: "ready", bangumi: { score: 8, total: 12 } }] };

describe("discovery listing cache", () => {
  it("restores the last listing after a reload and preserves its age", async () => {
    vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(payload), { headers: { "Content-Type": "application/json" } })));
    await client.fetchQuery(discoveryQueryOptions("a", "calendar", "Sun"));
    expect(data.size).toBe(1);
    const storedAt = JSON.parse(Array.from(data.values())[0]).storedAt;
    client.clear();
    const observer = new QueryObserver(client, { ...discoveryQueryOptions("a", "calendar", "Sun"), enabled: false });
    expect(observer.getCurrentResult()).toMatchObject({ data: payload, dataUpdatedAt: storedAt, isLoading: false });
  });

  it("keeps search, weekday and account listings separate and clears only the signed-out account", async () => {
    vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(payload), { headers: { "Content-Type": "application/json" } })));
    await client.fetchQuery(discoveryQueryOptions("a", "calendar", "Sun"));
    await client.fetchQuery(discoveryQueryOptions("b", "search", "Sun"));
    client.clear();
    const missing = new QueryObserver(client, { ...discoveryQueryOptions("b", "calendar", "Sun"), enabled: false });
    expect(missing.getCurrentResult().data).toBeUndefined();
    clearDiscoveryCache("a");
    client.clear();
    const cleared = new QueryObserver(client, { ...discoveryQueryOptions("a", "calendar", "Sun"), enabled: false });
    const kept = new QueryObserver(client, { ...discoveryQueryOptions("b", "search", "Sun"), enabled: false });
    expect(cleared.getCurrentResult().data).toBeUndefined();
    expect(kept.getCurrentResult().data).toEqual(payload);
  });

  it("does not persist data from a canceled account request", async () => {
    let finish!: (response: Response) => void;
    vi.stubGlobal("fetch", () => new Promise<Response>((resolve) => { finish = resolve; }));
    const query = client.fetchQuery(discoveryQueryOptions("a", "search", "old")).catch(() => undefined);
    await client.cancelQueries();
    finish(new Response(JSON.stringify(payload), { headers: { "Content-Type": "application/json" } }));
    await query;
    await new Promise((done) => setTimeout(done, 0));
    expect(data.size).toBe(0);
  });
});
