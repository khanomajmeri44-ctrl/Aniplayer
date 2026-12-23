// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LibraryPage from "./LibraryPage";
import type { WatchRoom } from "../types";

const ITEM = {
  id: 1,
  title: "测试番剧",
  status: "ok",
  episode_statuses: [{ episode: 1, status: "complete" }],
  summary: { expected_count: 1, landed_count: 1 },
  bangumi_tv: {},
};
const PROGRESS = {
  ok: true,
  items: {
    "1:1:0": { bangumi_id: 1, episode: 1, file: 0, position: 300, duration: 1420, updated_at: 1_000 },
  },
};
const ROOM: WatchRoom = {
  id: "room-a",
  name: "今晚一起看",
  title: "测试番剧",
  host_username: "房主",
  bangumi_id: 1,
  episode: 1,
  file: 0,
  members: 3,
  host_connected: true,
  created_at: 1,
  updated_at: 2,
};

const json = (value: unknown) => new Response(JSON.stringify(value), { status: 200, headers: { "content-type": "application/json" } });
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
};

let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let roomsResponse: () => Promise<Response>;

const flush = async () => {
  for (let round = 0; round < 5; round += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
  }
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  roomsResponse = () => Promise.resolve(json({ ok: true, rooms: [] }));
  vi.stubGlobal("fetch", (input: string | URL) => {
    const url = String(input);
    if (url.startsWith("/api/v1/watch-rooms")) return roomsResponse();
    if (url.startsWith("/api/v1/catalog")) return Promise.resolve(json({ ok: true, items: [ITEM] }));
    if (url.startsWith("/api/v1/watch-progress")) return Promise.resolve(json(PROGRESS));
    return Promise.resolve(json({ ok: true }));
  });
});
afterEach(async () => {
  await act(async () => {
    client.clear();
    root.unmount();
    await Promise.resolve();
  });
  host.remove();
  localStorage.clear();
  vi.unstubAllGlobals();
});

const renderLibrary = async () => {
  await act(async () => {
    root.render(createElement(QueryClientProvider, { client },
      createElement(MemoryRouter, null,
        createElement(LibraryPage, { userId: "u1", preferences: {}, onPreferences: () => undefined }))));
    await Promise.resolve();
  });
  await flush();
};

describe("library watch-room shelf", () => {
  it("hides the module while rooms are loading or empty", async () => {
    const pending = deferred<Response>();
    roomsResponse = () => pending.promise;
    await renderLibrary();
    expect(host.querySelector(".watch-room-lobby")).toBeNull();
    expect(host.textContent).not.toContain("当前没有一起看的房间");

    pending.resolve(json({ ok: true, rooms: [] }));
    await flush();
    expect(host.querySelector(".watch-room-lobby")).toBeNull();
    expect(host.textContent).not.toContain("一起看");
  });

  it("shows rooms below the continue-watching shelf", async () => {
    roomsResponse = () => Promise.resolve(json({ ok: true, rooms: [ROOM] }));
    await renderLibrary();
    const resume = host.querySelector(".resume-shelf");
    const lobby = host.querySelector(".watch-room-lobby");
    expect(resume).toBeTruthy();
    expect(lobby).toBeTruthy();
    expect(resume!.compareDocumentPosition(lobby!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(lobby!.getAttribute("aria-label")).toBe("一起看房间");
    expect(lobby!.textContent).toContain("今晚一起看");
    expect(lobby!.textContent).toContain("测试番剧");
    expect(lobby!.textContent).toContain("房主");
    expect(lobby!.textContent).toContain("3 人");
    expect(lobby!.textContent).toContain("加入");
  });

  it("keeps a disconnected room visible but disabled", async () => {
    roomsResponse = () => Promise.resolve(json({ ok: true, rooms: [{ ...ROOM, host_connected: false }] }));
    await renderLibrary();
    const room = host.querySelector<HTMLButtonElement>(".watch-room-list > button");
    expect(room).toBeTruthy();
    expect(room!.disabled).toBe(true);
    expect(room!.textContent).toContain("等待房主");
  });

  it("hides the module when the room request fails", async () => {
    roomsResponse = () => Promise.reject(new Error("offline"));
    await renderLibrary();
    expect(host.querySelector(".watch-room-lobby")).toBeNull();
  });
});
