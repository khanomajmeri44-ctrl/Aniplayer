// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { BangumiAccountCard } from "./AccountPage";
import { BgmRateDialog } from "../components/BgmRateDialog";

let client: QueryClient, host: HTMLDivElement, root: Root;
function reply(payload: object, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(payload), { status, headers: { "Content-Type": "application/json" } }));
}
function owner(init: RequestInit) {
  return new Headers(init.headers).get("X-Expected-User-Id");
}
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(async () => {
  await interact(() => root.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
  client.clear();
  host.remove();
});

async function interact(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}
async function settle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 25)); });
}
async function mount(id: string) {
  await interact(() => root.render(<QueryClientProvider client={client}>
    <BangumiAccountCard userId={id} />
  </QueryClientProvider>));
  await settle();
}
async function fill(value: string) {
  const input = host.querySelector("input")!;
  await interact(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
it("offers retry, never a new binding, while the existing session cannot be checked", async () => {
  let reads = 0;
  vi.stubGlobal("fetch", (_: string, init: RequestInit) => {
    expect(owner(init)).toBe("owner");
    return ++reads === 1 ? reply({ ok: false }, 503) : reply({ ok: true, bound: true, nickname: "existing" });
  });
  await mount("owner");
  expect(host.querySelector("input")).toBeNull();
  await interact(() => host.querySelector("button")!.click());
  await settle();
  expect(reads).toBe(2);
  expect(host.querySelector("h3")?.textContent).toContain("existing");
  expect(host.querySelector("input")).toBeNull();
});

it("drops masked drafts between accounts and refreshes only the initiating account after a binding", async () => {
  const writes: string[] = [];
  const requests: string[] = [];
  vi.stubGlobal("fetch", (_: string, init: RequestInit) => {
    const user = owner(init)!;
    requests.push(user);
    if (init.method === "POST" && typeof init.body === "string") writes.push(init.body);
    return reply({ ok: true, bound: user === "second" && writes.length > 0, nickname: "second-name" });
  });
  await mount("first");
  expect(host.querySelector("input")?.type).toBe("password");
  await fill("first-draft");
  expect(host.querySelector("button")!.disabled).toBe(false);
  await mount("second");
  expect(host.querySelector("input")!.value).toBe("");
  expect(host.querySelector("button")!.disabled).toBe(true);
  await fill("second-draft");
  await interact(() => host.querySelector("button")!.click());
  await settle();
  expect(writes).toHaveLength(1);
  expect(JSON.parse(writes[0])).toMatchObject({ cookie: "second-draft" });
  expect(requests).toEqual(["first", "second", "second", "second"]);
  expect(host.querySelector("input")).toBeNull();
  expect(host.querySelector("h3")?.textContent).toContain("second-name");
  await mount("first");
  expect(host.querySelector("input")!.value).toBe("");
  expect(host.textContent).not.toContain("second-name");
  expect(JSON.stringify(client.getQueryCache().getAll().map(q => q.state.data))).not.toContain("-draft");
});

it("closes a completed rating on time even when playback rerenders with new callbacks", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", () => reply({ ok: true, rating: 1 }));
  const previous = vi.fn(), current = vi.fn();
  const render = (onClose: () => void) => root.render(<QueryClientProvider client={client}>
    <BgmRateDialog userId="owner" subjectId={33} onClose={onClose} />
  </QueryClientProvider>);
  await interact(() => render(previous));
  await interact(() => document.querySelector<HTMLButtonElement>(".bgm-rate-stars button")!.click());
  await interact(() => document.querySelector<HTMLButtonElement>(".bgm-rate-dialog .primary")!.click());
  await act(() => vi.advanceTimersByTimeAsync(400));
  expect(document.querySelector(".bgm-rate-dialog .success-note")).not.toBeNull();
  await interact(() => render(current));
  await act(() => vi.advanceTimersByTimeAsync(310));
  expect(previous).not.toHaveBeenCalled();
  expect(current).toHaveBeenCalledTimes(1);
});
