// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it } from "vitest";
import { useWatchProfileChange } from "./useWatchProfileChange";

async function settle(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}

it("keeps newer preparation feedback and suppresses stale failures on supersede or unmount", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div"), root = createRoot(host), errors: string[] = [];
  const requests: Array<{ resolve: (value: boolean) => void; reject: (reason: Error) => void }> = [];
  let controls: ReturnType<typeof useWatchProfileChange>;
  let activeProfileId: string | null = null;
  function Harness() {
    controls = useWatchProfileChange({
      read: () => ({ activeProfileId, position: 123.4, intent: false }),
      select: id => { activeProfileId = id; }, coolUntil() {}, clearStalls() {}, record() {}, intent() {},
      prepare: () => new Promise<boolean>((resolve, reject) => requests.push({ resolve, reject })),
      fail: message => errors.push(message),
    });
    return <span>{controls.notice}</span>;
  }
  await settle(() => root.render(<Harness />));
  let first: Promise<void>, second: Promise<void>;
  await settle(() => { first = controls!.change("p720"); });
  expect(host.textContent).toBe("正在调整至 720P");
  await settle(() => { second = controls!.change("p1080"); });
  await act(async () => { requests[0].reject(new Error("stale failure")); await first; });
  expect(host.textContent).toBe("正在调整至 1080P"); expect(errors).toEqual([]);
  await act(async () => { requests[1].resolve(false); await second; });
  expect(host.textContent).toBe("");
  let last: Promise<void>;
  await settle(() => { last = controls!.change("p720"); });
  await settle(() => root.unmount());
  requests[2].reject(new Error("unmounted failure")); await last!;
  expect(errors).toEqual([]);
});
