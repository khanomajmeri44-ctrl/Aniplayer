// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ManualRssDialog from "./ManualRssDialog";
import type { ManualRssPreferences, ManualRssSubscription } from "../types";

const path = "/api/v1/subscriptions/manual-rss";
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
const body = (init?: RequestInit): Record<string, any> => typeof init?.body === "string" ? JSON.parse(init.body) : {};

const previewFor = (request: Record<string, any>) => ({
  ok: true,
  dry_run: true,
  subscribed: false,
  already_subscribed: false,
  rss: { name: "Show", url: request.url },
  title: request.title || "Show",
  group_name: request.group_name || "手动 RSS",
  season: request.season || 1,
  cover: "/api/v1/media/image?purpose=metadata&url=cover",
  item_count: 3,
  samples: ["[Group] Show - 01 [1080p][CHS]", "[Group] Show - 02 [1080p][CHS]"],
  analysis: { confidence: 0.92, warnings: [], dpi: "1080P", source: "WEB-DL", subtitle: "CHS" },
  initial_download_plan: [{ episode: 1 }, { episode: 2 }],
  manual_rss: {
    requirements: request.requirements,
    filters: request.filters,
    download_existing: request.download_existing,
  },
  message: "RSS 检测完成，确认配置后即可添加订阅。",
  preferences: { manual_rss: { requirements: request.requirements, filters: request.filters, download_existing: request.download_existing } },
});

const successFor = (request: Record<string, any>) => ({
  ...previewFor(request),
  dry_run: false,
  subscribed: true,
  already_subscribed: false,
  initial_downloads: { submitted_count: 2, error_count: 0 },
  message: "订阅已保存到本地订阅库。已提交 2 集已有资源到 qB 下载队列。",
});

let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let requests: Array<{ body: Record<string, any> }>;
let patches: Array<{ id: number; body: Record<string, any> }>;
let deletes: number[];
let listItems: ManualRssSubscription[];
let previewResponse: (request: Record<string, any>) => Response;
let submitResponse: (request: Record<string, any>) => Response;

const interact = (action: () => void) => act(async () => { action(); await Promise.resolve(); });
const flush = async () => {
  for (let round = 0; round < 4; round += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 15)); });
  }
};
const button = (text: string) => {
  const item = [...document.body.querySelectorAll("button")].find((entry) => entry.textContent?.trim() === text);
  if (!item) throw new Error(`missing button: ${text}`);
  return item;
};
const inputByLabel = (label: string) => {
  const item = [...document.body.querySelectorAll("input, textarea")].find((entry) => (entry.getAttribute("aria-label") || entry.closest("label")?.querySelector("span")?.textContent) === label);
  if (!item) throw new Error(`missing field: ${label}`);
  return item as HTMLInputElement;
};
const type = async (label: string, value: string) => {
  await interact(() => {
    const target = inputByLabel(label);
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(target, value);
    target.dispatchEvent(new Event("input", { bubbles: true }));
  });
};

const renderDialog = async (saved?: ManualRssPreferences) => {
  await interact(() => root.render(createElement(QueryClientProvider, { client }, createElement(ManualRssDialog, { saved, onClose: () => undefined }))));
  await flush();
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  requests = [];
  patches = [];
  deletes = [];
  listItems = [];
  previewResponse = (request) => json(previewFor(request));
  submitResponse = (request) => json(successFor(request));
  vi.stubGlobal("fetch", (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method || "GET";
    if (url === path && method === "GET") {
      return Promise.resolve(json({ ok: true, items: listItems, count: listItems.length }));
    }
    if (url === path && method === "POST") {
      const payload = body(init);
      requests.push({ body: payload });
      return Promise.resolve(payload.dry_run ? previewResponse(payload) : submitResponse(payload));
    }
    if (url.startsWith(`${path}/`) && method === "PATCH") {
      const id = Number(url.slice(path.length + 1));
      const payload = body(init);
      patches.push({ id, body: payload });
      const existing = listItems.find((item) => item.rss_id === id)!;
      const item = { ...existing, ...payload, filters: payload.filters ?? existing.filters };
      listItems = listItems.map((entry) => entry.rss_id === id ? item : entry);
      return Promise.resolve(json({ ok: true, item }));
    }
    if (url.startsWith(`${path}/`) && method === "DELETE") {
      const id = Number(url.slice(path.length + 1));
      deletes.push(id);
      listItems = listItems.filter((item) => item.rss_id !== id);
      return Promise.resolve(json({ ok: true, rss_id: id, message: "已取消订阅；已下载的媒体文件和 qB 任务不会被删除。" }));
    }
    return Promise.resolve(json({ ok: true }));
  });
});
afterEach(async () => {
  await interact(() => root.unmount());
  client.clear();
  host.remove();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

describe("ManualRssDialog", () => {
  it("previews a feed with default habits before enabling subscription", async () => {
    await renderDialog();
    const submit = button("添加订阅");
    expect(submit.disabled).toBe(true);
    await type("RSS 地址", "https://example.com/feed.xml");
    await interact(() => button("检测 RSS").click());
    await flush();
    expect(requests).toHaveLength(1);
    expect(requests[0].body).toMatchObject({
      url: "https://example.com/feed.xml",
      dry_run: true,
      download_existing: true,
      season: 0,
    });
    expect(requests[0].body.filters).toEqual(["720p", "繁体", "\\d+-\\d+"]);
    expect(document.body.textContent).toContain("Show");
    expect(document.body.textContent).toContain("3 条");
    expect(document.body.textContent).toContain("1080P");
    expect(document.body.textContent).toContain("可补 2 集");
    expect(document.body.textContent).toContain("[Group] Show - 01");
    expect(document.body.querySelector(".manual-rss-preview-icon img")?.getAttribute("src")).toContain("/api/v1/media/image");
    expect(inputByLabel("作品名（留空自动识别）").value).toBe("Show");
    expect(inputByLabel("季度（0 为自动识别）").value).toBe("1");
    expect(button("添加订阅").disabled).toBe(false);
  });

  it("submits the edited habits and syncs the account preference cache", async () => {
    await renderDialog();
    await type("RSS 地址", "https://example.com/feed.xml");
    await interact(() => button("检测 RSS").click());
    await flush();
    const filter = [...document.body.querySelectorAll<HTMLInputElement>("input")].find((entry) => entry.placeholder === "例如 720p、合集或正则")!;
    await interact(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(filter, "合集");
      filter.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await interact(() => button("添加").click());
    await interact(() => inputByLabel("立即下载 RSS 中已有的剧集").click());
    await interact(() => button("添加订阅").click());
    await flush();
    expect(requests).toHaveLength(2);
    expect(requests[1].body).toMatchObject({
      url: "https://example.com/feed.xml",
      dry_run: false,
      download_existing: false,
      title: "Show",
      season: 1,
    });
    expect(requests[1].body.filters).toContain("合集");
    expect(document.body.textContent).toContain("订阅已保存到本地订阅库");
    expect(document.body.textContent).toContain("完成");
    const cached = client.getQueryData<{ ok: boolean; preferences: { manual_rss: ManualRssPreferences } }>(["preferences"]);
    expect(cached?.preferences.manual_rss.filters).toContain("合集");
    expect(cached?.preferences.manual_rss.download_existing).toBe(false);
  });

  it("loads saved habits from the account", async () => {
    await renderDialog({ requirements: "只要简体 1080p", filters: ["RAW"], download_existing: false });
    expect(inputByLabel("资源要求").value).toBe("只要简体 1080p");
    expect(inputByLabel("立即下载 RSS 中已有的剧集").checked).toBe(false);
    expect(document.body.textContent).toContain("RAW");
  });

  it("invalidates a preview when the URL changes", async () => {
    await renderDialog();
    await type("RSS 地址", "https://example.com/feed.xml");
    await interact(() => button("检测 RSS").click());
    await flush();
    await type("RSS 地址", "https://example.com/other.xml");
    expect(document.body.textContent).not.toContain("[Group] Show - 01");
    expect(button("添加订阅").disabled).toBe(true);
    expect(document.body.textContent).toContain("请重新检测");
  });

  it("shows an existing subscription without offering a duplicate submit", async () => {
    previewResponse = (request) => json({ ...previewFor(request), already_subscribed: true, samples: [], message: "该 RSS 已在本地订阅库中，无需重复添加。" });
    await renderDialog();
    await type("RSS 地址", "https://example.com/feed.xml");
    await interact(() => button("检测 RSS").click());
    await flush();
    expect(document.body.textContent).toContain("该 RSS 已在订阅库中");
    expect(button("添加订阅").disabled).toBe(true);
    expect(document.body.textContent).not.toContain("资源要求");
  });

  it("surfaces a safe validation error", async () => {
    previewResponse = () => json({ detail: "RSS 地址必须指向公网服务器" }, 422);
    await renderDialog();
    await type("RSS 地址", "http://127.0.0.1/feed");
    await interact(() => button("检测 RSS").click());
    await flush();
    expect(document.body.querySelector('[role="alert"]')?.textContent).toContain("公网");
    expect(button("添加订阅").disabled).toBe(true);
  });

  it("lists, edits and unsubscribes existing manual RSS subscriptions", async () => {
    listItems = [{
      rss_id: 9,
      bangumi_id: 10,
      title: "Show",
      group_name: "Group",
      season: 1,
      filters: ["720p"],
      cover: "/api/v1/media/image?purpose=metadata&url=cover",
      source_host: "example.com",
    }];
    await renderDialog();
    await interact(() => button("已添加 1").click());
    await flush();
    expect(document.body.textContent).toContain("Show");
    expect(document.body.textContent).toContain("example.com");
    expect(document.body.querySelector(".manual-rss-subscription-cover img")).toBeTruthy();

    await interact(() => button("编辑").click());
    await type("作品名", "New Show");
    await interact(() => button("保存修改").click());
    await flush();
    expect(patches).toHaveLength(1);
    expect(patches[0]).toMatchObject({
      id: 9,
      body: { title: "New Show", group_name: "Group", season: 1, filters: ["720p"] },
    });
    expect(document.body.textContent).toContain("已保存修改");
    expect(document.body.textContent).toContain("New Show");

    await interact(() => button("取消订阅").click());
    expect(document.body.textContent).toContain("不会被删除");
    await interact(() => button("确认取消").click());
    await flush();
    expect(deletes).toEqual([9]);
    expect(document.body.textContent).toContain("已取消订阅");
    expect(document.body.textContent).toContain("还没有手动 RSS 订阅");
  });
});
