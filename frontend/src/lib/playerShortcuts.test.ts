// @vitest-environment happy-dom
import { describe, expect, it } from "vitest";
import { isShortcutInput, PLAYER_SEEK_STEP, queuedShortcutSeekTarget, shortcutSeekTarget, shortcutVolume } from "./playerShortcuts";

describe("player keyboard shortcuts", () => {
  it("seeks three seconds per arrow press without leaving the media bounds", () => {
    expect(PLAYER_SEEK_STEP).toBe(3);
    expect(shortcutSeekTarget(30, 120, PLAYER_SEEK_STEP)).toBe(33);
    expect(shortcutSeekTarget(5, 120, -PLAYER_SEEK_STEP)).toBe(2);
    expect(shortcutSeekTarget(118, 120, PLAYER_SEEK_STEP)).toBe(120);
  });

  it("accumulates rapid shortcut seeks before committing playback", () => {
    const first = queuedShortcutSeekTarget(null, 30, 120, PLAYER_SEEK_STEP);
    const second = queuedShortcutSeekTarget(first, 30, 120, PLAYER_SEEK_STEP);
    const third = queuedShortcutSeekTarget(second, 30, 120, -PLAYER_SEEK_STEP);
    expect([first, second, third]).toEqual([33, 36, 33]);
  });

  it("changes volume in stable five-percent steps", () => {
    expect(shortcutVolume(0.5, 0.05)).toBe(0.55);
    expect(shortcutVolume(0.02, -0.05)).toBe(0);
    expect(shortcutVolume(0.98, 0.05)).toBe(1);
  });

  it("keeps shortcuts alive while a player button holds focus", () => {
    // 回归：button 曾在排除列表里，点击全屏/播放后焦点留在按钮上——空格
    // 不再暂停，反而触发浏览器原生「激活焦点按钮」反复切全屏。
    const button = document.createElement("button");
    expect(isShortcutInput(button)).toBe(false);
    // 输入类焦点仍排除：空格要打字、下拉要展开，快捷键不得劫持。
    for (const tag of ["input", "textarea", "select"]) {
      expect(isShortcutInput(document.createElement(tag))).toBe(true);
    }
    const editable = document.createElement("div");
    editable.setAttribute("contenteditable", "true");
    expect(isShortcutInput(editable)).toBe(true);
    expect(isShortcutInput(document.createElement("div"))).toBe(false);
    // 排除包含按钮内部的元素（按钮里嵌图标/span 时焦点可能落在子元素）。
    const inner = document.createElement("span");
    button.appendChild(inner);
    expect(isShortcutInput(inner)).toBe(false);
    const inputChild = document.createElement("input");
    const label = document.createElement("label");
    label.appendChild(inputChild);
    expect(isShortcutInput(inputChild)).toBe(true);
  });
});
