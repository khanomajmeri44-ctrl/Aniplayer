// @vitest-environment happy-dom
import { act, createElement, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { allPendingProgress, queuePendingProgress } from "../../lib/offlineProgress";
import { useOfflineProgressFlush } from "./useOfflineProgressFlush";

let root: Root;
let host: HTMLDivElement;
let puts: Array<Record<string, unknown>>;
let flushRef: (() => Promise<void>) | null;

const json = (value: unknown) => new Response(JSON.stringify(value), { status: 200, headers: { "content-type": "application/json" } });
const seed = () => queuePendingProgress({ accountId: "u1", bangumiId: 77, episode: 3, file: 1, position: 42, duration: 1400, revision: 1_234 });
const wait = async () => { await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); }); };

function Probe({ accountId }: { accountId: string }) {
  const flush = useOfflineProgressFlush(accountId);
  useEffect(() => { flushRef = flush; }, [flush]);
  return null;
}

beforeEach(() => {
  localStorage.clear();
  puts = [];
  flushRef = null;
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("fetch", vi.fn((input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.startsWith("/api/v1/watch-progress/item")) return Promise.resolve(json({ item: null }));
    if (url === "/api/v1/watch-progress" && init?.method === "PUT" && typeof init.body === "string") {
      puts.push(JSON.parse(init.body));
      return Promise.resolve(json({ ok: true, item: {} }));
    }
    return Promise.resolve(json({ ok: true }));
  }));
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => { root.unmount(); await Promise.resolve(); });
  host.remove();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("flushes the pending queue when the player page loads", async () => {
  seed();
  await act(async () => { root.render(createElement(Probe, { accountId: "u1" })); await Promise.resolve(); });
  await wait();
  expect(puts).toHaveLength(1);
  expect(puts[0]).toMatchObject({ bangumi_id: 77, episode: 3, file: 1, position: 42, revision: 1_234 });
  expect(allPendingProgress("u1")).toHaveLength(0);
});

it("keeps the queue while offline and flushes it through the returned callback", async () => {
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  seed();
  await act(async () => { root.render(createElement(Probe, { accountId: "u1" })); await Promise.resolve(); });
  await wait();
  expect(puts).toHaveLength(0);
  expect(allPendingProgress("u1")).toHaveLength(1);
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
  await act(async () => { await flushRef?.(); });
  expect(puts).toHaveLength(1);
  expect(allPendingProgress("u1")).toHaveLength(0);
});

it("checks the SP revision before submitting a special without changing the TV request", async () => {
  seed();
  queuePendingProgress({ accountId: "u1", bangumiId: 77, episode: 3, episodeKind: "sp", file: 1, position: 29, duration: 120, revision: 789 });
  await act(async () => { root.render(createElement(Probe, { accountId: "u1" })); await Promise.resolve(); });
  await wait();
  expect(puts).toHaveLength(2);
  expect(puts.find(item => item.position === 29)).toMatchObject({ episode_kind: "sp", revision: 789 });
  expect(puts.find(item => item.position === 42)).not.toHaveProperty("episode_kind");
  const urls = vi.mocked(fetch).mock.calls.map(([url]) => typeof url === "string" ? url : url instanceof URL ? url.href : url.url);
  expect(urls).toContain("/api/v1/watch-progress/item?bangumi_id=77&episode=3&file=1&kind=sp");
  expect(urls).toContain("/api/v1/watch-progress/item?bangumi_id=77&episode=3&file=1");
  expect(allPendingProgress("u1")).toHaveLength(0);
});
