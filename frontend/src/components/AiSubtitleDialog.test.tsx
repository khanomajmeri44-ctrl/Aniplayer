// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import AiSubtitleDialog, { formatEtaRange } from "./AiSubtitleDialog";
import type { AiSubsStatus } from "../types";

let root: Root | null = null;
let host: HTMLDivElement;
let client: QueryClient | null = null;
const calls: Array<{ path: string; init?: RequestInit }> = [];
let statusPayload: AiSubsStatus;
let submitStatus: number;

const jsonResponse = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });

const defaultStatus = (): AiSubsStatus => ({
  ok: true, enabled: true, configured: true, duration: 1420,
  tracks: [{ index: 1, language: "jpn", label: "日语（Main）" }],
  default_track_index: 1, ambiguous_track: false,
  active_job: null, recent_job: null, existing: [],
  estimate: { min_seconds: 180, max_seconds: 360, basis: "history" },
});

async function flush(rounds = 4) {
  for (let index = 0; index < rounds; index += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  }
}

function renderDialog(props: Partial<Parameters<typeof AiSubtitleDialog>[0]> = {}) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  root.render(createElement(
    QueryClientProvider, { client },
    createElement(MemoryRouter, {},
      createElement(AiSubtitleDialog, {
        bangumiId: 7, episode: 1, file: 0,
        onClose: () => undefined,
        onSubtitleReady: () => undefined,
        onRefreshCatalog: () => Promise.resolve(undefined),
        ...props,
      })),
  ));
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  calls.length = 0;
  submitStatus = 200;
  statusPayload = defaultStatus();
  vi.stubGlobal("fetch", vi.fn((path: string, init?: RequestInit) => {
    calls.push({ path: String(path), init });
    if (String(path).startsWith("/api/v1/aisubs/status")) return jsonResponse(statusPayload);
    if (String(path).startsWith("/api/v1/aisubs/submit")) {
      if (submitStatus !== 200) return jsonResponse({ detail: { message: "该集字幕正在生成中", code: "active_exists" } }, submitStatus);
      return jsonResponse({ ok: true, created: true, job: { id: "job-1" } });
    }
    return jsonResponse({ ok: true });
  }));
});

afterEach(() => {
  act(() => { root?.unmount(); });
  host?.remove();
  client?.clear();
  vi.unstubAllGlobals();
});

it("格式化预计时间范围并拒绝伪造精度", () => {
  expect(formatEtaRange({ min_seconds: 180, max_seconds: 360 })).toBe("约 3–6 分钟");
  expect(formatEtaRange({ min_seconds: 240, max_seconds: 240 })).toBe("约 4 分钟");
  expect(formatEtaRange(null)).toBe("预计时间计算中");
  expect(formatEtaRange({})).toBe("预计时间计算中");
});

it("展示音轨信息与生成入口, 提交后显示成功反馈与查看任务", async () => {
  renderDialog();
  await flush();
  expect(document.body.textContent).toContain("AI 生成字幕");
  expect(document.body.textContent).toContain("音轨时长 24 分钟");
  expect(document.body.textContent).toContain("约 3–6 分钟");
  const submit = Array.from(document.querySelectorAll("button")).find((button) => button.textContent?.includes("生成双语字幕"));
  expect(submit).toBeTruthy();
  act(() => { submit!.click(); });
  await flush();
  expect(document.body.textContent).toContain("AI 字幕任务已提交");
  expect(document.body.textContent).toContain("正在后台生成双语字幕");
  const toTasks = Array.from(document.querySelectorAll("button")).find((button) => button.textContent?.includes("查看任务"));
  expect(toTasks).toBeTruthy();
  const submitted = calls.find((call) => call.path.includes("/api/v1/aisubs/submit"));
  expect(submitted).toBeTruthy();
  expect(typeof submitted?.init?.body === "string" ? submitted.init.body : "").toContain("\"track_index\":1");
});

it("已有 AI 字幕时提供直接加载与重新生成, 不默认重复计费", async () => {
  statusPayload = { ...defaultStatus(), existing: [{ id: "sub-1", name: "Test - 01.AI.chs&jpn.ass" }] };
  renderDialog();
  await flush();
  expect(document.body.textContent).toContain("这一集已有 AI 字幕");
  const load = Array.from(document.querySelectorAll("button")).find((button) => button.textContent?.includes("加载已有字幕"));
  expect(load).toBeTruthy();
  // 默认界面没有先出现「重新生成」的提交调用。
  expect(calls.some((call) => call.path.includes("/submit"))).toBe(false);
});

it("正在生成中时切换为进度视图而不是重复创建任务", async () => {
  statusPayload = {
    ...defaultStatus(),
    active_job: { id: "job-live", type: "ai_subtitle", status: "running", percent: 42, title: "AI 字幕 · 测试",
      message: "正在识别音频：第 2 / 3 段", aisubs: { stage: { label: "语音识别" } } },
  };
  renderDialog();
  await flush();
  expect(document.body.textContent).toContain("该集字幕正在生成中");
  expect(document.body.textContent).toContain("正在识别音频");
  expect(document.body.textContent).toContain("当前阶段：语音识别");
  expect(calls.some((call) => call.path.includes("/submit"))).toBe(false);
});

it("提交冲突(409)时展示后端的具体原因", async () => {
  submitStatus = 409;
  renderDialog();
  await flush();
  const submit = Array.from(document.querySelectorAll("button")).find((button) => button.textContent?.includes("生成双语字幕"));
  act(() => { submit!.click(); });
  await flush();
  expect(document.body.textContent).toContain("该集字幕正在生成中");
  expect(document.body.textContent).not.toContain("HTTP 409");
});

it("特别集的音轨状态和字幕任务使用同一集别", async () => {
  renderDialog({ episodeKind: "sp" });
  await flush();
  expect(calls.some(({ path }) => path.includes("/status?") && path.includes("episode_kind=sp"))).toBe(true);
  const start = Array.from(document.querySelectorAll("button")).find((button) => button.textContent?.includes("生成双语字幕"));
  expect(start).toBeDefined();
  act(() => start?.click());
  await flush();
  const post = calls.find(({ path }) => path.endsWith("/submit"));
  expect(JSON.parse(typeof post?.init?.body === "string" ? post.init.body : "")).toMatchObject({ episode_kind: "sp", track_index: 1 });
});
