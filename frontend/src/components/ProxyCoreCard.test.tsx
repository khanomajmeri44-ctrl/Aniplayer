// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ProxyCoreCard from "./ProxyCoreCard";

const base = "/api/v1/settings/proxy-core";
const body = (init?: RequestInit): string => (typeof init?.body === "string" ? init.body : "");
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });

let state: { ok: boolean; settings: Record<string, unknown>; runtime: Record<string, unknown> };
let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let requests: Array<{ url: string; init?: RequestInit }>;
let putStatus: number;
let dirtySignals: boolean[];
const interact = (action: () => void) => act(async () => { action(); await Promise.resolve(); });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 15)); });
const button = (text: string) => {
  const item = [...document.body.querySelectorAll("button")].find((entry) => entry.textContent?.trim() === text);
  if (!item) throw new Error(`missing button: ${text}`);
  return item;
};
const inputByPlaceholder = (placeholder: string) => {
  const item = [...host.querySelectorAll("input")].find((entry) => entry.placeholder === placeholder);
  if (!item) throw new Error(`missing input: ${placeholder}`);
  return item;
};
const waitForSelect = async (label: string) => {
  for (let attempt = 0; attempt < 20; attempt += 1) {
    const item = [...host.querySelectorAll<HTMLButtonElement>('button[aria-haspopup="listbox"]')].find((entry) => entry.getAttribute("aria-label") === label);
    if (item) return item;
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
  }
  throw new Error(`missing select: ${label}`);
};

const defaultState = () => ({
  ok: true,
  settings: {
    enabled: true, use_for_app: false, port: 7896, controller_port: 19090, mode: "rule",
    subscription_url: "", subscription_url_set: true, subscription_host: "panel.example",
    subscription_update_hours: 24, direct_domains: [], controller_secret_set: true,
    binary_version: "v1.19.32", binary_sha256: "a".repeat(64), modes: ["rule", "global", "direct"],
  },
  runtime: { enabled: true, running: true, listener: "http://127.0.0.1:7896", mode: "rule", use_for_app: false, subscription_configured: true, binary_installed: true, binary_version: "v1.19.32", core_version: "v1.19.32" },
});

const renderCard = async () => {
  await interact(() => root.render(createElement(QueryClientProvider, { client }, createElement(ProxyCoreCard, { onDirtyChange: (dirty: boolean) => { dirtySignals.push(dirty); } }))));
  await settle();
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  state = defaultState(); requests = []; putStatus = 200; dirtySignals = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    await Promise.resolve();
    requests.push({ url, init });
    if (url === base && (!init?.method || init.method === "GET")) return json(state);
    if (url === base && init?.method === "PUT") {
      if (putStatus !== 200) return json({ detail: "代理核心未安装, 请先在网页端安装核心" }, putStatus);
      Object.assign(state.settings, JSON.parse(body(init)));
      state.settings.subscription_url = "";
      return json(state);
    }
    if (url === `${base}/nodes`) return json({ ok: true, group: "AniPlayer", selected: "B", nodes: [{ name: "A", type: "Shadowsocks", alive: true, delay: 120 }, { name: "B", type: "Trojan", alive: true, delay: null }] });
    if (url === `${base}/nodes/select`) return json({ ok: true, selected: JSON.parse(body(init)).name });
    if (url === `${base}/nodes/delay`) return json({ ok: true, delays: { A: 120, B: 500 } });
    if (url === `${base}/subscription/refresh`) return json({ ok: true, provider_updated: true, subscription: { configured: true, fetchable: true, upload: 1024, download: 2048, total: 1 << 30, expire: 1800000000 } });
    if (url === `${base}/install`) return json({ ok: true, binary: { version: "v1.19.32", sha256: "a".repeat(64) } });
    if (url === `${base}/test`) return json({ ok: true, result: { success: true, message: "代理核心连接及目标请求成功", elapsed_ms: 42 } });
    return json({ ok: true });
  });
});

afterEach(async () => { await interact(() => root.unmount()); client.clear(); host.remove(); vi.unstubAllGlobals(); });

describe("proxy core card", () => {
  it("shows masked subscription state and node selection without echoing secrets", async () => {
    await renderCard();
    expect(host.textContent).toContain("内建代理核心");
    expect(host.textContent).toContain("panel.example");
    expect(host.textContent).toContain("运行中");
    expect(host.textContent).not.toContain("token=");
    const trigger = await waitForSelect("选择节点");
    expect(trigger.textContent).toContain("B");
    await interact(() => trigger.click());
    await settle();
    const option = [...document.body.querySelectorAll<HTMLButtonElement>('button[role="option"]')].find((entry) => entry.querySelector("b")?.textContent === "A");
    if (!option) throw new Error("missing node option: A");
    await interact(() => option.click());
    await settle();
    const selected = requests.find((request) => request.url === `${base}/nodes/select`);
    expect(selected && body(selected.init)).toBe('{"name":"A"}');
  });

  it("saves subscription replacement through PUT and resets the draft", async () => {
    await renderCard();
    await interact(() => {
      const target = inputByPlaceholder("留空保留已保存的订阅");
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(target, "https://panel.example/new?token=sekret");
      target.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(dirtySignals.at(-1)).toBe(true);
    await interact(() => button("保存并应用").click());
    await settle();
    const put = requests.find((request) => request.url === base && request.init?.method === "PUT");
    expect(put && JSON.parse(body(put.init)).subscription_url).toBe("https://panel.example/new?token=sekret");
    expect(host.textContent).toContain("配置已保存并应用");
    expect(inputByPlaceholder("留空保留已保存的订阅").value).toBe("");
  });

  it("sends edited proxy and controller ports as numbers", async () => {
    await renderCard();
    const inputByValue = (value: string) => {
      const item = [...host.querySelectorAll<HTMLInputElement>("input")].find((entry) => entry.value === value);
      if (!item) throw new Error(`missing input with value: ${value}`);
      return item;
    };
    const edit = (input: HTMLInputElement, next: string) => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, next);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    };
    await interact(() => edit(inputByValue("7896"), "8123"));
    await interact(() => edit(inputByValue("19090"), "19091"));
    await interact(() => button("保存并应用").click());
    await settle();
    const put = requests.find((request) => request.url === base && request.init?.method === "PUT");
    const payload = JSON.parse(body(put?.init));
    expect(payload.port).toBe(8123);
    expect(payload.controller_port).toBe(19091);
  });

  it("surfaces conflict errors without losing unsaved drafts", async () => {
    putStatus = 409;
    await renderCard();
    await interact(() => {
      const target = inputByPlaceholder("留空保留已保存的订阅");
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(target, "https://panel.example/next");
      target.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await interact(() => button("保存并应用").click());
    await settle();
    expect(host.textContent).toContain("代理核心未安装");
    expect(inputByPlaceholder("留空保留已保存的订阅").value).toBe("https://panel.example/next");
  });

  it("refreshes subscription and displays traffic and expiry", async () => {
    await renderCard();
    await interact(() => button("刷新订阅").click());
    await settle();
    expect(host.textContent).toContain("订阅面板可达");
    expect(host.textContent).toContain("到期");
  });

  it("offers install action when the core binary is missing", async () => {
    state = { ...defaultState() };
    state.runtime = { ...(state.runtime), binary_installed: false, running: false, core_version: "" };
    await renderCard();
    expect(host.textContent).toContain("核心未安装");
    await interact(() => button("安装核心（GitHub 官方构建 + sha256 校验）").click());
    await settle();
    expect(requests.some((request) => request.url === `${base}/install`)).toBe(true);
    expect(host.textContent).toContain("核心已安装 v1.19.32");
  });

  it("runs the egress test and reports latency", async () => {
    await renderCard();
    await interact(() => button("测试连接").click());
    await settle();
    expect(host.textContent).toContain("成功 · 代理核心连接及目标请求成功 · 42 ms");
  });
});

describe("ProxyCoreCard manual config", () => {
  it("saves pasted node payload as manual_config and shows manual source", async () => {
    state.settings.manual_config_set = false;
    await renderCard();
    const textarea = [...host.querySelectorAll<HTMLTextAreaElement>('textarea')].find((item) => item.value === "" && (item.placeholder || "").includes("proxies:"));
    if (!textarea) throw new Error("manual config textarea missing");
    await interact(() => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(textarea, "proxies:\n  - name: JP-1\n    type: vless\n    server: 192.0.2.10\n    port: 443\n");
      textarea.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await settle();
    const save = [...host.querySelectorAll("button")].find((button) => button.textContent === "保存并应用") as HTMLButtonElement;
    await interact(() => { save.click(); });
    await settle();
    let put: { url: string; init?: RequestInit } | undefined;
    for (let attempt = 0; attempt < 20 && !put; attempt += 1) {
      await settle();
      put = requests.find((request) => request.url === base && request.init?.method === "PUT");
    }
    if (!put) throw new Error("save PUT was not captured");
    expect(JSON.parse(body(put.init)).manual_config).toContain("proxies:");
  });

  it("shows manual source badge when manual_config_set", async () => {
    state.settings.manual_config_set = true;
    await renderCard();
    await settle();
    expect(host.textContent).toContain("节点来源 手动配置");
  });

  const pasteManualConfig = async () => {
    const textarea = [...host.querySelectorAll<HTMLTextAreaElement>("textarea")].find((item) => item.value === "" && (item.placeholder || "").includes("proxies:"));
    if (!textarea) throw new Error("manual config textarea missing");
    await interact(() => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(textarea, "proxies:\n  - name: JP-1\n    type: vless\n    server: 192.0.2.10\n    port: 443\n");
      textarea.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await settle();
    const save = [...host.querySelectorAll("button")].find((button) => button.textContent === "保存并应用") as HTMLButtonElement;
    await interact(() => { save.click(); });
    await settle();
    let put: { url: string; init?: RequestInit } | undefined;
    for (let attempt = 0; attempt < 20 && !put; attempt += 1) {
      await settle();
      put = requests.find((request) => request.url === base && request.init?.method === "PUT");
    }
    if (!put) throw new Error("save PUT was not captured");
    return JSON.parse(body(put.init));
  };

  it("auto-enables the core when first saving node config on an installed core", async () => {
    // 目标口径回归: 下载核心 → 粘贴节点配置 → 保存, 三步即直接可用。
    state.settings.enabled = false;
    state.settings.manual_config_set = false;
    state.settings.subscription_url_set = false;
    state.runtime.enabled = false;
    state.runtime.running = false;
    state.runtime.binary_installed = true;
    await renderCard();
    const payload = await pasteManualConfig();
    expect(payload.manual_config).toContain("proxies:");
    expect(payload.enabled).toBe(true);
  });

  it("respects an explicit enabled toggle-off while saving node config", async () => {
    state.settings.enabled = false;
    state.settings.manual_config_set = false;
    state.runtime.enabled = false;
    state.runtime.running = false;
    state.runtime.binary_installed = true;
    await renderCard();
    const toggle = [...host.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')].find((item) => (item.parentElement?.textContent || "").includes("启用内建代理核心"));
    if (!toggle) throw new Error("enabled toggle missing");
    // 显式拨动过开关(开→关, draft.enabled=false)时, 保存尊重用户选择。
    await interact(() => { toggle.click(); });
    await interact(() => { toggle.click(); });
    await settle();
    const payload = await pasteManualConfig();
    expect(payload.enabled).toBe(false);
  });

  it("does not auto-enable when the core binary is not installed", async () => {
    state.settings.enabled = false;
    state.settings.manual_config_set = false;
    state.settings.subscription_url_set = false;
    state.runtime.enabled = false;
    state.runtime.running = false;
    state.runtime.binary_installed = false;
    await renderCard();
    const payload = await pasteManualConfig();
    expect(payload.enabled).toBeUndefined();
  });

  it("shows an honest hint when the core runs but the node group is empty", async () => {
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      await Promise.resolve();
      requests.push({ url, init });
      if (url === base && (!init?.method || init.method === "GET")) return json(state);
      if (url === `${base}/nodes`) return json({ ok: true, group: "AniPlayer", selected: "", nodes: [] });
      if (url === `${base}/test`) return json({ ok: true, result: { success: true, message: "ok", elapsed_ms: 1 } });
      return json({ ok: true });
    });
    await renderCard();
    await settle();
    expect(host.textContent).toContain("策略组暂无节点");
  });

  it("surfaces node-list fetch failures instead of the pre-config hint", async () => {
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      await Promise.resolve();
      requests.push({ url, init });
      if (url === base && (!init?.method || init.method === "GET")) return json(state);
      if (url === `${base}/nodes`) return json({ detail: "核心尚未就绪或未配置订阅" }, 409);
      if (url === `${base}/test`) return json({ ok: true, result: { success: true, message: "ok", elapsed_ms: 1 } });
      return json({ ok: true });
    });
    await renderCard();
    await settle();
    expect(host.textContent).toContain("节点列表暂不可用");
    expect(host.textContent).toContain("核心尚未就绪或未配置订阅");
  });
});
