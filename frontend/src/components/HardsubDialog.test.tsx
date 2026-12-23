// @vitest-environment happy-dom

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { HardsubStatus } from "../types";
import HardsubDialog from "./HardsubDialog";

let host: HTMLDivElement;
let root: Root;
let client: QueryClient;
let status: HardsubStatus;
const requests: Array<{ url: string; init?: RequestInit }> = [];

function response(body: unknown) {
  return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
}

async function flush() {
  for (let attempt = 0; attempt < 4; attempt += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  }
}

async function renderDialog(episodeKind: "tv" | "sp" = "tv") {
  act(() => {
    root.render(<QueryClientProvider client={client}><MemoryRouter>
      <HardsubDialog episodeKind={episodeKind} bangumiId={7} episode={7} file={0} onClose={() => undefined} />
    </MemoryRouter></QueryClientProvider>);
  });
  await flush();
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  requests.length = 0;
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  status = { ok: true, enabled: true, engine_available: true, active_job: null, last_job: null, existing_output: true };
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    requests.push({ url, init });
    if (url.startsWith("/api/v1/hardsub/status")) return response(status);
    if (url.startsWith("/api/v1/hardsub/submit")) {
      status.last_job = {
        id: "done", type: "hardsub", status: "succeeded", percent: 100,
        title: "画面文字翻译", result_message: "未取得有效译文",
      };
      return response({ ok: true, job: { id: "done" } });
    }
    return response({ ok: true });
  }));
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  client.clear();
  vi.unstubAllGlobals();
});

it("明确提交重新生成模式，并以任务结果结束等待状态", async () => {
  await renderDialog();
  expect(document.body.textContent).toContain("重新生成会更新外挂字幕");
  const regenerate = Array.from(document.querySelectorAll("button")).find((button) => button.textContent === "重新生成");
  expect(regenerate).toBeDefined();
  act(() => regenerate?.click());
  await flush();
  const submit = requests.find(({ url }) => url === "/api/v1/hardsub/submit");
  const body = submit?.init?.body;
  expect(JSON.parse(typeof body === "string" ? body : "{}")).toEqual({ bangumi_id: 7, episode: 7, episode_kind: "tv", file: 0, mode: "regenerate" });
  expect(document.body.textContent).toContain("未取得有效译文");
  expect(document.body.textContent).not.toContain("画面翻译任务已提交");
});

it("同号特别集单独取状态，提交画面翻译时保留集别", async () => {
  await renderDialog();
  status = { ...status, existing_output: false };
  await renderDialog("sp");
  expect(requests.some(({ url }) => url.includes("/status?") && url.includes("episode_kind=sp"))).toBe(true);
  expect(document.body.textContent).toContain("外挂字幕");
  const start = Array.from(document.querySelectorAll("button")).find((button) => button.textContent === "开始画面翻译");
  expect(start).toBeDefined();
  act(() => start?.click());
  await flush();
  const post = requests.find(({ url }) => url.endsWith("/submit"));
  expect(JSON.parse(typeof post?.init?.body === "string" ? post.init.body : "")).toMatchObject({ episode_kind: "sp", mode: "generate" });
});
