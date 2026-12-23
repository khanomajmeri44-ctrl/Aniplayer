// @vitest-environment happy-dom
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it } from "vitest";
import { WatchBudgetNotice, type BudgetNoticeProps } from "./WatchBudgetNotice";

let host: HTMLDivElement, root: Root;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => { root.unmount(); await Promise.resolve(); }); host.remove(); });
async function render(patch: Partial<BudgetNoticeProps> = {}) {
  let surfaceClicks = 0, surfaceKeys = 0;
  function Harness() {
    const [mode, setMode] = useState<BudgetNoticeProps["mode"]>("auto"), [limited, setLimited] = useState(true);
    return <div onClick={() => surfaceClicks++} onKeyDown={() => surfaceKeys++}>
      <output>{mode}</output><WatchBudgetNotice limited={limited} mode={mode} requested
        onDataSaver={() => setMode("data-saver")} onContinue={() => setLimited(false)} {...patch} />
    </div>;
  }
  await act(async () => { root.render(<Harness />); await Promise.resolve(); });
  return { surface: () => ({ surfaceClicks, surfaceKeys }) };
}

it("explains the limit without claiming data saver will remove buffering", async () => {
  await render(); expect(host.querySelector('[role="status"]')).not.toBeNull();
  expect(host.textContent).toContain("正在调整清晰度"); expect(host.textContent).toContain("也可能需要缓冲");
  expect(host.querySelectorAll("button")).toHaveLength(2);
});

it.each([
  ["hd-shortfall-presented", "已临时降至低清"],
  ["minimum-unsustainable", "低于最低可播放码率"],
] as const)("renders the %s notice state", async (noticeKind, text) => {
  await render({ noticeKind });
  expect(host.querySelector('[role="status"]')?.textContent).toContain(text);
});

it.each([{ limited: false }, { requested: false }, { mode: "manual" as const }, { mode: "data-saver" as const },
  { error: true }, { menuOpen: true }, { catchingUp: true }, { autoplayBlocked: true }, { connectionNotice: "离线" }, { roomWaiting: "房主暂停" }])("keeps other ownership or user choices clear: %j", async (patch) => {
  await render(patch); expect(host.querySelector('[role="status"]')).toBeNull();
});

it("changes mode only on the explicit button and does not click or Space the video surface", async () => {
  const view = await render(); expect(host.querySelector("output")!.textContent).toBe("auto");
  const button = host.querySelector("button")!;
  await act(async () => { button.dispatchEvent(new KeyboardEvent("keydown", { key: " ", bubbles: true })); button.click(); await Promise.resolve(); });
  expect(host.querySelector("output")!.textContent).toBe("data-saver"); expect(view.surface()).toEqual({ surfaceClicks: 0, surfaceKeys: 0 });
});

it("does not steal focus and returns it after Escape without changing playback mode", async () => {
  const outside = document.createElement("button"); outside.textContent = "播放器设置"; document.body.append(outside); outside.focus();
  const view = await render(); expect(document.activeElement).toBe(outside);
  host.querySelector("button")!.focus();
  await act(async () => { host.querySelector("button")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); await Promise.resolve(); });
  expect(host.querySelector('[role="status"]')).toBeNull(); expect(host.querySelector("output")!.textContent).toBe("auto");
  expect(document.activeElement).toBe(outside); expect(view.surface().surfaceKeys).toBe(0); outside.remove();
});
