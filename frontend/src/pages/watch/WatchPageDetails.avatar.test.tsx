// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { WatchSidebar } from "./WatchPageDetails";
import { useWatchPageObservation } from "./useWatchPageObservation";

let host: HTMLDivElement;
let root: Root;
function Page({ role }: { role?: string }) {
  const ref = useWatchPageObservation("avatar-test");
  return createElement("main", { ref },
    createElement("section", { "data-page-region": "metadata", "data-load-state": "ready" }),
    createElement(WatchSidebar, {
      bangumiId: 77, episode: 1, episodes: [], seriesEntries: [], seriesKey: "", installmentLabel: "正片",
      roomRole: null, softFullscreen: false, watchProgress: {}, episodesReady: true,
      staffData: { ok: true, state: "ready", items: [] },
      castData: { ok: true, state: "ready", items: [{ id: 2, name: "演员", avatar: "/actor.jpg", roles: [{ id: 3, name: "角色", avatar: role }] }] },
      staffError: null, staffPending: false, staffRefetch: () => undefined,
      castError: null, castPending: false, castRefetch: () => undefined,
      onPreferences: () => undefined, onSelectPerson: () => undefined,
    }));
}
async function render(role?: string) {
  await act(async () => { root.render(createElement(MemoryRouter, null, createElement(Page, { role }))); await Promise.resolve(); });
}
async function event(image: Element, name: string) {
  await act(async () => { image.dispatchEvent(new Event(name)); await Promise.resolve(); });
}
beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => {
  await act(async () => { root.unmount(); await Promise.resolve(); }); host.remove();
  vi.useRealTimers(); vi.unstubAllGlobals();
});

it("keeps the actor portrait and completes actual remaining images after an optional role image fails", async () => {
  await render("/role.jpg");
  const actor = host.querySelector<HTMLImageElement>(".cast-actor-avatar")!;
  Object.defineProperties(actor, { complete: { value: true }, naturalWidth: { value: 192 } });
  await event(actor, "load");
  await act(async () => { await vi.advanceTimersByTimeAsync(40); });
  expect(host.querySelector("main")!.dataset.pageCompleteMs).toBeUndefined();
  await event(host.querySelector(".cast-role-avatar")!, "error");
  expect(host.querySelector(".cast-role-avatar")).toBeNull();
  expect(actor.getAttribute("src")).toBe("/actor.jpg");
  expect(host.querySelector(".cast-avatar-swap")?.classList.contains("is-ready")).toBe(false);
  await act(async () => { await vi.advanceTimersByTimeAsync(60); });
  expect(host.querySelector("main")!.dataset.pageImageErrors).toBe("1");
  expect(host.querySelector("main")!.dataset.pageCompleteMs).toBeDefined();
});

it("does not crossfade to a new role URL until that image actually loads", async () => {
  await render("/old.jpg");
  const old = host.querySelector(".cast-role-avatar")!;
  await event(old, "load");
  expect(host.querySelector(".cast-avatar-swap")?.classList.contains("is-ready")).toBe(true);
  await render("/new.jpg");
  expect(host.querySelector(".cast-avatar-swap")?.classList.contains("is-ready")).toBe(false);
  expect(host.querySelector(".cast-role-avatar")).not.toBe(old);
  await event(old, "error");
  expect(host.querySelector(".cast-role-avatar")?.getAttribute("src")).toBe("/new.jpg");
  await event(host.querySelector(".cast-role-avatar")!, "load");
  expect(host.querySelector(".cast-avatar-swap")?.classList.contains("is-ready")).toBe(true);
});

it("allows a replacement URL after failure without retaining a failed source node", async () => {
  await render("/bad.jpg");
  await event(host.querySelector(".cast-role-avatar")!, "error");
  await render("/good.jpg");
  expect(host.querySelector(".cast-role-avatar")?.getAttribute("src")).toBe("/good.jpg");
  expect(host.querySelector(".cast-avatar-swap")?.classList.contains("is-ready")).toBe(false);
  await event(host.querySelector(".cast-role-avatar")!, "load");
  expect(host.querySelector(".cast-avatar-swap")?.classList.contains("is-ready")).toBe(true);
  await render(undefined);
  expect(host.querySelector(".cast-role-avatar")).toBeNull();
  expect(host.querySelector(".cast-avatar-swap")?.classList.contains("is-ready")).toBe(false);
});

it.each(["/pending.jpg", undefined])("requires a new image load when returning through %s to an earlier URL", async intermediate => {
  await render("/first.jpg");
  await event(host.querySelector(".cast-role-avatar")!, "load");
  await render(intermediate);
  await render("/first.jpg");
  expect(host.querySelector(".cast-avatar-swap")?.classList.contains("is-ready")).toBe(false);
  await event(host.querySelector(".cast-role-avatar")!, "load");
  expect(host.querySelector(".cast-avatar-swap")?.classList.contains("is-ready")).toBe(true);
});
