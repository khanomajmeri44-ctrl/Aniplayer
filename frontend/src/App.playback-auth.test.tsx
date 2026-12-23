// @vitest-environment happy-dom
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import App from "./App";
import { ApiError, UNAUTHORIZED_EVENT } from "./lib/api";

// The route body represents a live decoder; test App's real query/error gate,
// not media decoding. Network responses are the only authentication boundary.
vi.mock("./pages/WatchPage", () => ({ default: () => <video data-testid="decoder" /> }));
vi.mock("./components/Shell", () => ({ default: ({ children, onLogout }: { children: ReactNode; onLogout: () => Promise<void> }) => <><button onClick={() => { void onLogout(); }}>退出</button>{children}</> }));
vi.mock("./components/ApkPrompt", () => ({ default: () => null }));

let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let authResult: unknown;
let authFailure: Error | null;
const signedIn = { ok: true, authenticated: true, user: { id: "player-auth-test", username: "viewer", is_admin: false, permissions: [] } };
const signedOut = { ok: true, authenticated: false, user: null };

async function settle(work: () => void | Promise<void>) {
  await act(async () => {
    await work();
    await new Promise(resolve => setTimeout(resolve, 0));
  });
}
async function mount() {
  await settle(() => { root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/watch?bangumi_id=4054&episode=1"]}><App /></MemoryRouter></QueryClientProvider>); });
  await settle(() => {});
}
async function refresh() {
  await settle(async () => { await client.refetchQueries({ queryKey: ["auth"] }); });
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener() {}, removeEventListener() {} }));
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  authResult = signedIn;
  authFailure = null;
  vi.stubGlobal("fetch", (input: string) => {
    if (input === "/api/v1/auth/state") {
      if (authFailure instanceof ApiError) return Promise.resolve(new Response(JSON.stringify({ detail: "denied" }), { status: authFailure.status, headers: { "content-type": "application/json" } }));
      if (authFailure) return Promise.reject(authFailure);
      return Promise.resolve(Response.json(authResult));
    }
    if (input === "/api/auth/logout") authResult = signedOut;
    return Promise.resolve(Response.json({ ok: true, preferences: {}, jobs: [] }));
  });
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await settle(() => root.unmount());
  client.clear();
  host.remove();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it.each([new TypeError("Failed to fetch"), new ApiError("unavailable", 503)])("keeps the same live decoder on a transient background auth failure: %s", async failure => {
  await mount();
  const video = host.querySelector("video");
  expect(video).not.toBeNull();
  authFailure = failure;
  await refresh();
  expect(host.querySelector("video")).toBe(video);
  expect(host.textContent).not.toContain("服务暂时不可用");
  authFailure = null;
  await refresh();
  expect(host.querySelector("video")).toBe(video);
});

it.each([401, 403])("removes the decoder when authentication is explicitly rejected with HTTP %s", async status => {
  await mount();
  expect(host.querySelector("video")).not.toBeNull();
  authFailure = new ApiError("denied", status);
  await refresh();
  expect(host.querySelector("video")).toBeNull();
  expect(host.textContent).toContain("服务暂时不可用");
});

it.each([401, 403])("never revives a rejected HTTP %s session on a later transient failure", async status => {
  await mount();
  const oldVideo = host.querySelector("video");
  expect(oldVideo).not.toBeNull();
  authFailure = new ApiError("denied", status);
  await refresh();
  expect(host.querySelector("video")).toBeNull();
  for (const failure of [new TypeError("Failed to fetch"), new ApiError("unavailable", 503)]) {
    authFailure = failure;
    await refresh();
    expect(host.querySelector("video")).toBeNull();
  }
  authFailure = null;
  await refresh();
  expect(host.querySelector("video")).not.toBeNull();
  expect(host.querySelector("video")).not.toBe(oldVideo);
});

it("removes the decoder when a successful refresh says the session expired", async () => {
  await mount();
  expect(host.querySelector("video")).not.toBeNull();
  authResult = signedOut;
  await refresh();
  expect(host.querySelector("video")).toBeNull();
  expect(host.querySelector("input[type=password]")).not.toBeNull();
});

it("does not restore authenticated content when the initial auth request fails", async () => {
  authFailure = new TypeError("Failed to fetch");
  await mount();
  expect(host.querySelector("video")).toBeNull();
  expect(host.textContent).toContain("服务暂时不可用");
});

it("closes the authenticated UI when a normal request reports session expiry", async () => {
  await mount();
  expect(host.querySelector("video")).not.toBeNull();
  await settle(() => { window.dispatchEvent(new Event(UNAUTHORIZED_EVENT)); });
  expect(host.querySelector("video")).toBeNull();
  expect(host.querySelector("input[type=password]")).not.toBeNull();
  expect(client.getQueryData(["auth"])).toMatchObject({ authenticated: false, user: null });
});

it("explicit logout clears the cached user and removes the decoder", async () => {
  await mount();
  expect(host.querySelector("video")).not.toBeNull();
  const logout = host.querySelector("button");
  if (!logout) throw new Error("logout missing");
  await settle(() => logout.click());
  await settle(() => {});
  expect(host.querySelector("video")).toBeNull();
  expect(client.getQueryData(["auth"])).toEqual(signedOut);
});

it("still clears the signed-in UI when the logout request cannot reach the server", async () => {
  await mount();
  expect(host.querySelector("video")).not.toBeNull();
  const transport = globalThis.fetch;
  vi.stubGlobal("fetch", (input: string) => input === "/api/auth/logout"
    ? Promise.reject(new TypeError("offline"))
    : transport(input));
  const logout = host.querySelector("button");
  if (!logout) throw new Error("logout missing");
  await settle(() => logout.click());
  await settle(() => {});
  expect(host.querySelector("video")).toBeNull();
  expect(host.querySelector("input[type=password]")).not.toBeNull();
  expect(client.getQueryData(["auth"])).toMatchObject({ authenticated: false, user: null });
});
