// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { EpisodeContextMenu, episodeContextMenuItems, type EpisodeContextMenuCapabilities } from "./EpisodeContextMenu";

const FULL: EpisodeContextMenuCapabilities = { canReplaceSource: true, canAppendSources: true, canUploadSubmit: true, playable: true, hasMagnet: true };

async function settle(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}

it("渲染六项; 点击项触发动作并关闭", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const onAction = vi.fn(), onClose = vi.fn();
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await settle(() => root.render(<EpisodeContextMenu anchor={{ x: 20, y: 20 }} capabilities={FULL} onAction={onAction} onClose={onClose} />));
    const menu = document.querySelector(".episode-context-menu") as HTMLElement;
    expect(menu).not.toBeNull();
    const labels = Array.from(menu.querySelectorAll("button b")).map((node) => node.textContent);
    expect(labels).toEqual(["详细信息", "追加源", "云端替换源", "本地替换源", "复制播放链接", "复制磁链"]);
    expect(Array.from(menu.querySelectorAll<HTMLButtonElement>("button")).every((button) => !button.disabled)).toBe(true);
    await settle(() => menu.querySelectorAll<HTMLButtonElement>("button")[2].click());
    expect(onAction).toHaveBeenCalledWith("cloud-replace");
    expect(onClose).toHaveBeenCalledTimes(1);
  } finally { await settle(() => root.unmount()); }
});

it("权限/落盘/磁链缺失时对应项禁用且不触发动作", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const onAction = vi.fn(), onClose = vi.fn();
  const host = document.createElement("div"), root = createRoot(host);
  const limited: EpisodeContextMenuCapabilities = { canReplaceSource: false, canAppendSources: true, canUploadSubmit: false, playable: false, hasMagnet: false };
  try {
    await settle(() => root.render(<EpisodeContextMenu anchor={{ x: 20, y: 20 }} capabilities={limited} onAction={onAction} onClose={onClose} />));
    const buttons = Array.from(document.querySelectorAll<HTMLButtonElement>(".episode-context-menu button"));
    expect(buttons.map((button) => button.disabled)).toEqual([false, true, true, true, true, true]);
    expect(buttons[1].textContent).toContain("权限不足，请联系管理员升级权限");
    expect(buttons[4].textContent).toContain("尚未落盘");
    expect(buttons[5].textContent).toContain("暂无磁力来源");
    await settle(() => buttons[1].click());
    expect(onAction).not.toHaveBeenCalled();
    await settle(() => buttons[0].click());
    expect(onAction).toHaveBeenCalledWith("details");
  } finally { await settle(() => root.unmount()); }
});

it("追加源需要换源与重复下载两个权限同时具备", () => {
  const items = episodeContextMenuItems({ ...FULL, canAppendSources: false });
  expect(items.find((item) => item.action === "append-source")?.disabled).toBe(true);
  expect(items.find((item) => item.action === "cloud-replace")?.disabled).toBe(false);
  const noReplace = episodeContextMenuItems({ ...FULL, canReplaceSource: false });
  expect(noReplace.find((item) => item.action === "append-source")?.disabled).toBe(true);
});

it("Esc 与外部 pointerdown 关闭且不触发动作", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const onAction = vi.fn(), onClose = vi.fn();
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await settle(() => root.render(<EpisodeContextMenu anchor={{ x: 20, y: 20 }} capabilities={FULL} onAction={onAction} onClose={onClose} />));
    await settle(() => window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(onClose).toHaveBeenCalledTimes(1);
    onClose.mockClear();
    await settle(() => document.body.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true })));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onAction).not.toHaveBeenCalled();
  } finally { await settle(() => root.unmount()); }
});