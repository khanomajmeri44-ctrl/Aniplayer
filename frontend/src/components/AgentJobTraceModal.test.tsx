// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AgentJobTraceModal from "./AgentJobTraceModal";
import type { Job } from "../types";

// 任务列表「查看 AI 过程」追踪视图: 思维链(think)必须可见、工具调用与
// 资源站搜索记录按块渲染; 任务进行中轮询刷新。

const TRACE_PAYLOAD = {
  ok: true,
  job: { id: "ag-1", type: "agent_download", status: "running", title: "Agent 下载：某番", message: "正在提交", percent: 40 },
  run: {
    run_id: "run-1",
    thread_id: "t-1",
    status: "researching",
    mode: "json_plan+autonomous",
    query: "帮我下载某番",
    answer: "",
    error: "",
    intent: { search_terms: ["某番"] },
    retrieval_stats: { query_terms: 1, cloud_candidates: 3, local_matches: 0, recommended: 1, tool_calls: { search_bangumi: 2, search_mikan: 1 } },
    steps: [
      { id: "understand", title: "理解你的需求", detail: "已合并条件。", status: "completed" },
      { id: "cloud", title: "检索云端资料", detail: "", status: "running" },
    ],
    log: [
      { kind: "think", text: "第 1 轮 · 用户点名一部作品，先检索 Bangumi。" },
      { kind: "tool", text: "第 1 轮 · 检索作品资料：某番已返回，正在整理。" },
    ],
  },
  proposal: {
    title: "某番",
    state: "queued",
    source_audit: [
      { source: "bangumi.moe", status: "selected", candidates: 3, detail: "已按标题、清晰度与中文字幕要求筛选。" },
      { source: "share.dmhy.org", status: "unavailable", candidates: 0, detail: "站点暂时不可用。" },
    ],
  },
  generated_at: "2026-10-11T00:00:00",
};

const JOB: Job = {
  id: "ag-1",
  type: "agent_download",
  status: "running",
  percent: 40,
  title: "Agent 下载：某番",
};

let root: Root;
let host: HTMLDivElement;
let queryClient: QueryClient;
let traceRequests = 0;

function jsonResponse(payload: unknown) {
  return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  traceRequests = 0;
  host = document.createElement("div");
  document.body.appendChild(host);
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  root = createRoot(host);
  vi.stubGlobal("fetch", (input: string | URL) => {
    const url = String(input);
    if (url.includes("/agent-trace")) {
      traceRequests += 1;
      return Promise.resolve(jsonResponse(TRACE_PAYLOAD));
    }
    return Promise.resolve(jsonResponse({ ok: true }));
  });
});

afterEach(async () => {
  await act(async () => {
    queryClient.clear();
    root.unmount();
    await Promise.resolve();
  });
  host.remove();
  vi.unstubAllGlobals();
});

async function renderModal(job: Job) {
  await act(async () => {
    root.render(
      createElement(QueryClientProvider, { client: queryClient },
        createElement(AgentJobTraceModal, { job, onClose: () => {} })),
    );
    await Promise.resolve();
  });
  // api() 的响应链跨多个微任务与 timing 观察器, 用 macrotask 冲刷到 query 落定。
  for (let index = 0; index < 6; index += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

describe("AgentJobTraceModal", () => {
  it("renders the chain of thought including think entries, tool pills and source audit", async () => {
    await renderModal(JOB);
    const body = document.body;
    expect(body.textContent).toContain("AI 过程");
    expect(body.textContent).toContain("帮我下载某番");
    // 思维链可见(聊天面板会过滤 think, 追踪视图必须保留)。
    expect(body.textContent).toContain("用户点名一部作品，先检索 Bangumi");
    expect(body.querySelectorAll(".agent-activity-line.think").length).toBe(1);
    expect(body.textContent).toContain("search_bangumi × 2");
    expect(body.textContent).toContain("资源站搜索记录");
    expect(body.textContent).toContain("已按标题、清晰度与中文字幕要求筛选。");
    // 步骤清单: 已完成与进行中并存。
    expect(body.querySelectorAll(".agent-trace-step").length).toBe(2);
    expect(traceRequests).toBe(1);
  });

  it("shows a placeholder when the trace has no linked run", async () => {
    vi.stubGlobal("fetch", (input: string | URL) => {
      const url = String(input);
      if (url.includes("/agent-trace")) {
        traceRequests += 1;
        return Promise.resolve(jsonResponse({
          ok: true,
          job: { ...TRACE_PAYLOAD.job, status: "failed", message: "", error: "来源失效" },
          run: null,
          proposal: null,
          generated_at: TRACE_PAYLOAD.generated_at,
        }));
      }
      return Promise.resolve(jsonResponse({ ok: true }));
    });
    await renderModal({ ...JOB, status: "failed" });
    expect(document.body.textContent).toContain("没有关联的 AI 检索记录");
    expect(document.body.textContent).toContain("来源失效");
  });
});
