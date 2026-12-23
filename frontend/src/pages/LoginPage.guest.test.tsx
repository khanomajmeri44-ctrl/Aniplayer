// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LoginPage from "./LoginPage";
import type { AuthState } from "../types";

const STATE: AuthState = { ok: true, initialized: true, authenticated: false, user: null };

let root: Root;
let host: HTMLDivElement;
let queryClient: QueryClient;
let guestClicks: number;

const jsonResponse = (payload: unknown) => new Response(JSON.stringify(payload), {
  status: 200,
  headers: { "Content-Type": "application/json" },
});

const flush = async () => {
  for (let round = 0; round < 3; round += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  }
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.appendChild(host);
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  guestClicks = 0;
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => {
    queryClient.clear();
    root.unmount();
    await Promise.resolve();
  });
  host.remove();
  vi.unstubAllGlobals();
});

const render = (enabled: boolean) => {
  vi.stubGlobal("fetch", (input: string | URL) => {
    if (String(input).includes("/api/v1/auth/guest")) {
      return Promise.resolve(jsonResponse({ ok: true, initialized: true, enabled }));
    }
    return Promise.resolve(jsonResponse({ ok: true }));
  });
  act(() => {
    root.render(
      createElement(QueryClientProvider, { client: queryClient },
        createElement(LoginPage, {
          state: STATE,
          onSubmit: () => Promise.resolve(),
          onQrAuthenticated: () => Promise.resolve(),
          onGuestLogin: () => { guestClicks += 1; return Promise.resolve(); },
        })),
    );
  });
};

describe("LoginPage guest access", () => {
  it("shows the guest entry only when the administrator enabled it", async () => {
    render(false);
    await flush();
    expect([...host.querySelectorAll("button")].some((button) => button.textContent?.includes("访客登录"))).toBe(false);
  });

  it("enters guest mode from the login page", async () => {
    render(true);
    await flush();
    const button = [...host.querySelectorAll<HTMLButtonElement>("button")]
      .find((entry) => entry.textContent?.includes("访客登录"));
    expect(button).toBeTruthy();
    await act(async () => { button!.click(); await Promise.resolve(); });
    expect(guestClicks).toBe(1);
  });
});
