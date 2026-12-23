// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { WatchQualityOptions } from "./WatchQualityOptions";
import { ladderForSource } from "../../lib/playbackPolicy";

async function settle(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}

function mount(host: HTMLElement, root: ReturnType<typeof createRoot>, props: Partial<Parameters<typeof WatchQualityOptions>[0]> = {}) {
  return <WatchQualityOptions mode="auto" sourceHeight={1080} actualHeight={1080}
    preparing={false} profiles={ladderForSource(1080)} options={[{ height: 480, label: "480P" }, { height: 1080, label: "1080P" }]}
    onMode={() => {}} onQuality={() => {}} {...props} />;
}

it("1080P 源只展示 原画1080P/1080P/720P/自动, 不出现后端额外 480P 档", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await settle(() => root.render(mount(host, root)));
    const labels = Array.from(host.querySelectorAll("button")).map(b => b.querySelector("b")?.textContent);
    expect(labels).toEqual(["原画1080P", "1080P", "720P", "自动"]);
    expect(Array.from(host.querySelectorAll("button")).some(b => b.textContent?.includes("480P"))).toBe(false);
    expect(host.querySelector(".menu-note")?.textContent).toContain("自动档位");
  } finally { await settle(() => root.unmount()); }
});

it("原画/自动/档位分别路由到 onMode(original)/onMode(auto)/onQuality(height)", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const onMode = vi.fn(), onQuality = vi.fn();
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await settle(() => root.render(mount(host, root, { onMode, onQuality })));
    const buttons = Array.from(host.querySelectorAll("button"));
    await settle(() => buttons.find(b => b.querySelector("b")?.textContent === "原画1080P")!.click());
    expect(onMode).toHaveBeenCalledWith("original");
    await settle(() => buttons.find(b => b.querySelector("b")?.textContent === "自动")!.click());
    expect(onMode).toHaveBeenCalledWith("auto");
    await settle(() => buttons.find(b => b.querySelector("b")?.textContent === "720P")!.click());
    expect(onQuality).toHaveBeenCalledWith(720);
  } finally { await settle(() => root.unmount()); }
});

it("手动模式高亮请求档位; data-saver 高亮自动", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div"), root = createRoot(host);
  const render = (props: Partial<Parameters<typeof WatchQualityOptions>[0]>) =>
    <WatchQualityOptions mode="auto" sourceHeight={1080} actualHeight={1080} preparing={false}
      profiles={ladderForSource(1080)} options={[]} onMode={() => {}} onQuality={() => {}} {...props} />;
  try {
    await settle(() => root.render(render({ mode: "manual", manualHeight: 720, actualHeight: 720 })));
    const selected = Array.from(host.querySelectorAll("button.selected")).map(b => b.querySelector("b")?.textContent);
    expect(selected).toEqual(["720P"]);
    await settle(() => root.render(render({ mode: "data-saver", actualHeight: 480 })));
    const selectedAuto = Array.from(host.querySelectorAll("button.selected")).map(b => b.querySelector("b")?.textContent);
    expect(selectedAuto).toEqual(["自动"]);
  } finally { await settle(() => root.unmount()); }
});

it("客户端转码默认开启时，无修改权限仍显示为已开启", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div"), root = createRoot(host), change = vi.fn();
  try {
    await settle(() => root.render(mount(host, root, { clientTranscode: { enabled: true, editable: false, change } })));
    const toggle = host.querySelector("input[type=checkbox]") as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    expect(toggle.disabled).toBe(true);
    await settle(() => toggle.click());
    expect(change).not.toHaveBeenCalled();
    await settle(() => root.render(mount(host, root, { clientTranscode: { enabled: false, editable: true, change } })));
    expect(toggle.disabled).toBe(false);
    await settle(() => toggle.click());
    expect(change).toHaveBeenCalledWith(true);
  } finally { await settle(() => root.unmount()); }
});
