// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { PlayerContextMenu } from "./PlayerContextMenu";

async function settle(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}

function keyEvent(key: string) {
  return new KeyboardEvent("keydown", { key, bubbles: true });
}

it("渲染六项; 点击项触发动作并关闭", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const onAction = vi.fn(), onClose = vi.fn();
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await settle(() => root.render(<PlayerContextMenu anchor={{ x: 20, y: 20 }} onAction={onAction} onClose={onClose} />));
    const menu = document.querySelector(".player-context-menu") as HTMLElement;
    expect(menu).not.toBeNull();
    const labels = Array.from(menu.querySelectorAll("button b")).map((node) => node.textContent);
    expect(labels).toEqual(["复制视频地址", "视频色彩调整", "视频音效调节", "快捷键说明", "更新历史", "视频统计信息"]);
    await settle(() => menu.querySelectorAll("button")[2].click());
    expect(onAction).toHaveBeenCalledWith("audio");
    expect(onClose).toHaveBeenCalledTimes(1);
  } finally { await settle(() => root.unmount()); }
});

it("Esc 与外部 pointerdown 关闭且不触发动作", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const onAction = vi.fn(), onClose = vi.fn();
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await settle(() => root.render(<PlayerContextMenu anchor={{ x: 20, y: 20 }} onAction={onAction} onClose={onClose} />));
    await settle(() => window.dispatchEvent(keyEvent("Escape")));
    expect(onClose).toHaveBeenCalledTimes(1);
    onClose.mockClear();
    await settle(() => document.body.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true })));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onAction).not.toHaveBeenCalled();
  } finally { await settle(() => root.unmount()); }
});
