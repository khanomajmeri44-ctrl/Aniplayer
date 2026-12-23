// @vitest-environment happy-dom
import { act, createElement, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useWatchStartupReads } from "./useWatchStartupReads";

let prepare: ((position: number, assigned: boolean, signal: AbortSignal) => Promise<number>) | null = null;

function Harness({ peerPosition }: { peerPosition?: () => Promise<number | null> }) {
  const startup = useWatchStartupReads({
    identity: "1:2:0", account: "u1", bangumiId: 1, episode: 2, file: 0,
    progressKey: "ab-watch:u1:1:2:0", peerPosition,
  });
  useEffect(() => { prepare = startup.beforePrepare; }, [startup.beforePrepare]);
  return null;
}

let root: Root;
let host: HTMLDivElement;
let storedPosition: number | null;
const peer = vi.fn(() => Promise.resolve(4242));

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  prepare = null;
  storedPosition = 100;
  peer.mockClear();
  localStorage.clear();
  vi.stubGlobal("fetch", (input: string | URL | Request) => {
    const path = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    if (path.includes("/api/v1/watch-progress/item")) {
      return Promise.resolve(new Response(JSON.stringify({
        item: storedPosition === null ? null
          : { bangumi_id: 1, episode: 2, file: 0, position: storedPosition, duration: 1440, completed: false },
      }), { headers: { "Content-Type": "application/json" } }));
    }
    return Promise.resolve(new Response(JSON.stringify({}), { headers: { "Content-Type": "application/json" } }));
  });
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

async function mount(withPeer: boolean): Promise<number> {
  act(() => {
    root.render(createElement(Harness, withPeer ? { peerPosition: peer } : {}));
  });
  let value = 0;
  await act(async () => {
    value = await prepare!(0, false, new AbortController().signal);
  });
  return value;
}

it("resumes at the furthest live peer position for the same media", async () => {
  await expect(mount(true)).resolves.toBe(4242);
  expect(peer).toHaveBeenCalledTimes(1);
});

it("keeps the persisted position when it is already further", async () => {
  peer.mockResolvedValueOnce(60);
  await expect(mount(true)).resolves.toBe(100);
});

it("does not consult peers without a usable persisted position", async () => {
  storedPosition = null;
  await expect(mount(true)).resolves.toBe(0);
  expect(peer).not.toHaveBeenCalled();
});

it("never waits for peers when no peer channel is wired", async () => {
  await expect(mount(false)).resolves.toBe(100);
  expect(peer).not.toHaveBeenCalled();
});
