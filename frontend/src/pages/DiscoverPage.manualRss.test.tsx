// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import DiscoverPage from "./DiscoverPage";

const json = (value: unknown) => new Response(JSON.stringify(value), { status: 200, headers: { "content-type": "application/json" } });
let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let requestUrls: string[];

const renderPage = async (canManualRss: boolean) => {
  await act(async () => {
    root.render(createElement(QueryClientProvider, { client },
      createElement(MemoryRouter, null,
        createElement(DiscoverPage, { userId: "u1", preferences: {}, onPreferences: () => undefined, canManualRss }))));
    await Promise.resolve();
  });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  requestUrls = [];
  vi.stubGlobal("fetch", (input: string | URL) => {
    requestUrls.push(String(input));
    return Promise.resolve(json({ ok: true, items: [], rooms: [] }));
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
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

describe("discover manual RSS entry", () => {
  it("shows the entry when the account has subscription.rss", async () => {
    await renderPage(true);
    const entry = host.querySelector(".manual-rss-entry");
    expect(entry).toBeTruthy();
    expect(entry!.textContent).toContain("手动 RSS 订阅");
    expect(entry!.textContent).toContain("粘贴地址");
  });

  it("hides the entry without the dedicated permission", async () => {
    await renderPage(false);
    expect(host.querySelector(".manual-rss-entry")).toBeNull();
    expect(host.textContent).not.toContain("手动 RSS 订阅");
  });

  it("does not render or poll the watch-room lobby on the discover page", async () => {
    await renderPage(true);
    expect(host.querySelector(".watch-room-lobby")).toBeNull();
    expect(host.textContent).not.toContain("当前没有一起看的房间");
    expect(host.textContent).not.toContain("一起看");
    expect(requestUrls.some((url) => url.includes("/api/v1/watch-rooms"))).toBe(false);
  });

  it("opens the manual RSS dialog from the entry", async () => {
    await renderPage(true);
    const entry = host.querySelector<HTMLButtonElement>(".manual-rss-entry")!;
    await act(async () => { entry.click(); await Promise.resolve(); });
    expect(document.body.textContent).toContain("RSS / Atom 地址");
    expect(document.body.textContent).toContain("RSS 地址");
  });
});
