// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { VideoColorPanel } from "./VideoColorPanel";
import { AudioEffectsPanel } from "./AudioEffectsPanel";
import { DEFAULT_VIDEO_COLOR } from "../../lib/videoColor";
import { DEFAULT_AUDIO_EFFECTS } from "../../lib/audioEffects";

async function settle(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}

it("色彩面板: 滑杆变更回传, 重置回默认", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const onChange = vi.fn();
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await settle(() => root.render(<VideoColorPanel settings={{ saturation: 100, brightness: 100, contrast: 100 }} onChange={onChange} onClose={() => {}} />));
    const sliders = Array.from(document.querySelectorAll("input[type=range]"));
    expect(sliders).toHaveLength(3);
    await settle(() => {
      // 受控 input: 原型原生 value setter(仓库测试既有单行链式先例, 绕开
      // React 只读值追踪且不触发 unbound-method)。
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(sliders[0] as HTMLInputElement, "150");
      sliders[0].dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(onChange).toHaveBeenLastCalledWith({ saturation: 150, brightness: 100, contrast: 100 });
    const reset = Array.from(document.querySelectorAll("button")).find((button) => button.textContent === "重置")!;
    await settle(() => reset.click());
    expect(onChange).toHaveBeenLastCalledWith(DEFAULT_VIDEO_COLOR);
  } finally { await settle(() => root.unmount()); }
});

it("音效面板: 增益/eq/预设/重置回传", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const onChange = vi.fn();
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await settle(() => root.render(<AudioEffectsPanel settings={{ gain: 1, eq: [...DEFAULT_AUDIO_EFFECTS.eq] }} onChange={onChange} onClose={() => {}} />));
    // 1 增益 + 10 EQ 段。
    const sliders = Array.from(document.querySelectorAll("input[type=range]"));
    expect(sliders).toHaveLength(11);
    await settle(() => {
      // 受控 input: 原型原生 value setter(仓库测试既有单行链式先例, 绕开
      // React 只读值追踪且不触发 unbound-method)。
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(sliders[0] as HTMLInputElement, "150");
      sliders[0].dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ gain: 1.5 }));
    const vocal = Array.from(document.querySelectorAll("button")).find((button) => button.textContent === "人声增强")!;
    await settle(() => vocal.click());
    const last = onChange.mock.calls.at(-1)![0] as { eq: number[] };
    expect(last.eq[4]).toBe(4);
    const reset = Array.from(document.querySelectorAll("button")).find((button) => button.textContent === "重置")!;
    await settle(() => reset.click());
    expect(onChange).toHaveBeenLastCalledWith({ gain: 1, eq: Array(10).fill(0) });
  } finally { await settle(() => root.unmount()); }
});
