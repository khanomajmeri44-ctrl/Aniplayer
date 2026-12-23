// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import TasksPage, { aiSubtitleJob } from "./TasksPage";
import type { Job } from "../types";

let root: Root | null = null;
let host: HTMLDivElement;
let client: QueryClient | null = null;
const calls: Array<{ path: string; init?: RequestInit }> = [];
let jobsPayload: { ok: boolean; jobs: Job[] };

const jsonResponse = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });

async function flush(rounds = 4) {
  for (let index = 0; index < rounds; index += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  }
}

function renderPage() {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  root.render(createElement(
    QueryClientProvider, { client },
    createElement(MemoryRouter, { initialEntries: ["/tasks"] }, createElement(TasksPage, { userId: "u1" })),
  ));
}

const runningJob: Job = {
  id: "ai-1", type: "ai_subtitle", status: "running", percent: 34,
  title: "AI 字幕 · 测试番剧 第 1 集", message: "正在识别音频：第 2 / 3 段",
  created_at: "2026-10-18T01:00:00+08:00",
  aisubs: {
    media: { title: "测试番剧", episode_label: "第 1 集" },
    track: { index: 1, label: "日语" },
    audio_seconds: 1420, cue_count: null, usage_seconds: 600, cost_usd: 0.016,
    stage: { key: "asr", label: "语音识别", status: "running" },
    stages: [
      { key: "queue", label: "等待处理", status: "success" },
      { key: "probe", label: "读取媒体与检查音轨", status: "success" },
      { key: "extract", label: "提取与预处理音频", status: "success" },
      { key: "asr", label: "语音识别", status: "running", detail: "第 2 / 3 段完成" },
      { key: "translate", label: "小寻分批翻译", status: "pending" },
    ],
    eta: { min_seconds: 240, max_seconds: 480, basis: "live" },
  },
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  calls.length = 0;
  jobsPayload = { ok: true, jobs: [runningJob] };
  vi.stubGlobal("fetch", vi.fn((path: string, init?: RequestInit) => {
    calls.push({ path: String(path), init });
    if (String(path).startsWith("/api/v1/jobs")) return jsonResponse(jobsPayload);
    if (String(path).startsWith("/api/v1/aisubs/retry")) return jsonResponse({ ok: true, job: { id: "ai-2" } });
    return jsonResponse({ ok: true });
  }));
});

afterEach(() => {
  act(() => { root?.unmount(); });
  host?.remove();
  client?.clear();
  vi.unstubAllGlobals();
});

it("aiSubtitleJob 只对 AI 字幕任务生效", () => {
  expect(aiSubtitleJob({ type: "ai_subtitle" })).toBe(true);
  expect(aiSubtitleJob({ type: "subscribe" })).toBe(false);
  expect(aiSubtitleJob({ type: "agent_download" })).toBe(false);
});

it("运行中的任务显示阶段时间线、实时说明与预计剩余时间", async () => {
  renderPage();
  await flush();
  const text = document.body.textContent || "";
  expect(text).toContain("AI 字幕 · 测试番剧 第 1 集");
  expect(text).toContain("等待处理");
  expect(text).toContain("读取媒体与检查音轨");
  expect(text).toContain("语音识别");
  expect(text).toContain("第 2 / 3 段完成");
  expect(text).toContain("预计剩余 约 4–8 分钟");
  // 运行中不提供重试, 提供取消。
  expect(text).not.toContain("正在重试");
});

it("已完成任务不再把残留的 queue 阶段显示为等待处理", async () => {
  jobsPayload = {
    ok: true,
    jobs: [{
      ...runningJob,
      status: "succeeded",
      percent: 100,
      message: "双语字幕已生成：481 条字幕 · 识别 1426.0 秒音频",
      completed_at: "2026-11-06T01:53:00+08:00",
      aisubs: {
        ...runningJob.aisubs!,
        cue_count: 481,
        usage_seconds: 1426,
        stage: { key: "save", label: "保存并注册字幕", status: "success" },
        stages: [
          { key: "queue", label: "等待处理", status: "running" },
          { key: "probe", label: "读取媒体与检查音轨", status: "success" },
          { key: "save", label: "保存并注册字幕", status: "success" },
        ],
        eta: null,
      },
    }],
  };
  renderPage();
  await flush();
  const queue = Array.from(document.querySelectorAll(".ai-stage"))
    .find((element) => element.textContent?.includes("等待处理"));
  expect(queue?.className).toContain("success");
  expect(queue?.className).not.toContain("running");
  expect(document.querySelector(".ai-stage-spin")).toBeNull();
});

it("缺集自动补全任务显示阶段详情并可去详情页处理", async () => {
  jobsPayload = {
    ok: true,
    jobs: [{
      id: "bf-1", type: "backfill_notice", status: "waiting_input", percent: 45,
      title: "缺集自动补全：《测试番剧》第 2 集",
      message: "《测试番剧》第 2 集仍未补齐：当前订阅的字幕组 RSS 中还没有这一集。",
      mikan_bangumi_id: 7,
      backfill: {
        bangumi_id: 7, title: "测试番剧", group_name: "测试字幕组", episode: "2", episode_label: "2",
        official_airdate: "2026-10-02", reason: "no_source",
        reason_text: "当前订阅的字幕组 RSS 中还没有这一集（或已漏出）", attempts: 2,
        stages: [
          { key: "detect", label: "检测缺失", status: "success", detail: "官方放送日 2026-10-02" },
          { key: "source", label: "订阅源", status: "failed", detail: "RSS 无该集" },
          { key: "agent", label: "小寻检索", status: "skipped", detail: "未配置 AI 找番" },
          { key: "manual", label: "等待处理", status: "running", detail: "去详情页换源" },
        ],
      },
    }],
  };
  renderPage();
  await flush();
  const text = document.body.textContent || "";
  expect(text).toContain("缺集自动补全：《测试番剧》第 2 集");
  expect(text).toContain("检测缺失");
  expect(text).toContain("订阅源");
  expect(text).toContain("小寻检索");
  expect(text).toContain("已尝试 2 次");
  const link = Array.from(document.querySelectorAll("a")).find((item) => item.textContent?.includes("去详情页处理"));
  expect(link?.getAttribute("href")).toBe("/library/7?view=installment");
});

it("失败任务提供重试入口并调用 aisubs/retry", async () => {
  jobsPayload = { ok: true, jobs: [{ ...runningJob, status: "failed", message: "语音识别服务错误", aisubs: { ...runningJob.aisubs!, stage: { key: "asr", label: "语音识别", status: "failed" }, eta: null } }] };
  renderPage();
  await flush();
  const retry = Array.from(document.querySelectorAll("button")).find((button) => button.textContent?.includes("重试"));
  expect(retry).toBeTruthy();
  act(() => { retry!.click(); });
  await flush();
  const posted = calls.find((call) => call.path.includes("/api/v1/aisubs/retry"));
  expect(posted).toBeTruthy();
  expect(typeof posted?.init?.body === "string" ? posted.init.body : "").toContain("\"job_id\":\"ai-1\"");
});
