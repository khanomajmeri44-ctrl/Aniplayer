// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { loadAppCatalog } from "./catalogs";
import { DEFAULT_LOCALE, UI_LOCALES, i18nStore } from "./index";
import Shell from "../components/Shell";
import LoginPage from "../pages/LoginPage";
import DiscoverPage, { takenGroupNotice } from "../pages/DiscoverPage";
import TasksPage from "../pages/TasksPage";
import AccountPage from "../pages/AccountPage";
import type { AuthState, User } from "../types";

const USER: User = {
  id: "u1",
  username: "tester",
  role: "user",
  enabled: true,
  permissions: ["settings.manage", "agent.use"],
  is_admin: false,
};

const AUTH_STATE: AuthState = { ok: true, initialized: true, authenticated: false, user: null };

class FakeEventSource {
  addEventListener() {}
  removeEventListener() {}
  close() {}
}

let root: Root;
let host: HTMLDivElement;
let queryClient: QueryClient;

const json = (payload: unknown) => new Response(JSON.stringify(payload), {
  status: 200,
  headers: { "Content-Type": "application/json" },
});

async function flush(rounds = 4): Promise<void> {
  for (let i = 0; i < rounds; i += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  }
}

beforeAll(async () => { await Promise.all(UI_LOCALES.map(loadAppCatalog)); });

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("EventSource", FakeEventSource);
  host = document.createElement("div");
  document.body.appendChild(host);
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  root = createRoot(host);
  vi.stubGlobal("fetch", (input: string | URL) => {
    const url = String(input);
    if (url.includes("/api/v1/auth/guest")) return Promise.resolve(json({ ok: true, initialized: true, enabled: true }));
    if (url.includes("/api/v1/jobs")) return Promise.resolve(json({ ok: true, jobs: [] }));
    if (url.includes("/api/v1/pikpak/rescue-tasks")) return Promise.resolve(json({ ok: true, items: [] }));
    if (url.includes("/api/v1/ui-fonts")) return Promise.resolve(json({ ok: true, fonts: [] }));
    return Promise.resolve(json({ ok: true, items: [] }));
  });
});

afterEach(async () => {
  await act(async () => {
    queryClient.clear();
    root.unmount();
    await Promise.resolve();
  });
  host.remove();
  i18nStore.setLocale(DEFAULT_LOCALE, { persist: false });
  vi.unstubAllGlobals();
});

describe("四语主界面切换渲染", () => {
  it("Shell 导航与登出按钮随语言切换即时更新", () => {
    act(() => {
      root.render(createElement(MemoryRouter, null, createElement(Shell, { user: USER, activeJobs: 0, onLogout: () => {} }, "body")));
    });
    expect(host.textContent).toContain("片库");
    expect(host.querySelector("button[aria-label='退出登录']")).toBeTruthy();

    act(() => { i18nStore.setLocale("en", { persist: false }); });
    expect(host.textContent).toContain("Library");
    expect(host.textContent).toContain("Discover");
    expect(host.textContent).toContain("Jobs");
    expect(host.querySelector("button[aria-label='Sign out']")).toBeTruthy();

    act(() => { i18nStore.setLocale("ja", { persist: false }); });
    expect(host.textContent).toContain("ライブラリ");
    expect(host.textContent).toContain("見つける");
    expect(host.querySelector("button[aria-label='ログアウト']")).toBeTruthy();
  });

  it("LoginPage 表单与访客入口随语言切换更新", async () => {
    act(() => {
      root.render(createElement(QueryClientProvider, { client: queryClient }, createElement(LoginPage, {
        state: AUTH_STATE,
        onSubmit: () => Promise.resolve(),
        onQrAuthenticated: () => Promise.resolve(),
        onGuestLogin: () => Promise.resolve(),
      })));
    });
    await flush();
    expect(host.textContent).toContain("欢迎回来");

    act(() => { i18nStore.setLocale("en", { persist: false }); });
    expect(host.textContent).toContain("Welcome back");
    expect(host.textContent).toContain("Guest access (view only)");
  });

  it("DiscoverPage / TasksPage / AccountPage 个性化页签随语言切换更新", async () => {
    act(() => {
      root.render(createElement(QueryClientProvider, { client: queryClient }, createElement(MemoryRouter, null,
        createElement(DiscoverPage, { userId: "u1", preferences: {}, onPreferences: () => {}, canManualRss: true }))));
    });
    await flush();
    act(() => { i18nStore.setLocale("en", { persist: false }); });
    expect(host.textContent).toContain("Follow shows");
    expect(host.textContent).toContain("Manual RSS subscription");
    expect(takenGroupNotice({ id: 1, name: "SubGroup", already_subscribed: true })).toContain("already subscribed");

    act(() => {
      root.render(createElement(QueryClientProvider, { client: queryClient }, createElement(MemoryRouter, { key: "tasks" },
        createElement(TasksPage, { userId: "u1" }))));
    });
    await flush();
    expect(host.textContent).toContain("Background jobs");
    expect(host.textContent).toContain("qB downloads");

    act(() => {
      root.render(createElement(QueryClientProvider, { client: queryClient }, createElement(MemoryRouter, { key: "account", initialEntries: ["/account?tab=personal"] },
        createElement(AccountPage, { user: USER, preferences: {}, onLogout: () => {} }))));
    });
    await flush();
    expect(host.querySelector(".account-page h1")?.textContent).toBe("Settings");
    expect(host.querySelector('.settings-panes [aria-pressed="true"]')?.textContent).toBe("Appearance");
    expect(host.textContent).toContain("Personalization");
    expect(host.textContent).toContain("Minimal library cards");
    expect(host.textContent).toContain("Text size");

    act(() => { i18nStore.setLocale("zh-Hant", { persist: false }); });
    expect(host.querySelector(".account-page h1")?.textContent).toBe("設定");
    expect(host.querySelector('.settings-panes [aria-pressed="true"]')?.textContent).toBe("介面外觀");
    expect(host.textContent).toContain("簡潔片庫卡片");
    expect(host.textContent).toContain("介面字號");
  });
});
