// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SetupWizard from "./SetupWizard";

// 首装向导行为: 欢迎清单 -> 媒体目录/下载器/AI 三步 -> 完成回调。
// fetch 全量打桩，验证 qB 探测成功后的设置提交。

let root: Root;
let host: HTMLDivElement;
let queryClient: QueryClient;
const calls: Array<{ input: string; init?: RequestInit }> = [];
let probeError: string | null;

const jsonResponse = (payload: unknown, status = 200) =>
  new Response(JSON.stringify(payload), { status, headers: { "content-type": "application/json" } });

const respond = (input: string): Response => {
  if (input.includes("/api/v1/setup/status")) {
    return jsonResponse({
      ok: true, initialized: true, media_ready: false, media_root_count: 0,
      qb_configured: false, qb_url: "", ai_configured: false, done: false,
    });
  }
  if (input.includes("/api/v1/media-roots")) return jsonResponse({ ok: true, items: [] });
  if (input.includes("/api/v1/settings/test-qb")) {
    return probeError ? jsonResponse({ detail: probeError }, 400) : jsonResponse({ ok: true, version: "5.0.2", elapsed_ms: 12 });
  }
  if (input.includes("/api/settings/test-ai")) return jsonResponse({ ok: true });
  if (input.includes("/api/settings")) return jsonResponse({ ok: true, ai: { providers: [] }, services: {} });
  return jsonResponse({ ok: true });
};

const buttonByText = (text: string): HTMLButtonElement => {
  const button = Array.from(host.querySelectorAll("button")).find((item) => item.textContent?.includes(text));
  if (!button) throw new Error(`button not found: ${text}`);
  return button;
};

const typeInto = (host: HTMLDivElement, placeholder: string, value: string) => {
  const input = Array.from(host.querySelectorAll("input")).find((item) => item.placeholder === placeholder);
  if (!input) throw new Error(`input not found: ${placeholder}`);
  // React 受控输入按 value tracker 去重事件, 必须用原生 setter 改值再派发。
  const descriptor = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
  const setter = descriptor?.set?.bind(input);
  if (!setter) throw new Error("value setter unavailable");
  setter(value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
};

const renderWizard = (onClose = vi.fn()) => {
  void act(() => {
    root.render(createElement(QueryClientProvider, { client: queryClient }, createElement(SetupWizard, { onClose })));
  });
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  localStorage.clear();
  calls.length = 0;
  probeError = null;
  host = document.createElement("div");
  document.body.appendChild(host);
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    calls.push({ input, init });
    return Promise.resolve(respond(input));
  });
  root = createRoot(host);
});

afterEach(() => {
  void act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("SetupWizard", () => {
  it("shows the readiness checklist and jumps to the media step", async () => {
    renderWizard();
    await act(async () => { await Promise.resolve(); });
    expect(host.textContent).toContain("欢迎使用 AniPlayer");
    expect(host.textContent).toContain("媒体目录");
    expect(host.textContent).toContain("待配置");
    await act(async () => { buttonByText("下一步：媒体目录").click(); await Promise.resolve(); });
    expect(host.textContent).toContain("添加目录");
  });

  it("probes the proposed qBittorrent endpoint before saving it", async () => {
    renderWizard();
    await act(async () => { await Promise.resolve(); });
    await act(async () => { buttonByText("下一步：媒体目录").click(); await Promise.resolve(); });
    await act(async () => { buttonByText("下一步：下载器").click(); await Promise.resolve(); });
    const urlInput = Array.from(host.querySelectorAll("input")).find((item) => item.value.startsWith("http://"));
    expect(urlInput?.value).toBe("http://127.0.0.1:8080");
    void act(() => { typeInto(host, "http://127.0.0.1:8080", "http://10.220.110.7:8080"); });
    await act(async () => { buttonByText("测试并保存").click(); await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); });
    const settingsPost = calls.find((call) => call.input.includes("/api/settings") && call.init?.method === "POST");
    expect(settingsPost).toBeTruthy();
    const settingsBody = settingsPost && typeof settingsPost.init?.body === "string" ? settingsPost.init.body : "";
    const savedBody = JSON.parse(settingsBody) as { services: { qb_url: string } };
    expect(savedBody.services.qb_url).toBe("http://10.220.110.7:8080");
    const probe = calls.find((call) => call.input.includes("/api/v1/settings/test-qb"));
    expect(probe).toBeTruthy();
    const probeBody = typeof probe?.init?.body === "string" ? probe.init.body : "";
    expect(JSON.parse(probeBody).qb_url).toBe(savedBody.services.qb_url);
    expect(calls.indexOf(probe!)).toBeLessThan(calls.indexOf(settingsPost!));
    await act(async () => { await Promise.resolve(); });
    expect(host.textContent).toContain("连接成功：qBittorrent 5.0.2");
  });

  it("keeps the first-install downloader unconfigured after a failed probe", async () => {
    probeError = "qB 连接失败";
    renderWizard();
    await act(async () => { await Promise.resolve(); });
    await act(async () => { buttonByText("下一步：媒体目录").click(); await Promise.resolve(); });
    await act(async () => { buttonByText("下一步：下载器").click(); await Promise.resolve(); });
    await act(async () => { buttonByText("测试并保存").click(); await Promise.resolve(); });
    await act(async () => { await Promise.resolve(); });
    expect(host.textContent).toContain("qB 连接失败");
    expect(calls.some((call) => call.input.endsWith("/api/settings") && call.init?.method === "POST")).toBe(false);
    expect(buttonByText("先跳过")).toBeTruthy();
  });

  it("allows skipping the AI step and reports completion through onClose", async () => {
    const onClose = vi.fn();
    renderWizard(onClose);
    await act(async () => { await Promise.resolve(); });
    await act(async () => { buttonByText("下一步：媒体目录").click(); await Promise.resolve(); });
    await act(async () => { buttonByText("下一步：下载器").click(); await Promise.resolve(); });
    await act(async () => { buttonByText("先跳过").click(); await Promise.resolve(); });
    await act(async () => { buttonByText("暂时跳过").click(); await Promise.resolve(); });
    expect(host.textContent).toContain("一切就绪");
    await act(async () => { buttonByText("完成，进入 AniPlayer").click(); await Promise.resolve(); });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
