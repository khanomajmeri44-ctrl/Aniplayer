// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useWatchSeekControl } from "./useWatchSeekControl";

type Dependencies = Parameters<typeof useWatchSeekControl>[0];
let host: HTMLDivElement, root: Root, ports: Dependencies;
function Harness({ dependencies }: { dependencies: Dependencies }) {
  const control = useWatchSeekControl(dependencies);
  return createElement("div", null,
    createElement("input", { type: "range", max: 1400, defaultValue: 20, ...control.inputProps }),
    createElement("button", { onClick: () => { control.preview(300); control.commit(300, 480, true); } }, "shortcut"));
}
async function settle(action: () => void) { await act(async () => { action(); await Promise.resolve(); }); }
beforeEach(async () => {
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  ports = { identity: "first", seeking: { current: false }, resume: { current: false },
    video: { current: document.createElement("video") }, intent: { current: true }, guest: { current: null },
    position: vi.fn(), seek: vi.fn(() => Promise.resolve()), requestIntent: vi.fn(),
    clearKeyboard: vi.fn(), failed: vi.fn(), recover: vi.fn(), denied: vi.fn() };
  await settle(() => root.render(createElement(Harness, { dependencies: ports })));
  vi.mocked(ports.clearKeyboard).mockClear();
});
afterEach(async () => {
  await settle(() => root.unmount()); host.remove(); vi.useRealTimers(); vi.unstubAllGlobals();
});
const input = () => host.querySelector("input")!;
async function advance() { await act(async () => { await vi.advanceTimersByTimeAsync(500); }); }

it("commits pointer release, capture loss and blur only once with resume intent", async () => {
  await settle(() => {
    input().focus(); input().dispatchEvent(new Event("input", { bubbles: true }));
    input().dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
    input().dispatchEvent(new PointerEvent("lostpointercapture", { bubbles: true })); input().blur();
  });
  await advance();
  expect(ports.seek).toHaveBeenCalledExactlyOnceWith(20, true);
  expect(ports.seeking.current).toBe(false);
});

it("cancels the preview and recovers playback after pointer cancellation", async () => {
  await settle(() => {
    input().dispatchEvent(new Event("input", { bubbles: true }));
    input().dispatchEvent(new PointerEvent("pointercancel", { bubbles: true }));
  });
  await advance();
  expect(ports.seek).not.toHaveBeenCalled();
  expect(ports.seeking.current).toBe(false);
  expect(ports.recover).toHaveBeenCalledOnce();
  expect(ports.clearKeyboard).toHaveBeenCalledOnce();
});

it("clears the outgoing keyboard target and timer when episode identity changes", async () => {
  await settle(() => host.querySelector("button")!.click());
  expect(ports.seeking.current).toBe(true);
  await settle(() => root.render(createElement(Harness, { dependencies: { ...ports, identity: "second" } })));
  await advance();
  expect(ports.seek).not.toHaveBeenCalled();
  expect(ports.seeking.current).toBe(false);
  expect(ports.clearKeyboard).toHaveBeenCalled();
});

it("cancels delayed commits when the page unmounts", async () => {
  await settle(() => host.querySelector("button")!.click());
  await settle(() => root.unmount());
  await advance();
  expect(ports.seek).not.toHaveBeenCalled();
  expect(ports.seeking.current).toBe(false);
});

it("checks guest authority again when a queued host seek actually executes", async () => {
  await settle(() => host.querySelector("button")!.click());
  ports.guest.current = "guest";
  await advance();
  expect(ports.seek).not.toHaveBeenCalled();
  expect(ports.seeking.current).toBe(false);
  await settle(() => input().dispatchEvent(new Event("input", { bubbles: true })));
  expect(ports.denied).toHaveBeenCalled();
  expect(ports.seeking.current).toBe(false);
});


it("submits the released pointer target before any debounce or animation frame", async () => {
  await settle(() => {
    input().value = "180";
    input().dispatchEvent(new Event("input", { bubbles: true }));
    input().dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
  });
  expect(ports.seek).toHaveBeenCalledExactlyOnceWith(180, true);
  expect(ports.seeking.current).toBe(false);
});

it("commits the exact pointer X timestamp matching hover preview without native thumb-inset drift", async () => {
  const el = input();
  vi.spyOn(el, "getBoundingClientRect").mockReturnValue({
    left: 100, right: 1000, width: 900, top: 0, bottom: 16, height: 16, x: 100, y: 0, toJSON: () => ({}),
  });
  // Clicking at 10% across the 900px track (clientX = 190) on a 1400s video = 140.0s exactly
  await settle(() => {
    el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, clientX: 190, button: 0, pointerType: "mouse" }));
  });
  expect(ports.position).toHaveBeenLastCalledWith(140);
  // Dragging to 50% (clientX = 550) previews 700.0s and pointerup commits 700.0s
  await settle(() => {
    el.dispatchEvent(new PointerEvent("pointermove", { bubbles: true, clientX: 550, pointerType: "mouse" }));
    el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, clientX: 550, button: 0, pointerType: "mouse" }));
  });
  expect(ports.position).toHaveBeenLastCalledWith(700);
  expect(ports.seek).toHaveBeenCalledExactlyOnceWith(700, true);
});

it("ignores secondary mouse button clicks on the seek input", async () => {
  const el = input();
  vi.spyOn(el, "getBoundingClientRect").mockReturnValue({
    left: 0, right: 900, width: 900, top: 0, bottom: 16, height: 16, x: 0, y: 0, toJSON: () => ({}),
  });
  await settle(() => {
    el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, clientX: 450, button: 2, pointerType: "mouse" }));
  });
  expect(ports.position).not.toHaveBeenCalled();
  expect(ports.seek).not.toHaveBeenCalled();
});
