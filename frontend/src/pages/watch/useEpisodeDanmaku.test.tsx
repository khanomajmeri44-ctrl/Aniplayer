// @vitest-environment happy-dom
import { act, createElement, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useEpisodeDanmaku } from "./useEpisodeDanmaku";
import { PlayerMetrics } from "../../lib/playerMetrics";

let root: Root;
let host: HTMLDivElement;
let holdInitial: boolean;
let holdRefresh: boolean;
const pending: Array<{ path: string; signal?: AbortSignal | null; resolve: (value: Response) => void }> = [];
const payload = (text: string) => new Response(JSON.stringify({ ok: true, state: "ready", count: 1,
  comments: [{ cid: 1, time: 1, mode: "rtl", color: "#fff", text }] }), { headers: { "Content-Type": "application/json" } });

function Probe({ episode, enabled, kind }: { episode: number; enabled?: boolean; kind?: "tv" | "sp" }) {
  const data = useEpisodeDanmaku("account-a", 77, episode, 0, enabled, kind);
  return createElement("div", null,
    createElement("output", null, data.danmakuPayload?.comments.map(comment => comment.text).join(" ") || "empty"),
    createElement("button", { onClick: () => { void data.refreshDanmaku(); } }, "refresh"),
    createElement("button", { onClick: () => { void data.chooseDanmaku(3); } }, "choose"));
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  pending.length = 0;
  holdInitial = false;
  holdRefresh = false;
  window.__aniplayerMetrics = new PlayerMetrics();
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    const path = String(input);
    // Intentionally deliver after abort as some transports/server work may
    // finish late; the actual hook must fence state as well as abort requests.
    if ((holdInitial && path.includes("danmaku?")) || (holdRefresh && path.endsWith("/refresh"))) {
      return new Promise<Response>(resolve => pending.push({ path, signal: init?.signal, resolve }));
    }
    const episode = new URL(path, "http://fixture").searchParams.get("episode");
    return Promise.resolve(payload(path.endsWith("/refresh") ? "manual" : `episode${episode}`));
  });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => { root.unmount(); await Promise.resolve(); });
  host.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  delete window.__aniplayerMetrics;
});

async function render(episode: number, enabled?: boolean, kind?: "tv" | "sp") {
  await act(async () => { root.render(createElement(Probe, { episode, enabled, kind })); await Promise.resolve(); });
}

it("records the real initial danmaku request phases", async () => {
  await render(1);
  expect(window.__aniplayerMetrics?.summary().startupRequestTimings).toEqual([expect.objectContaining({ stage: "danmaku", status: 200, outcome: "complete", serverAppMs: null })]);
});

it("binds initial timing after the page's later startup effect establishes its session", async () => {
  function PageOrderProbe() {
    const data = useEpisodeDanmaku("account-a", 77, 1, 0);
    // Match the real WatchPage order: the danmaku hook's effect is registered
    // before the page's playback startup effect starts metrics generation.
    useEffect(() => { window.__aniplayerMetrics?.beginSession("/watch?bangumi_id=77&episode=1"); }, []);
    return createElement("output", null, data.danmakuPayload?.count || 0);
  }
  await act(async () => { root.render(createElement(PageOrderProbe)); await Promise.resolve(); });
  expect(host.textContent).toBe("1");
  expect(window.__aniplayerMetrics?.summary().startupRequestTimings).toEqual([expect.objectContaining({ stage: "danmaku", status: 200 })]);
});

it("does not replace a new episode with a late manual refresh response", async () => {
  await render(1);
  holdRefresh = true;
  await act(async () => { host.querySelector("button")!.click(); await Promise.resolve(); });
  expect(pending.length).toBe(1);
  await render(2);
  expect(host.querySelector("output")?.textContent).toBe("episode2");
  expect(pending[0].signal?.aborted).toBe(true);
  await act(async () => { pending[0].resolve(payload("old episode")); await Promise.resolve(); });
  expect(host.querySelector("output")?.textContent).toBe("episode2");
  expect(window.__aniplayerMetrics?.summary().startupRequestTimings).toHaveLength(2);
});

it("keeps a manual refresh result when an older initial read arrives afterwards", async () => {
  holdInitial = true;
  await render(1);
  await act(async () => { host.querySelector("button")!.click(); await Promise.resolve(); });
  expect(host.querySelector("output")?.textContent).toBe("manual");
  await act(async () => { pending[0].resolve(payload("stale initial")); await Promise.resolve(); });
  expect(host.querySelector("output")?.textContent).toBe("manual");
});

it("cancels an outstanding read when danmaku is disabled", async () => {
  holdInitial = true;
  await render(1);
  await render(1, false);
  expect(pending[0].signal?.aborted).toBe(true);
  await act(async () => { pending[0].resolve(payload("disabled late response")); await Promise.resolve(); });
  expect(host.querySelector("output")?.textContent).toBe("empty");
  expect(window.__aniplayerMetrics?.summary().startupRequestTimings).toEqual([]);
});

it("does not publish late transport timing into a replacement playback session", async () => {
  holdInitial = true;
  await render(1);
  window.__aniplayerMetrics?.beginSession("/watch?bangumi_id=77&episode=2");
  await act(async () => { pending[0].resolve(payload("old timing")); await Promise.resolve(); });
  expect(window.__aniplayerMetrics?.summary().startupRequestTimings).toEqual([]);
});


function matching() {
  return new Response(JSON.stringify({ ok: true, state: "matching", comments: [], count: 0 }),
    { headers: { "Content-Type": "application/json" } });
}

it("polls by GET after refresh and cancels the superseded episode's timer", async () => {
  vi.useFakeTimers();
  const transport = vi.fn()
    .mockImplementationOnce(() => Promise.resolve(matching()))
    .mockImplementationOnce(() => Promise.resolve(matching()))
    .mockImplementationOnce(() => Promise.resolve(matching()))
    .mockImplementationOnce(() => Promise.resolve(payload("new episode")));
  vi.stubGlobal("fetch", transport);
  await render(1);
  await act(async () => { host.querySelector("button")!.click(); await Promise.resolve(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(transport).toHaveBeenCalledTimes(3);
  expect(transport.mock.calls[1][1].method).toBe("POST");
  expect(transport.mock.calls[2][0]).toContain("background=1");
  expect(transport.mock.calls[2][1].method ?? "GET").toBe("GET");
  await render(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
  expect(transport).toHaveBeenCalledTimes(4);
  expect(host.querySelector("output")?.textContent).toBe("new episode");
});

it("bounds each polling cycle and gives the next manual request a fresh budget", async () => {
  vi.useFakeTimers();
  const transport = vi.fn(() => Promise.resolve(matching()));
  vi.stubGlobal("fetch", transport);
  await render(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(180000); });
  expect(transport).toHaveBeenCalledTimes(31);
  await act(async () => { host.querySelector("button")!.click(); await Promise.resolve(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(transport).toHaveBeenCalledTimes(33);
  await render(1, false);
  await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
  expect(transport).toHaveBeenCalledTimes(33);
});

it("切换到同号特别集后隔离弹幕查询、刷新和手动选择", async () => {
  holdInitial = true;
  await render(1);
  await render(1, true, "sp");
  expect(pending.map(({ path }) => new URL(path, "http://fixture").searchParams.get("kind"))).toEqual(["tv", "sp"]);
  expect(pending[0].signal?.aborted).toBe(true);
  await act(async () => { pending[1].resolve(payload("special")); await Promise.resolve(); });
  await act(async () => { pending[0].resolve(payload("old")); await Promise.resolve(); });
  expect(host.querySelector("output")?.textContent).toBe("special");
  const transport = vi.fn<(path: string, init?: RequestInit) => Promise<Response>>(() => Promise.resolve(payload("manual")));
  vi.stubGlobal("fetch", transport);
  for (const action of host.querySelectorAll("button")) await act(async () => { action.click(); await Promise.resolve(); });
  expect(transport.mock.calls.map(([path]) => path)).toEqual(["/api/v1/danmaku/refresh", "/api/v1/danmaku/match"]);
  for (const [, init] of transport.mock.calls) {
    expect(JSON.parse(typeof init?.body === "string" ? init.body : "")).toMatchObject({ episode_kind: "sp", episode: 1 });
  }
});
