// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SubtitleStyleEditor } from "./SubtitleStyleEditor";
import { DEFAULT_SUBTITLE_STYLE } from "../lib/subtitleStyle";

let root: Root;
let host: HTMLDivElement;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => {
    await Promise.resolve();
    root.unmount();
  });
  host.remove();
  vi.unstubAllGlobals();
});

it("switches presets, expands custom controls, updates colors/edges, and resets cleanly", () => {
  const onChange = vi.fn();
  const onReset = vi.fn();
  const onRequestFonts = vi.fn();

  act(() => {
    root.render(
      <SubtitleStyleEditor
        variant="compact"
        style={DEFAULT_SUBTITLE_STYLE}
        onChange={onChange}
        onReset={onReset}
        onRequestFonts={onRequestFonts}
        fonts={[{ id: "0123456789abcdef", name: "custom.ttf", family: "测试字幕体", format: "ttf", source: "uploaded", url: "/fonts/custom.ttf" }]}
      />,
    );
  });

  // Live bilingual preview is present
  expect(host.querySelector('[aria-label="字幕样式实时预览"]')?.textContent).toContain("这正是我们寻找的星空");

  // Click curated preset "暖黄电影"
  const warmBtn = Array.from(host.querySelectorAll("button")).find((btn) => btn.textContent?.includes("暖黄电影"));
  expect(warmBtn).toBeTruthy();
  act(() => { warmBtn!.click(); });
  expect(onChange).toHaveBeenCalledWith(expect.objectContaining({
    preset: "warm_gold",
    text_color: "#FFE89E",
  }));

  // Expand custom drawer -> requests font catalog and shows tabs
  const expandBtn = host.querySelector<HTMLButtonElement>(".sub-style-expand-btn");
  expect(expandBtn).toBeTruthy();
  act(() => { expandBtn!.click(); });
  expect(onRequestFonts).toHaveBeenCalledOnce();

  // Switch to "文字与描边" tab and click a swatch -> flips preset to "custom"
  const textTab = Array.from(host.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
    .find((btn) => btn.textContent?.includes("文字与描边"));
  expect(textTab).toBeTruthy();
  act(() => { textTab!.click(); });
  const sakuraSwatch = host.querySelector<HTMLButtonElement>('button[aria-label="文字颜色：樱花粉"]');
  expect(sakuraSwatch).toBeTruthy();
  act(() => { sakuraSwatch!.click(); });
  expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({
    preset: "custom",
    text_color: "#FFD8E8",
  }));

  // Reset button invokes onReset
  const resetBtn = host.querySelector<HTMLButtonElement>(".sub-style-reset-btn");
  expect(resetBtn).toBeTruthy();
  act(() => { resetBtn!.click(); });
  expect(onReset).toHaveBeenCalledOnce();

  // Switch track to OP -> preview updates to OP lyric & shows separate OP controls
  const opTrackTab = Array.from(host.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
    .find((btn) => btn.textContent?.includes("OP 片头曲"));
  expect(opTrackTab).toBeTruthy();
  act(() => { opTrackTab!.click(); });
  expect(host.querySelector('[aria-label="字幕样式实时预览"]')?.textContent).toContain("最初亦是最后的祈愿");

  // Toggle OP display position to bottom and left-vertical, plus translation italic
  const bottomPosBtn = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
    .find((btn) => btn.textContent?.trim() === "底部");
  expect(bottomPosBtn).toBeTruthy();
  act(() => { bottomPosBtn!.click(); });
  expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({
    op_style: expect.objectContaining({ position: "bottom" }),
  }));

  const leftVertBtn = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
    .find((btn) => btn.textContent?.trim() === "靠左（竖着）");
  expect(leftVertBtn).toBeTruthy();
  act(() => { leftVertBtn!.click(); });
  expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({
    op_style: expect.objectContaining({ position: "left-vertical" }),
  }));

  const transItalicBtn = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
    .find((btn) => btn.textContent?.includes("翻译斜体"));
  expect(transItalicBtn).toBeTruthy();
  act(() => { transItalicBtn!.click(); });
  expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({
    op_style: expect.objectContaining({ italic_translation: true }),
  }));

  // Switch preview backdrop to "霓虹" and scene to "多人"
  const neonBtn = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
    .find((btn) => btn.textContent?.includes("霓虹"));
  expect(neonBtn).toBeTruthy();
  act(() => { neonBtn!.click(); });
  expect(host.querySelector(".sub-style-preview-stage.neon")).toBeTruthy();

  const multiBtn = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
    .find((btn) => btn.textContent?.trim() === "多人");
  expect(multiBtn).toBeTruthy();
  act(() => { multiBtn!.click(); });
  expect(host.querySelector(".ani-ai-sub-dialogue-anchor.is-multi")?.textContent).toContain("等一下，听我说完！");
});
