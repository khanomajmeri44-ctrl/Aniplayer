// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { WatchSidebar } from "./WatchPageDetails";

afterEach(() => vi.unstubAllGlobals());

it("requests actual playback when a playable episode is selected", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  function Destination() { return createElement("output", null, useLocation().search); }
  try {
    await act(async () => { root.render(createElement(MemoryRouter, null,
      createElement(WatchSidebar, {
        bangumiId: 77, episode: 1,
        episodes: [{ episode: 2, file: 3, name: "第二集", status: "complete", playable: true }],
        seriesEntries: [], seriesKey: "", installmentLabel: "正片", roomRole: null,
        softFullscreen: false, watchProgress: {}, episodesReady: true,
        staffError: null, staffPending: false, staffRefetch: () => undefined,
        castError: null, castPending: false, castRefetch: () => undefined,
        onPreferences: () => undefined, onSelectPerson: () => undefined,
      }), createElement(Destination))); await Promise.resolve(); });
    const button = host.querySelector<HTMLButtonElement>(".watch-episode-grid button")!;
    await act(async () => { button.click(); await Promise.resolve(); });
    const target = new URLSearchParams(host.querySelector("output")!.textContent);
    expect(target.get("bangumi_id")).toBe("77");
    expect(target.get("episode")).toBe("2");
    expect(target.get("file")).toBe("3");
    expect(target.get("autoplay")).toBe("1");
    expect(button.dataset.middleHref).toBe(`/watch${host.querySelector("output")!.textContent}`);
  } finally {
    await act(async () => { root.unmount(); await Promise.resolve(); });
    host.remove();
  }
});

it("shows distinct installment titles for nonsequential IDs and highlights the current installment", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  try {
    await act(async () => {
      root.render(createElement(MemoryRouter, null, createElement(WatchSidebar, {
        bangumiId: 1000000290, episode: 11, episodes: [], roomRole: null,
        seriesEntries: [
          { id: 1000000289, title: "天降之物", kind: "tv", season: 1, arc: "", label: "第 1 季", landed_count: 14, expected_count: 14 },
          { id: 1000000290, title: "天降之物f", kind: "tv", season: 1, arc: "", label: "第 1 季", landed_count: 12, expected_count: 12 },
          { id: 1000000292, title: "天降之物 计时的悲伤女神", kind: "movie", season: 1, arc: "", label: "剧场版", landed_count: 1, expected_count: 1 },
        ],
        seriesKey: "sora", installmentLabel: "第 1 季", softFullscreen: false, watchProgress: {}, episodesReady: true,
        staffError: null, staffPending: false, staffRefetch: () => undefined,
        castError: null, castPending: false, castRefetch: () => undefined,
        onPreferences: () => undefined, onSelectPerson: () => undefined,
      })));
      await Promise.resolve();
    });
    const tabs = [...host.querySelectorAll<HTMLButtonElement>(".watch-episode-tabs button")];
    expect(tabs.map(button => button.textContent)).toEqual([
      "第 1 季 · 天降之物", "第 1 季 · 天降之物f", "剧场版",
    ]);
    expect(tabs.filter(button => button.classList.contains("active"))).toEqual([tabs[1]]);
  } finally {
    await act(async () => { root.unmount(); await Promise.resolve(); });
    host.remove();
  }
});

it("marks only the TV entry active when a special shares its episode number", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  try {
    await act(async () => { root.render(createElement(MemoryRouter, null,
      createElement(WatchSidebar, {
        bangumiId: 77, episode: 1,
        episodes: [
          { episode: 1, file: 0, name: "第一集", status: "complete", playable: true, kind: "tv" },
          { episode: 1, file: 1, name: "特别篇", status: "complete", playable: false, kind: "sp" },
        ],
        seriesEntries: [], seriesKey: "", installmentLabel: "正片", roomRole: null,
        softFullscreen: false, watchProgress: {}, episodesReady: true,
        staffError: null, staffPending: false, staffRefetch: () => undefined,
        castError: null, castPending: false, castRefetch: () => undefined,
        onPreferences: () => undefined, onSelectPerson: () => undefined,
      }))); await Promise.resolve(); });
    const buttons = [...host.querySelectorAll<HTMLButtonElement>(".watch-episode-grid button")];
    expect(buttons).toHaveLength(2);
    expect(buttons[0].classList.contains("active")).toBe(true);
    expect(buttons[1].classList.contains("active")).toBe(false);
  } finally {
    await act(async () => { root.unmount(); await Promise.resolve(); });
    host.remove();
  }
});

it("requests card-sized avatars while retaining role hover and full-size person navigation", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const avatar = "/api/v1/media/image?purpose=bangumi&url=https%3A%2F%2Flain.bgm.tv%2Fpic%2Fcrt%2Fl%2Fportrait.jpg";
  const role = "/api/v1/media/image?purpose=bangumi&url=https%3A%2F%2Flain.bgm.tv%2Fpic%2Fcrt%2Fl%2Frole.png";
  const host = document.createElement("div"); document.body.append(host);
  const root = createRoot(host);
  try {
    await act(async () => { root.render(createElement(MemoryRouter, null,
      createElement(WatchSidebar, {
        bangumiId: 77, episode: 1, episodes: [], seriesEntries: [], seriesKey: "", installmentLabel: "正片",
        roomRole: null, softFullscreen: false, watchProgress: {}, episodesReady: true,
        staffData: { ok: true, state: "ready", items: [{ id: 1, name: "原作", avatar, credits: [] }] },
        castData: { ok: true, state: "ready", items: [{ id: 2, name: "演员", avatar, roles: [{ id: 3, name: "角色", avatar: role }] }] },
        staffError: null, staffPending: false, staffRefetch: () => undefined,
        castError: null, castPending: false, castRefetch: () => undefined,
        onPreferences: () => undefined, onSelectPerson: () => undefined,
      }))); await Promise.resolve(); });
    const images = Array.from(host.querySelectorAll("img"));
    expect(images).toHaveLength(3);
    for (const image of images) {
      const url = new URL(image.getAttribute("src")!, "https://aniplayer.invalid");
      expect(url.searchParams.get("size")).toBe("192");
      expect(url.searchParams.get("purpose")).toBe("bangumi");
      expect(url.searchParams.get("url")).toMatch(/^https:\/\/lain.bgm.tv\/pic\/crt\/l\//);
    }
    expect(host.querySelector('.cast-actor-avatar')?.closest("button")?.dataset.middleHref).toBe("/people/2");
    await act(async () => { host.querySelector('.cast-role-avatar')!.dispatchEvent(new Event("load")); await Promise.resolve(); });
    expect(host.querySelector('.cast-avatar-swap')?.classList.contains("is-ready")).toBe(true);
  } finally {
    await act(async () => { root.unmount(); await Promise.resolve(); }); host.remove();
  }
});

it("preserves host watch-room id when navigating sidebar episodes", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  function Destination() { return createElement("output", null, useLocation().search); }
  try {
    await act(async () => { root.render(createElement(MemoryRouter, null,
      createElement(WatchSidebar, {
        bangumiId: 77, episode: 1,
        episodes: [{ episode: 2, file: 0, name: "第二集", status: "complete", playable: true }],
        seriesEntries: [], seriesKey: "", installmentLabel: "正片", roomRole: "host", roomId: "room-xyz",
        softFullscreen: false, watchProgress: {}, episodesReady: true,
        staffError: null, staffPending: false, staffRefetch: () => undefined,
        castError: null, castPending: false, castRefetch: () => undefined,
        onPreferences: () => undefined, onSelectPerson: () => undefined,
      }), createElement(Destination))); await Promise.resolve(); });
    const button = host.querySelector<HTMLButtonElement>(".watch-episode-grid button")!;
    await act(async () => { button.click(); await Promise.resolve(); });
    const target = new URLSearchParams(host.querySelector("output")!.textContent);
    expect(target.get("bangumi_id")).toBe("77");
    expect(target.get("episode")).toBe("2");
    expect(target.get("room")).toBe("room-xyz");
  } finally {
    await act(async () => { root.unmount(); await Promise.resolve(); });
    host.remove();
  }
});
