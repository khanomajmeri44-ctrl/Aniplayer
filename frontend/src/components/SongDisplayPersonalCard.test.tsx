// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SongDisplayPersonalCard } from "./SongDisplayPersonalCard";

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("SongDisplayPersonalCard", () => {
  it("renders nothing when admin has not enabled acoustic recognition", () => {
    act(() => {
      root.render(
        createElement(SongDisplayPersonalCard, {
          preferences: {},
          onPreferences: vi.fn(),
          acousticEnabled: false,
          songRecognizeEnabled: false,
        }),
      );
    });
    expect(host.querySelector("#personal-song-badge")).toBeNull();
    expect(host.textContent).toBe("");
  });

  it("shows only OP/ED/insert display toggle when admin enabled acoustic scan without song recognition", () => {
    act(() => {
      root.render(
        createElement(SongDisplayPersonalCard, {
          preferences: {},
          onPreferences: vi.fn(),
          acousticEnabled: true,
          songRecognizeEnabled: false,
        }),
      );
    });
    expect(host.querySelector("#personal-song-badge")).not.toBeNull();
    expect(host.textContent).toContain("开启 OP / ED / 剧中曲显示");
    expect(host.querySelector('input[aria-label="右上角气泡持续时间"]')).toBeNull();
  });

  it("defaults bubble duration to 10s and supports free adjustment from 5s to never auto-dismiss (0)", () => {
    const onPreferences = vi.fn();
    act(() => {
      root.render(
        createElement(SongDisplayPersonalCard, {
          preferences: {},
          onPreferences,
          acousticEnabled: true,
          songRecognizeEnabled: true,
        }),
      );
    });
    expect(host.textContent).toContain("10 秒（默认）");

    // Click "不自动消失" quick pill -> saves 0 immediately
    const neverBtn = [...host.querySelectorAll<HTMLButtonElement>(".song-duration-pill")]
      .find((btn) => btn.textContent === "不自动消失")!;
    act(() => { neverBtn.click(); });
    expect(onPreferences).toHaveBeenCalledWith({ song_badge_duration_sec: 0 });
    expect(host.textContent).toContain("不自动消失");

    // Click "5 秒" quick pill -> saves 5 immediately
    const fiveBtn = [...host.querySelectorAll<HTMLButtonElement>(".song-duration-pill")]
      .find((btn) => btn.textContent === "5 秒")!;
    act(() => { fiveBtn.click(); });
    expect(onPreferences).toHaveBeenCalledWith({ song_badge_duration_sec: 5 });

    // Toggle main switch off -> saves song_badge_enabled: false
    const toggleBtn = host.querySelector<HTMLButtonElement>(".theme-minimal-card")!;
    act(() => { toggleBtn.click(); });
    expect(onPreferences).toHaveBeenCalledWith({ song_badge_enabled: false });
  });
});
