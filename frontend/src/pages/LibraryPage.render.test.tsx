// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LibraryPage from "./LibraryPage";
import type { Preferences } from "../types";

// 片库排序随账号偏好持久化：读取偏好值渲染，变更经 onPreferences 写回
// （与状态筛选同一通道，刷新/重开页面不再回落默认顺序）。

let root: Root;
let host: HTMLDivElement;
let queryClient: QueryClient;

const jsonResponse = (payload: unknown) => new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.appendChild(host);
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  root = createRoot(host);
  vi.stubGlobal("fetch", (input: string | URL) => {
    const url = String(input);
    if (url.includes("/api/v1/catalog")) return Promise.resolve(jsonResponse({ ok: true, items: [] }));
    if (url.includes("/api/v1/watch-progress")) return Promise.resolve(jsonResponse({ ok: true, items: {} }));
    return Promise.resolve(jsonResponse({ ok: true }));
  });
});

afterEach(async () => {
  await act(async () => {
    queryClient.clear();
    root.unmount();
    await Promise.resolve();
  });
  host.remove();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const renderLibrary = (preferences: Preferences, onPreferences: (patch: Partial<Preferences>) => void) => {
  act(() => {
    root.render(
      createElement(QueryClientProvider, { client: queryClient },
        createElement(MemoryRouter, null,
          createElement(LibraryPage, { userId: "u1", preferences, onPreferences }))),
    );
  });
};

describe("LibraryPage sort persistence", () => {
  it("renders the sort stored in account preferences instead of the default", () => {
    renderLibrary({ library_sort: "watched" }, () => {});
    const select = host.querySelector<HTMLSelectElement>("select[aria-label='片库排序']");
    expect(select?.value).toBe("watched");
  });

  it("falls back to default order when preferences carry no sort", () => {
    renderLibrary({}, () => {});
    const select = host.querySelector<HTMLSelectElement>("select[aria-label='片库排序']");
    expect(select?.value).toBe("default");
  });

  it("persists sort changes through onPreferences", () => {
    const onPreferences = vi.fn();
    renderLibrary({}, onPreferences);
    const select = host.querySelector<HTMLSelectElement>("select[aria-label='片库排序']");
    expect(select).toBeTruthy();
    act(() => {
      select!.value = "updated";
      select!.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(onPreferences).toHaveBeenCalledWith({ library_sort: "updated" });
  });
});
