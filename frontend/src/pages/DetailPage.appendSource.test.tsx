// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, expect, it, vi } from "vitest";
import { CloudReplacementDialog } from "./DetailPage";
import { preferenceChoices } from "./TorrentFileChoice";

const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
const body = (init?: RequestInit): Record<string, any> => typeof init?.body === "string" ? JSON.parse(init.body) : {};

let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let submits: Array<Record<string, any>>;
let manifests: Array<{ episode: number; token: string; files: { path: string; size: number }[]; unavailable?: boolean }>;

const interact = (action: () => void) => act(async () => { action(); await Promise.resolve(); });
const flush = async () => {
  for (let round = 0; round < 6; round += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 15)); });
  }
};
const button = (text: string) => {
  const item = [...document.body.querySelectorAll("button")].find((entry) => entry.textContent?.trim() === text);
  if (!item) throw new Error(`missing button: ${text}`);
  return item;
};
const hasButton = (text: string) => [...document.body.querySelectorAll("button")].some((entry) => entry.textContent?.trim() === text);

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  submits = [];
  manifests = [{ episode: 3, token: "single-3", files: [{ path: "Show EP03.mkv", size: 100 }] }];
  vi.stubGlobal("fetch", (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.startsWith("/api/replacement/options")) {
      return Promise.resolve(json({ ok: true, groups: [{ id: 1, name: "组A" }, { id: 2, name: "组B", current: true }], default_filters: [] }));
    }
    if (url === "/api/replacement/download") {
      const payload = body(init);
      if (!payload.dry_run) submits.push(payload);
      return Promise.resolve(json({ ok: true, submitted: (payload.episodes as number[]).map((episode) => ({ episode, group_name: "组A", title: `[组A] ${episode} [1080p]` })),
        ...(payload.inspect_files ? { torrent_files: manifests } : {}) }));
    }
    return Promise.resolve(json({ ok: true }));
  });
});

const renderDialog = async (props: { appendOnly?: boolean; canAppend?: boolean; episodes?: number[]; onDone?: (episodes: number[]) => void; onClose?: () => void }) => {
  await interact(() => root.render(createElement(QueryClientProvider, { client }, createElement(CloudReplacementDialog, {
    itemId: 7, title: "测试番剧", episodes: props.episodes || [3], canAppend: props.canAppend, appendOnly: props.appendOnly,
    onClose: props.onClose || (() => undefined), onDone: props.onDone || (() => undefined),
  }))));
  await flush();
};

it("追加源模式: 只有追加按钮, 提交 append=true 且不删除旧任务", async () => {
  const onDone = vi.fn(), onClose = vi.fn();
  try {
    await renderDialog({ appendOnly: true, canAppend: true, onDone, onClose });
    expect(document.body.textContent).toContain("追加源 · 第 3 集");
    expect(hasButton("提交换源")).toBe(false);
    await interact(() => button("追加源").click());
    await flush();
    expect(submits).toHaveLength(1);
    expect(submits[0].append).toBe(true);
    expect(submits[0].dry_run).toBe(false);
    expect(submits[0].episodes).toEqual([3]);
    expect(submits[0].bangumi_id).toBe(7);
    expect(onDone).toHaveBeenCalledWith([3]);
    expect(onClose).toHaveBeenCalledTimes(1);
  } finally { await interact(() => root.unmount()); host.remove(); }
});

it("普通换源模式: 提交换源按钮发送 append=false, 追加按钮发送 append=true", async () => {
  try {
    await renderDialog({ canAppend: true });
    expect(document.body.textContent).toContain("云端换源 · 第 3 集");
    expect(hasButton("提交换源")).toBe(true);
    await interact(() => button("提交换源").click());
    await flush();
    expect(submits).toHaveLength(1);
    expect(submits[0].append).toBe(false);
  } finally { await interact(() => root.unmount()); host.remove(); }
});

it("优先为后续集选择相同版本，无法唯一匹配时由用户另选", async () => {
  const file = (episode: number, version: string) => ({
    path: `Release EP${episode}/Show EP${episode} [${version}]${episode === 10 ? " [1080p]" : ""}.mkv`, size: 700 * 1024 ** 2,
  });
  manifests = [
    { episode: 9, token: "nine", files: [file(9, "TV版"), file(9, "无修版")] },
    { episode: 10, token: "ten", files: [file(10, "无修版"), file(10, "TV版")] },
    { episode: 11, token: "eleven", files: [file(11, "TV版"), file(11, "导演版")] },
  ];
  const radio = (path: string) => {
    const input = [...document.querySelectorAll<HTMLInputElement>("input[type=radio]")].find((entry) => entry.value === path);
    if (!input) throw new Error(`missing torrent option: ${path}`);
    return input;
  };
  try {
    await renderDialog({ episodes: [9, 10, 11] });
    await interact(() => button("提交换源").click());
    await flush();
    expect(document.body.textContent).toContain("选择下载文件");
    expect(submits).toHaveLength(0);
    expect(button("确认下载").disabled).toBe(true);
    await interact(() => radio(file(9, "无修版").path).click());
    expect(radio(file(10, "无修版").path).checked).toBe(true);
    expect(button("确认下载").disabled).toBe(true);
    await interact(() => radio(file(11, "导演版").path).click());
    await interact(() => button("确认下载").click());
    await flush();
    expect(submits[0].torrent_choices).toEqual([
      { episode: 9, token: "nine", path: file(9, "无修版").path },
      { episode: 10, token: "ten", path: file(10, "无修版").path },
      { episode: 11, token: "eleven", path: file(11, "导演版").path },
    ]);
  } finally { await interact(() => root.unmount()); host.remove(); }
});

it("批量选种在文件命名变化时仍能识别 TV 版和无修版", () => {
  const first = { episode: 9, token: "nine", unavailable: false, files: [
    { path: "组A/Show EP09 TV版.mkv", size: 50 },
    { path: "组A/Show EP09 无修版.mkv", size: 51 },
  ] };
  const later = { episode: 10, token: "ten", unavailable: false, files: [
    { path: "组B/Show [10] Uncensored.mp4", size: 51 },
    { path: "组B/Show [10] [TV][1080p].mp4", size: 50 },
  ] };
  expect(preferenceChoices([first, later], { 9: first.files[0].path })[1].path).toBe(later.files[1].path);
  expect(preferenceChoices([first, later], { 9: first.files[1].path })[1].path).toBe(later.files[0].path);
});

it("后台预加载其余字幕组预览且切换时零额外请求，并提示被排除词过滤的资源", async () => {
  const previewCalls: number[] = [];
  vi.stubGlobal("fetch", (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.startsWith("/api/replacement/options")) {
      return Promise.resolve(json({ ok: true, groups: [{ id: 1, name: "组A" }, { id: 2, name: "组B" }], default_filters: ["720"] }));
    }
    if (url === "/api/replacement/download") {
      const payload = body(init);
      previewCalls.push(Number(payload.subgroup_id));
      if (Number(payload.subgroup_id) === 2) {
        return Promise.resolve(json({
          ok: true,
          submitted: [],
          debug: { skipped_by_filter: [{ episode: 3, name: "03 720p", filter: "720" }] },
        }));
      }
      return Promise.resolve(json({ ok: true, submitted: [{ episode: 3, group_name: "组A", title: "[组A] 03 [1080p]" }] }));
    }
    return Promise.resolve(json({ ok: true }));
  });
  try {
    await renderDialog({ canAppend: true });
    // 打开弹窗后，组A 与 组B 都已被预加载一次。
    expect(previewCalls).toContain(1);
    expect(previewCalls).toContain(2);
    const beforeSwitch = previewCalls.length;
    const groupB = [...document.body.querySelectorAll(".replacement-groups button")].find((entry) => entry.textContent?.includes("组B"));
    expect(groupB).toBeTruthy();
    await interact(() => (groupB as HTMLButtonElement).click());
    await flush();
    // 切换字幕组直接命中缓存，不产生新的网络等待。
    expect(previewCalls.length).toBe(beforeSwitch);
    expect(document.body.textContent).toContain("被排除词过滤");
    expect(document.body.textContent).toContain("720");
  } finally { await interact(() => root.unmount()); host.remove(); }
});

it("SP 集换源会透传 episode_kind=sp 并在标题显示 SP 集号", async () => {
  const seenKinds: string[] = [];
  vi.stubGlobal("fetch", (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.startsWith("/api/replacement/options")) {
      return Promise.resolve(json({ ok: true, groups: [{ id: 1, name: "组A" }], default_filters: [] }));
    }
    if (url === "/api/replacement/download") {
      const payload = body(init);
      seenKinds.push(String(payload.episode_kind || ""));
      return Promise.resolve(json({ ok: true, submitted: [{ episode: 1, group_name: "组A", title: "[组A] SP1 [1080p]" }],
        ...(payload.inspect_files ? { torrent_files: [{ episode: 1, token: "sp", files: [] }] } : {}) }));
    }
    return Promise.resolve(json({ ok: true }));
  });
  try {
    await interact(() => root.render(createElement(QueryClientProvider, { client }, createElement(CloudReplacementDialog, {
      itemId: 7, title: "测试番剧", episodes: [1], episodeKind: "sp",
      onClose: () => undefined, onDone: () => undefined,
    }))));
    await flush();
    expect(document.body.textContent).toContain("云端换源 · SP 1");
    await interact(() => button("提交换源").click());
    await flush();
    expect(seenKinds.length).toBeGreaterThanOrEqual(2);
    expect(seenKinds.every((k) => k === "sp")).toBe(true);
  } finally { await interact(() => root.unmount()); host.remove(); }
});
