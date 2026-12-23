// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import TasksPage from "./TasksPage";
import { i18nStore } from "../i18n";
import type { Job } from "../types";

// 任务页「AI 过程」入口: agent_download/agent_search 行出现按钮并可打开
// 追踪弹窗; 非 agent 任务(subscribe 等)不出现入口。

const JOBS: Job[] = [
  { id: "ag-1", type: "agent_download", status: "running", percent: 40, title: "Agent 下载：某番", message: "正在提交" },
  { id: "sub-1", type: "subscribe", status: "running", percent: 10, title: "追番：另一部", message: "" },
];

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
    intent: {},
    retrieval_stats: { query_terms: 1, tool_calls: { search_bangumi: 2 } },
    steps: [{ id: "understand", title: "理解你的需求", detail: "已合并条件。", status: "completed" }],
    log: [{ kind: "think", text: "第 1 轮 · 用户点名一部作品，先检索 Bangumi。" }],
  },
  proposal: null,
  generated_at: "2026-10-11T00:00:00",
};

let root: Root;
let host: HTMLDivElement;
let queryClient: QueryClient;

const jsonResponse = (payload: unknown) => new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });

class FakeEventSource {
  listeners: Record<string, Array<(event: unknown) => void>> = {};
  closed = false;
  addEventListener(name: string, listener: (event: unknown) => void) {
    (this.listeners[name] ||= []).push(listener);
  }
  removeEventListener() {}
  close() { this.closed = true; }
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.appendChild(host);
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  root = createRoot(host);
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("fetch", (input: string | URL) => {
    const url = String(input);
    if (url.includes("/api/v1/jobs?") || url.endsWith("/api/v1/jobs")) {
      return Promise.resolve(jsonResponse({ ok: true, jobs: JOBS }));
    }
    if (url.includes("/agent-trace")) {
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
  i18nStore.setLocale("zh-Hans", { persist: false });
  vi.unstubAllGlobals();
});

async function flush(times = 5) {
  for (let index = 0; index < times; index += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

function buttonIn(row: Element, label: string): HTMLButtonElement | null {
  const buttons = Array.from(row.querySelectorAll("button"));
  return buttons.find((button) => button.textContent?.includes(label)) || null;
}

describe("TasksPage PikPak rescue group", () => {
  it("renders cloud queue rows with size, speed, ETA and queue position", async () => {
    vi.stubGlobal("fetch", (input: string | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/jobs")) {
        return Promise.resolve(jsonResponse({ ok: true, jobs: [] }));
      }
      if (url.includes("/api/v1/pikpak/rescue-tasks")) {
        return Promise.resolve(jsonResponse({
          ok: true, enabled: true, bound: true, proxy_ready: true, stalled_hours: 360,
          items: [
            {
              hash: "aaaaaaaaaaaa", name: "某番 01", phase: "running", phase_label: "云端下载中",
              progress: 40, size: 1_000_000_000, completed_size: 400_000_000,
              download_speed: 5_000_000, eta_seconds: 120, queue_position: 0,
              submitted_at: 1, updated_at: 2, retrieve: "",
            },
            {
              hash: "bbbbbbbbbbbb", name: "某番 02", phase: "submitted", phase_label: "云端排队中",
              progress: 0, size: 0, completed_size: 0,
              download_speed: 0, eta_seconds: 0, queue_position: 1,
              submitted_at: 3, updated_at: 3, retrieve: "",
            },
          ],
        }));
      }
      return Promise.resolve(jsonResponse({ ok: true }));
    });
    await act(async () => {
      root.render(createElement(MemoryRouter, null, createElement(QueryClientProvider, { client: queryClient }, createElement(TasksPage, { userId: "u1" }))));
      await Promise.resolve();
    });
    await flush();
    const group = document.querySelector(".pikpak-rescue");
    expect(group).not.toBeNull();
    expect(group?.textContent).toContain("PikPak 救种");
    expect(group?.textContent).toContain("云端下载中");
    expect(group?.textContent).toContain("4.8 MB/s");
    expect(group?.textContent).toContain("剩余 2 分钟");
    expect(group?.textContent).toContain("排队第 1 位");
  });
});

describe("PikPak errors and rolling transfers", () => {
  const active = { hash: "a", phase: "running", name: "Active", progress: 31 };
  const failed = {
    hash: "b", phase: "complete", name: "Stopped", progress: 100,
    failure: { stage: "retrieve", code: "network", retry: "manual", message: "untrusted text" },
  };
  const payload = {
    enabled: true, rolling_enabled: true, items: [active, failed],
    failures: [{ hash: "c", phase: "failed", name: "Failed", failure: { stage: "submit", code: "storage_full", retry: "conditional" } }],
    cleanup_pending: 2, released_videos: 5,
  };
  async function render(canViewRescue = true, manageSettings = false, userId = "admin") {
    act(() => {
      root.render(<MemoryRouter><QueryClientProvider client={queryClient}>
        <TasksPage {...{ canViewRescue, manageSettings, userId }} />
      </QueryClientProvider></MemoryRouter>);
    });
    await flush();
  }
  function requests(response: () => Response) {
    const handler = vi.fn((input: string | URL) =>
      Promise.resolve(String(input).includes("/pikpak/") ? response() : jsonResponse({ ok: true, jobs: [] })));
    vi.stubGlobal("fetch", handler);
    return handler;
  }
  it.each([
    ["zh-Hans", "PikPak 云存储空间不足"], ["zh-Hant", "PikPak 雲端儲存空間不足"],
    ["en", "PikPak cloud storage is full"], ["ja", "PikPak のクラウド容量が不足しています"],
  ] as const)("localizes problems in %s and filters them separately from progress", async (locale, reason) => {
    i18nStore.setLocale(locale, { persist: false });
    requests(() => jsonResponse(payload));
    await render(true, true);
    expect(host.textContent).toContain(reason);
    expect(host.textContent).not.toContain("untrusted text");
    expect(host.querySelector(".pp-footer")?.textContent).toMatch(/2.*5/);
    expect(host.querySelector(".pp-link")?.getAttribute("href")).toContain("section=pikpak");
    expect(host.querySelectorAll(".pp-attention")).toHaveLength(2);
    expect(host.querySelectorAll(".pp-attention .progress-wrap")).toHaveLength(0);
    const filters = host.querySelectorAll<HTMLButtonElement>(".task-filter-bar button");
    expect([...filters].map(el => el.querySelector("span")?.textContent)).toEqual(["3", "1", "2", "0"]);
    act(() => filters[2].click());
    expect(host.querySelector(".pp-transfer")).toBeNull();
    act(() => filters[1].click());
    expect(host.querySelector(".pp-attention")).toBeNull();
    expect(host.querySelector(".pp-transfer")?.textContent).toContain("31.0%");
    act(() => filters[3].click());
    expect(host.querySelector(".pikpak-rescue")).toBeNull();
  });
  it("retries only the selected failure, prevents double clicks and refreshes the actual task", async () => {
    const id = "1".repeat(64);
    const row = { ...failed, retry_id: id };
    const other = { ...payload.failures[0], retry_id: "2".repeat(64) };
    const calls: string[] = [];
    let accepted = false;
    let release!: () => void;
    const hold = new Promise<void>((resolve) => { release = resolve; });
    vi.stubGlobal("fetch", async (input: string | URL, init: RequestInit) => {
      const path = String(input);
      if (path === "/api/v1/pikpak/rescue-tasks/retry" && init.method === "POST") {
        if (typeof init.body !== "string") throw new Error("Expected JSON body");
        calls.push(JSON.parse(init.body).retry_id);
        await hold;
        accepted = true;
        return jsonResponse({ ok: true, queued: true });
      }
      if (path === "/api/v1/pikpak/rescue-tasks") {
        return jsonResponse({ ...payload, items: [active, { ...row, retry_pending: accepted }], failures: [other] });
      }
      return jsonResponse({ ok: true, jobs: [] });
    });
    await render(true, false);
    expect(host.querySelector(".pp-attention button")).toBeNull();
    await render(true, true);
    const buttons = host.querySelectorAll<HTMLButtonElement>(".pp-attention button");
    expect(buttons).toHaveLength(2);
    expect(host.querySelector(".pp-row:not(.pp-attention) button")).toBeNull();
    act(() => { buttons[0].click(); buttons[0].click(); });
    await flush();
    expect(buttons[0].disabled).toBe(true);
    expect(buttons[1].disabled).toBe(false);
    expect(calls).toEqual([id]);
    release();
    await flush();
    const rows = host.querySelectorAll(".pp-attention");
    expect(rows[0].textContent).toContain("已加入重试队列");
    expect(rows[0].textContent).not.toContain("已达重试上限");
    expect(rows[1].textContent).toContain("重试提交");
  });
  it("keeps a retry available after a rejected request and never replays cleanup", async () => {
    const issue = { ...failed, retry_id: "c".repeat(64) };
    const cleanup = { ...failed, hash: "d", failure: { code: "unconfirmed", stage: "cleanup", retry: "check" } };
    vi.stubGlobal("fetch", (input: string | URL) => {
      if (String(input).endsWith("/retry")) return Promise.resolve(new Response(JSON.stringify({ detail: "qB 已暂停" }),
        { status: 409, headers: { "Content-Type": "application/json" } }));
      return Promise.resolve(jsonResponse({ ...payload, items: [issue, cleanup], failures: [], jobs: [] }));
    });
    await render(true, true);
    const actions = host.querySelectorAll<HTMLButtonElement>(".pp-attention button");
    expect(actions).toHaveLength(1);
    act(() => actions[0].click());
    await flush();
    expect(host.querySelector(".pp-attention [role=alert]")?.textContent).toContain("qB 已暂停");
    expect(actions[0].disabled).toBe(false);
  });
  it("does not query without monitor permission and isolates cached data by viewer", async () => {
    const handler = requests(() => jsonResponse({ items: [] }));
    queryClient.setQueryData(["pikpak-rescue-tasks", "admin"], payload);
    await render(false);
    expect(handler.mock.calls.some(([url]) => String(url).includes("/pikpak/"))).toBe(false);
    expect(host.querySelector(".pp-row")).toBeNull();
    await render(true, false, "other");
    expect(handler.mock.calls.some(([url]) => String(url).includes("/pikpak/"))).toBe(true);
    expect(host.querySelector(".pp-row")).toBeNull();
    await render(true, false);
    expect(host.querySelector(".pp-row")).not.toBeNull();
    expect(host.querySelector(".pp-link")).toBeNull();
  });
  it("drops cached rows on a permission failure and allows a fresh reload", async () => {
    let denied = true;
    requests(() => denied ? new Response("{}", { status: 403 }) : jsonResponse(payload));
    queryClient.setQueryData(["pikpak-rescue-tasks", "admin"], payload, { updatedAt: 1 });
    await render();
    expect(host.querySelector(".pp-read-error")).not.toBeNull();
    expect(host.querySelector(".pp-row")).toBeNull();
    denied = false;
    act(() => host.querySelector<HTMLButtonElement>(".pp-read-error button")!.click());
    await flush();
    expect(host.querySelector(".pp-read-error")).toBeNull();
    expect(host.querySelector(".pp-row")).not.toBeNull();
  });
  it("distinguishes released and unconfirmed originals from an empty list", async () => {
    requests(() => jsonResponse({ items: [], released_videos: 4 }));
    await render();
    expect(host.textContent).toContain("已清理 4 个云端视频");
    expect(host.textContent).not.toContain("暂时没有后台任务");
  });
});

describe("TasksPage agent trace entry", () => {
  it("shows the AI process button on agent jobs and opens the trace modal", async () => {
    await act(async () => {
      root.render(createElement(MemoryRouter, null, createElement(QueryClientProvider, { client: queryClient }, createElement(TasksPage, { userId: "u1" }))));
      await Promise.resolve();
    });
    await flush();
    const rows = Array.from(document.querySelectorAll(".task-row"));
    expect(rows.length).toBe(2);
    const agentRow = rows.find((row) => row.textContent?.includes("Agent 下载：某番"))!;
    const subscribeRow = rows.find((row) => row.textContent?.includes("追番：另一部"))!;
    // agent 任务行有「AI 过程」入口; 订阅任务行没有。
    expect(buttonIn(agentRow, "AI 过程")).not.toBeNull();
    expect(buttonIn(subscribeRow, "AI 过程")).toBeNull();

    await act(async () => {
      buttonIn(agentRow, "AI 过程")!.click();
      await Promise.resolve();
    });
    await flush();
    // 弹窗经 portal 挂到 body: 思维链(think)可见。
    const modal = document.querySelector(".agent-trace-modal");
    expect(modal).not.toBeNull();
    expect(document.body.textContent).toContain("用户点名一部作品，先检索 Bangumi");
  });
});

describe("TasksPage qB download progress modal", () => {
  it("loads downloads only after opening the modal and renders live rows", async () => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", (input: string | URL) => {
      const url = String(input);
      calls.push(url);
      if (url.includes("/api/v1/jobs")) return Promise.resolve(jsonResponse({ ok: true, jobs: [] }));
      if (url.includes("/api/v1/downloads/active")) {
        return Promise.resolve(jsonResponse({
          ok: true,
          updated_at: "2026-10-25T00:00:00",
          items: [{
            bangumi_id: 1, title: "测试番", episode: 3, waiting: false,
            progress: { ratio: 0.5, percent: 50, total_size: 100, completed_size: 50, download_speed: 1000 },
          }],
        }));
      }
      return Promise.resolve(jsonResponse({ ok: true }));
    });
    await act(async () => {
      root.render(createElement(MemoryRouter, null, createElement(QueryClientProvider, { client: queryClient }, createElement(TasksPage, { userId: "u1" }))));
      await Promise.resolve();
    });
    await flush();
    expect(calls.some((url) => url.includes("/downloads/active"))).toBe(false);
    const open = Array.from(document.querySelectorAll("button")).find((item) => item.textContent?.includes("qB 下载进度"));
    expect(open).not.toBeUndefined();
    await act(async () => {
      open!.click();
      await Promise.resolve();
    });
    await flush();
    expect(document.body.textContent).toContain("测试番");
    expect(document.body.textContent).toContain("50.0%");
    expect(document.querySelector(".qb-download-title a")?.getAttribute("href")).toBe("/library/1?view=installment");
    expect(calls.some((url) => url.includes("/downloads/active"))).toBe(true);
  });
});

describe("失败任务错误可见性 (2026-11-04)", () => {
  it("失败态优先显示 error, 不被 claim 时的旧 message 遮蔽", async () => {
    const failedJob: Job = {
      id: "qa-1", type: "quality_analysis", status: "failed", percent: 68,
      title: "后台优化播放画质", message: "正在分析合适的播放档位。",
      error: "画质分析未完成（ValueError: quality measurement process failed: p1080-clip1-metric）。",
    };
    vi.stubGlobal("fetch", (input: string | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/jobs")) return Promise.resolve(jsonResponse({ ok: true, jobs: [failedJob] }));
      return Promise.resolve(jsonResponse({ ok: true }));
    });
    await act(async () => {
      root.render(createElement(MemoryRouter, null, createElement(QueryClientProvider, { client: queryClient }, createElement(TasksPage, { userId: "u1" }))));
      await Promise.resolve();
    });
    await flush();
    const row = document.querySelector('.task-row.failed') ?? document.querySelector(".task-row");
    expect(row).toBeTruthy();
    const body = row?.querySelector(".task-content p")?.textContent || "";
    expect(body).toContain("画质分析未完成");
    expect(body).not.toContain("正在分析合适的播放档位");
  });

  it("进行中任务仍显示 message", async () => {
    const runningJob: Job = {
      id: "qa-2", type: "quality_analysis", status: "running", percent: 20,
      title: "后台优化播放画质", message: "正在分析合适的播放档位。",
    };
    vi.stubGlobal("fetch", (input: string | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/jobs")) return Promise.resolve(jsonResponse({ ok: true, jobs: [runningJob] }));
      return Promise.resolve(jsonResponse({ ok: true }));
    });
    await act(async () => {
      root.render(createElement(MemoryRouter, null, createElement(QueryClientProvider, { client: queryClient }, createElement(TasksPage, { userId: "u1" }))));
      await Promise.resolve();
    });
    await flush();
    const row = document.querySelector(".task-row");
    expect(row?.querySelector(".task-content p")?.textContent).toContain("正在分析合适的播放档位");
  });
});

describe("TasksPage netdisk fetch progress", () => {
  it("renders speed, ETA, bytes and file counts for a netdisk fetch job", async () => {
    const netdiskJob: Job = {
      id: "nd-1", type: "quark_netdisk_fetch", status: "running", percent: 40,
      title: "网盘保存：天降之物",
      message: "正在从网盘取回 3/10 个文件：E04.mkv",
      netdisk: {
        files_done: 3, files_total: 10,
        bytes_done: 1024 ** 3, bytes_total: 2 * 1024 ** 3,
        speed_bps: 1_500_000, eta_seconds: 300, current_file: "E04.mkv",
      },
    };
    vi.stubGlobal("fetch", (input: string | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/jobs")) return Promise.resolve(jsonResponse({ ok: true, jobs: [netdiskJob] }));
      return Promise.resolve(jsonResponse({ ok: true }));
    });
    await act(async () => {
      root.render(createElement(MemoryRouter, null, createElement(QueryClientProvider, { client: queryClient }, createElement(TasksPage, { userId: "u1" }))));
      await Promise.resolve();
    });
    await flush();
    const row = document.querySelector("#task-nd-1");
    expect(row?.textContent).toContain("3/10 文件");
    expect(row?.textContent).toContain("1.4 MB/s");
    expect(row?.textContent).toContain("剩余 5 分钟");
    expect(row?.textContent).toContain("1.0 GB/2.0 GB");
  });
});
