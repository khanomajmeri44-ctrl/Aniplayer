// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { CloudReplacementDialog } from "./DetailPage";

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });

const parseBody = (init?: RequestInit): Record<string, unknown> =>
  typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : {};

let root: Root;
let host: HTMLDivElement;
let client: QueryClient;

const flush = async () => {
  for (let round = 0; round < 6; round += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 15));
    });
  }
};

const findButton = (text: string): HTMLButtonElement => {
  const item = [...document.body.querySelectorAll("button")].find((entry) => entry.textContent?.trim() === text);
  if (!item) throw new Error(`missing button: ${text}`);
  return item;
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  host.remove();
  vi.restoreAllMocks();
});

it("shows stale RSS warning with retry button instead of false empty message", async () => {
  vi.stubGlobal("fetch", (input: string | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.startsWith("/api/replacement/options")) {
      return Promise.resolve(json({
        ok: true,
        groups: [{ id: 382, name: "喵萌奶茶屋", updated_text: "11/17/2026" }],
        default_filters: [],
      }));
    }
    if (url === "/api/replacement/download") {
      const payload = parseBody(init);
      if (payload.force_refresh) {
        return Promise.resolve(json({
          ok: true,
          submitted: [{ episode: 7, group_name: "喵萌奶茶屋", title: "[喵萌奶茶屋][学生会也有洞][07][1080p]" }],
          missing: [],
          debug: { rss_count: 14, rss_stale: false, rss_error: null, rss_host: "mikanime.tv" },
        }));
      }
      return Promise.resolve(json({
        ok: true,
        submitted: [],
        missing: [7],
        debug: { rss_count: 9, rss_stale: true, rss_error: "URLError: Network is unreachable", rss_host: null },
      }));
    }
    return Promise.resolve(json({ ok: true }));
  });

  act(() => {
    root.render(
      createElement(
        QueryClientProvider,
        { client },
        createElement(CloudReplacementDialog, {
          itemId: 42,
          title: "学生会也有洞！",
          episodes: [7],
          onClose: () => {},
          onDone: () => {},
        }),
      ),
    );
  });
  await flush();

  expect(document.body.textContent).toContain("Mikan RSS 拉取失败，当前仅读到旧缓存");
  expect(document.body.textContent).not.toContain("该字幕组暂时没有这一集的可用资源。");

  await act(async () => {
    findButton("重试刷新").click();
    await Promise.resolve();
  });
  await flush();

  expect(document.body.textContent).toContain("[喵萌奶茶屋][学生会也有洞][07][1080p]");
});
