// @vitest-environment happy-dom
import { describe, expect, it, vi } from "vitest";
import { usePortalTarget } from "./portalTarget";

// hook 无渲染载体, 用最小 Fixture 组件探测返回值。
import { act } from "react";
import { createRoot } from "react-dom/client";

const captured: HTMLElement[] = [];
function Fixture() {
  captured.push(usePortalTarget());
  return null;
}

async function settle(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}

describe("usePortalTarget 全屏感知", () => {
  it("非全屏时为 body", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const host = document.createElement("div"), root = createRoot(host);
    try {
      await act(async () => { root.render(<Fixture />); await Promise.resolve(); });
      expect(captured.at(-1)).toBe(document.body);
    } finally { await settle(() => root.unmount()); }
  });

  it("fullscreenchange 后跟随全屏元素; 退出回到 body", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const host = document.createElement("div"), root = createRoot(host);
    const theater = document.createElement("div");
    document.body.append(theater);
    // happy-dom 未定义 fullscreenElement: 先定义 getter 再 spy。
    Object.defineProperty(document, "fullscreenElement", { configurable: true, get: () => null });
    const fullscreenSpy = vi.spyOn(document, "fullscreenElement", "get").mockReturnValue(theater);
    try {
      await settle(() => root.render(<Fixture />));
      await settle(() => document.dispatchEvent(new Event("fullscreenchange")));
      expect(captured.at(-1)).toBe(theater);
      fullscreenSpy.mockReturnValue(null);
      await settle(() => document.dispatchEvent(new Event("fullscreenchange")));
      expect(captured.at(-1)).toBe(document.body);
    } finally {
      fullscreenSpy.mockRestore();
      theater.remove();
      await settle(() => root.unmount());
    }
  });
});
