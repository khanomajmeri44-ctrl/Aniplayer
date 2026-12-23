// @vitest-environment happy-dom
import { act, createElement, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Preferences } from "../../types";
import { useDiscoverPreferences } from "./useDiscoverPreferences";

let root: Root;
let host: HTMLDivElement;
let state: ReturnType<typeof useDiscoverPreferences> | null;

function Probe({ preferences, ready }: { preferences: Preferences; ready: boolean }) {
  const value = useDiscoverPreferences(preferences, ready);
  useEffect(() => { state = value; }, [value]);
  return createElement("output", null, `${value.day}:${String(value.quick)}`);
}

async function render(preferences: Preferences, ready: boolean) {
  await act(async () => {
    root.render(createElement(Probe, { preferences, ready }));
    await Promise.resolve();
  });
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  state = null;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => { root.unmount(); await Promise.resolve(); });
  host.remove();
  vi.unstubAllGlobals();
});

it("adopts persisted day and quick-follow settings once they finish loading", async () => {
  await render({}, false);
  expect(host.textContent).toBe("Sun:true");
  await render({ last_discover_day: "Tue", follow_quick_auto: false }, true);
  expect(host.textContent).toBe("Tue:false");
});

it("keeps a user choice made while preferences were still loading", async () => {
  await render({}, false);
  await act(async () => { state?.chooseDay("Wed"); await Promise.resolve(); });
  expect(host.textContent).toBe("Wed:true");
  await render({ last_discover_day: "Tue", follow_quick_auto: false }, true);
  expect(host.textContent).toBe("Wed:false");
});
