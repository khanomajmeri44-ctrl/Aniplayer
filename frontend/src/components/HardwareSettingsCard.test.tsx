// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AccountPage from "../pages/AccountPage";
import HardwareSettingsCard from "./HardwareSettingsCard";
import type { User } from "../types";

const path = "/api/v1/settings/hardware";
const initial = () => ({ preferences: { enabled: false, device_id: null as string | null }, devices: [
  { id: "pci:0000:01:00.0", label: "NVIDIA GPU A", backend: "cuda", available: true, reason: "" },
  { id: "pci:0000:02:00.0", label: "NVIDIA GPU B", backend: "cuda", available: false, reason: "device_unavailable" },
], status: { phase: "ready", reason: "", next_probe_in_ms: 0 }, pending: false });
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let snapshot: ReturnType<typeof initial>;
let requests: Array<{ url: string; init?: RequestInit }>;
let readStatus: number;
let putStatus: number;
let refreshStatus: number;
const interact = (action: () => void) => act(async () => { action(); await Promise.resolve(); });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 25)); });
const button = (text: string) => {
  const item = [...document.body.querySelectorAll("button")].find((entry) => entry.textContent?.trim() === text);
  if (!item) throw new Error(`missing button: ${text}`);
  return item;
};
const toggle = () => host.querySelector<HTMLInputElement>('input[aria-label="优先使用 GPU 解码"]')!;
const choose = async (label: string) => {
  await interact(() => host.querySelector<HTMLButtonElement>('[aria-label="选择 GPU"]')!.click());
  await interact(() => [...document.querySelectorAll<HTMLButtonElement>('[role="option"]')].find((entry) => entry.textContent?.includes(label))!.click());
};
const requestBody = (init?: RequestInit) => typeof init?.body === "string" ? init.body : "";
const puts = () => requests.filter((request) => request.url === path && request.init?.method === "PUT");
const renderPage = async (admin = true) => {
  const user: User = { id: "u", username: "tester", role: "user", enabled: true, permissions: ["settings.manage"], is_admin: admin };
  await interact(() => root.render(createElement(QueryClientProvider, { client }, createElement(MemoryRouter, { initialEntries: ["/account?tab=services"] }, createElement(AccountPage, { user, onLogout: () => undefined })))));
  await settle();
};
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  snapshot = initial(); requests = []; readStatus = 200; putStatus = 200; refreshStatus = 200;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    requests.push({ url, init });
    if (url === path) {
      if (init?.method === "PUT") {
        if (putStatus !== 200) return Promise.resolve(json({ detail: "private driver details" }, putStatus));
        snapshot.preferences = JSON.parse(requestBody(init)); return Promise.resolve(json(snapshot));
      }
      return Promise.resolve(readStatus === 200 ? json(snapshot) : json({ detail: "private driver details" }, readStatus));
    }
    if (url === `${path}/refresh`) return Promise.resolve(refreshStatus === 200 ? json(snapshot) : json({ detail: "private driver details" }, refreshStatus));
    if (url === "/api/settings") return Promise.resolve(json({ services: { qb_url: "http://qb" }, ai: {} }));
    if (url === "/api/v1/settings/qb/queue-policy") return Promise.resolve(json({ supported_fields: [], preferences: {}, queue_enabled: true, legacy_managed_paused: [], legacy_query_status: "available", deprecated_fields: [] }));
    if (url === "/api/v1/media-roots") return Promise.resolve(json({ ok: true, items: [] }));
    return Promise.resolve(json({ detail: "test: unrelated service unavailable" }, 503));
  });
});
afterEach(async () => { await interact(() => root.unmount()); client.clear(); host.remove(); document.body.innerHTML = ""; vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("administrator hardware settings", () => {
  it("loads the saved off policy and saves only after GPU selection and explicit action", async () => {
    await renderPage();
    expect(toggle()?.checked).toBe(false);
    await interact(() => toggle().click());
    expect(button("保存硬件解码设置").disabled).toBe(true);
    expect(host.textContent).toContain("请选择 GPU");
    await choose("NVIDIA GPU A");
    expect(puts()).toHaveLength(0);
    await interact(() => button("保存硬件解码设置").click()); await settle();
    expect(puts()).toHaveLength(1);
    expect(JSON.parse(requestBody(puts()[0].init))).toEqual({ enabled: true, device_id: "pci:0000:01:00.0" });
    expect(button("保存硬件解码设置").disabled).toBe(true);
    expect(host.textContent).toContain("硬件解码设置已保存");
  });
  it("hides the card and GPU search entry from a settings manager who is not admin", async () => {
    await renderPage(false);
    expect(toggle()).toBeNull();
    expect(requests.some((request) => request.url.startsWith(path))).toBe(false);
    const search = host.querySelector<HTMLInputElement>('[aria-label="搜索设置"]')!;
    await interact(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(search, "GPU");
      search.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(document.querySelector('[role="option"]')).toBeNull();
  });
  it("exposes the hardware search destination to administrators", async () => {
    await renderPage();
    const search = host.querySelector<HTMLInputElement>('[aria-label="搜索设置"]')!;
    await interact(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(search, "GPU");
      search.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(document.querySelector('[role="option"]')?.textContent).toContain("硬件解码");
    expect(host.querySelector("#services-hardware")).not.toBeNull();
  });
  it("preserves a missing saved selection, displays CPU fallback, and can disable it", async () => {
    snapshot.preferences = { enabled: true, device_id: "pci:0000:09:00.0" };
    await renderPage();
    expect(host.querySelector('[aria-label="选择 GPU"]')?.textContent).toContain("pci:0000:09:00.0");
    expect(host.textContent).toContain("CPU");
    expect(host.textContent).toContain("暂不可用");
    await interact(() => toggle().click());
    await interact(() => button("保存硬件解码设置").click()); await settle();
    expect(JSON.parse(requestBody(puts()[0].init))).toEqual({ enabled: false, device_id: "pci:0000:09:00.0" });
  });
  it("does not describe the successful capability cache TTL as a failed-device cooldown", async () => {
    snapshot.preferences = { enabled: true, device_id: "pci:0000:01:00.0" };
    snapshot.status.next_probe_in_ms = 60_000;
    await renderPage();
    expect(host.textContent).toContain("所选 GPU 可用");
    expect(host.textContent).not.toContain("设备处于冷却期");
  });
  it("allows an explicitly selected discovered unavailable GPU without silently selecting another", async () => {
    await renderPage(); await choose("NVIDIA GPU B"); await interact(() => toggle().click());
    expect(host.textContent).toContain("CPU");
    await interact(() => button("保存硬件解码设置").click()); await settle();
    expect(JSON.parse(requestBody(puts()[0].init))).toEqual({ enabled: true, device_id: "pci:0000:02:00.0" });
  });
  it("keeps drafts out of generic save and saves them when leaving through save-and-leave", async () => {
    await renderPage(); await choose("NVIDIA GPU A"); await interact(() => toggle().click());
    const unload = new Event("beforeunload", { cancelable: true }); window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(true);
    await interact(() => button("保存").click()); await settle();
    expect(puts()).toHaveLength(0);
    const generic = requests.find((request) => request.url === "/api/settings" && request.init?.method === "POST");
    expect(JSON.parse(requestBody(generic?.init))).toEqual({ services: { qb_url: "http://qb" } });
    await interact(() => button("账户").click());
    expect(document.querySelector('[role="dialog"]')).not.toBeNull();
    await interact(() => button("保存并离开").click()); await settle();
    expect(puts()).toHaveLength(1);
    expect(host.querySelector(".settings-tabs button.active")?.textContent).toContain("账户");
  });
  it("retains the draft and stays on services after failed save-and-leave", async () => {
    await renderPage();
    await interact(() => button("系统维护").click());
    await choose("NVIDIA GPU A"); await interact(() => toggle().click()); putStatus = 503;
    await interact(() => button("邮件发送").click());
    expect(toggle().closest("[hidden]")).not.toBeNull();
    await interact(() => button("账户").click()); await interact(() => button("保存并离开").click()); await settle();
    expect(host.querySelector(".settings-tabs button.active")?.textContent).toContain("服务连接");
    expect(toggle().checked).toBe(true);
    expect(host.textContent).toContain("保存失败");
    expect(toggle().closest("[hidden]")).toBeNull();
    expect(host.textContent).not.toContain("private driver details");
  });
  it("refreshes explicitly without overwriting a draft and retains it on refresh failure", async () => {
    await renderPage(); await choose("NVIDIA GPU B"); await interact(() => toggle().click());
    await interact(() => button("刷新设备状态").click()); await settle();
    const refresh = requests.filter((request) => request.url === `${path}/refresh`);
    expect(refresh).toHaveLength(1); expect(refresh[0].init?.method).toBe("POST");
    expect(refresh[0].init?.body).toBeUndefined();
    expect(host.querySelector('[aria-label="选择 GPU"]')?.textContent).toContain("NVIDIA GPU B");
    refreshStatus = 503; await interact(() => button("刷新设备状态").click()); await settle();
    expect(host.textContent).toContain("刷新失败"); expect(toggle().checked).toBe(true);
  });
  it("does not automatically retry failed reads or refetch on window focus", async () => {
    readStatus = 503; await renderPage();
    expect(host.textContent).toContain("暂无法读取硬件解码设置");
    await interact(() => window.dispatchEvent(new Event("focus"))); await settle();
    expect(requests.filter((request) => request.url === path)).toHaveLength(1);
    expect(host.textContent).not.toContain("private driver details");
  });
  it("reads a pending probe only once in the background instead of starting a polling loop", async () => {
    vi.useFakeTimers(); snapshot.pending = true;
    await interact(() => root.render(createElement(QueryClientProvider, { client }, createElement(HardwareSettingsCard))));
    await act(async () => { await vi.advanceTimersByTimeAsync(30); });
    expect(host.textContent).toContain("正在后台检查设备");
    expect(requests.filter((request) => request.url === path)).toHaveLength(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(1600); });
    expect(requests.filter((request) => request.url === path)).toHaveLength(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(2600); });
    expect(requests.filter((request) => request.url === path)).toHaveLength(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(120_000); });
    expect(requests.filter((request) => request.url === path)).toHaveLength(2);
    expect(requests.some((request) => request.url === `${path}/refresh`)).toBe(false);
  });
  it.each(["software", "checking"])("keeps runtime CPU fallback separate from available capability during %s", async (phase) => {
    snapshot.preferences = { enabled: true, device_id: "pci:0000:01:00.0" };
    snapshot.status.phase = phase;
    await renderPage();
    expect(host.textContent).not.toContain("所选 GPU 可用");
    expect(host.textContent).toContain("NVIDIA GPU A（可用）");
    expect(host.textContent).toContain("当前使用 CPU 回退");
  });
  it("does not treat an unsaved enable as an admitted GPU plan", async () => {
    snapshot.preferences.device_id = "pci:0000:01:00.0";
    await renderPage(); await interact(() => toggle().click());
    expect(host.textContent).not.toContain("所选 GPU 可用");
    expect(host.textContent).toContain("当前使用 CPU 回退");
  });
  it("shows verified device availability while disabled and without a selection", async () => {
    snapshot.status = { phase: "software", reason: "disabled", next_probe_in_ms: 60_000 };
    await renderPage();
    expect(host.textContent).toContain("NVIDIA GPU A（可用）");
    expect(host.textContent).toContain("已关闭 GPU 优先策略");
    expect(host.textContent).not.toContain("冷却");
    await interact(() => host.querySelector<HTMLButtonElement>('[aria-label="选择 GPU"]')!.click());
    expect([...document.querySelectorAll('[role="option"]')].find((entry) => entry.textContent?.includes("NVIDIA GPU A"))?.textContent).toContain("（可用）");
  });
  it("keeps device capability separate from an unsaved different selection", async () => {
    snapshot.preferences = { enabled: true, device_id: "pci:0000:02:00.0" };
    snapshot.status.phase = "software";
    await renderPage(); await choose("NVIDIA GPU A");
    expect(host.querySelector('[aria-label="选择 GPU"]')?.textContent).toContain("（可用）");
    expect(host.textContent).toContain("当前使用 CPU 回退");
    expect(host.textContent).toContain("未保存");
    expect(puts()).toHaveLength(0);
  });
  it.each([
    ["device_assigned", "直通", "宿主机"],
    ["driver_unavailable", "驱动未就绪", "安装"],
    ["management_tool_missing", "管理工具", "nvidia-smi"],
    ["device_not_visible", "服务无法访问", "设备访问"],
    ["cuda_library_missing", "CUDA", "计算库"],
    ["video_library_missing", "视频解码库", "video"],
    ["decoder_unavailable", "解码器", "FFmpeg"],
    ["driver_mismatch", "版本不匹配", "一致"],
    ["device_unavailable", "设备不可访问", "权限"],
    ["capacity", "资源不足", "任务"],
    ["probe_timeout", "检查超时", "刷新"],
    ["initialization_failed", "初始化失败", "驱动"],
    ["probe_failed", "检查失败", "刷新"],
    ["hardware_failed", "硬件解码失败", "驱动"],
    ["cache_unavailable", "状态缓存不可用", "刷新"],
  ])("explains %s and its remedy even while GPU preference is off", async (reason, explanation, remedy) => {
    snapshot.devices = [{ ...snapshot.devices[1], reason }];
    await renderPage();
    expect(host.textContent).toContain("NVIDIA GPU B（暂不可用）");
    expect(host.textContent).toContain(explanation);
    expect(host.textContent).toContain(remedy);
  });
  it.each(["probe_deferred", "not_selected", "not_checked", "not_checked yet"])("treats %s as unverified rather than failed", async (reason) => {
    snapshot.devices = [{ ...snapshot.devices[1], reason }];
    snapshot.status = { phase: "software", reason, next_probe_in_ms: 60_000 };
    await renderPage();
    expect(host.textContent).toContain("NVIDIA GPU B（待检查）");
    expect(host.textContent).not.toContain("NVIDIA GPU B（暂不可用）");
    expect(host.textContent).not.toContain("冷却");
    expect(host.textContent).toContain("手动刷新");
  });
  it.each(["native stderr /secret/driver token=private", "__proto__", "constructor"])("safely handles unknown reason %s and unverified pending devices", async (reason) => {
    snapshot.devices = [{ ...snapshot.devices[1], reason: "not_checked" }];
    snapshot.pending = true;
    await renderPage();
    expect(host.textContent).toContain("NVIDIA GPU B（待检查）");
    expect(host.textContent).not.toContain("暂不可用");
    snapshot = { ...snapshot, pending: false, devices: [{ ...snapshot.devices[0], reason }] };
    await interact(() => button("刷新设备状态").click()); await settle();
    expect(host.textContent).toContain("检查未通过");
    expect(host.textContent).toContain("联系管理员");
    expect(host.textContent).not.toContain("/secret");
    expect(host.textContent).not.toContain("token=private");
  });
  it("explains an empty discovery without removing a saved device", async () => {
    snapshot.devices = [];
    snapshot.preferences = { enabled: false, device_id: "pci:0000:09:00.0" };
    await renderPage();
    expect(host.textContent).toContain("尚未发现 GPU");
    expect(host.textContent).toContain("设备访问权限");
    expect(host.querySelector('[aria-label="选择 GPU"]')?.textContent).toContain("pci:0000:09:00.0");
  });
  it("only describes a real failed device retry delay as cooldown", async () => {
    snapshot.preferences = { enabled: true, device_id: "pci:0000:02:00.0" };
    snapshot.status = { phase: "software", reason: "device_unavailable", next_probe_in_ms: 60_000 };
    await renderPage();
    expect(host.textContent).toContain("冷却");
  });
  it("keeps invalid enabled drafts on services when save-and-leave cannot validate a GPU", async () => {
    await renderPage(); await interact(() => toggle().click());
    await interact(() => button("账户").click()); await interact(() => button("保存并离开").click()); await settle();
    expect(puts()).toHaveLength(0);
    expect(host.querySelector(".settings-tabs button.active")?.textContent).toContain("服务连接");
    expect(toggle().checked).toBe(true);
  });
  it("treats malformed snapshot data as a read failure without enabling default settings", async () => {
    vi.stubGlobal("fetch", () => Promise.resolve(json({ ok: true })));
    await interact(() => root.render(createElement(QueryClientProvider, { client }, createElement(HardwareSettingsCard))));
    await settle();
    expect(host.textContent).toContain("暂无法读取硬件解码设置");
    expect(toggle()).toBeNull(); expect(puts()).toHaveLength(0);
  });
});

it("shows playback deferral without claiming that no GPU exists or failed", async () => {
  snapshot.devices = [];
  snapshot.status.reason = "playback_active";
  snapshot.status.next_probe_in_ms = 5000;
  await renderPage();
  expect(host.textContent).toContain("播放正在进行，设备检查已推迟");
  expect(host.textContent).not.toContain("尚未发现 GPU");
  expect(host.textContent).not.toContain("设备检查失败后处于冷却期");
});
