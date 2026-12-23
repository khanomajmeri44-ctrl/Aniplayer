// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AccountPage from "../pages/AccountPage";
import type { User } from "../types";

const path = "/api/v1/settings/qb/queue-policy";
const fields = ["queueing_enabled", "dont_count_slow_torrents", "slow_torrent_dl_rate_threshold", "slow_torrent_ul_rate_threshold", "slow_torrent_inactive_timer"];
const defaultPolicy = () => ({
  ok: true, supported_fields: [...fields], queue_enabled: true,
  preferences: { queueing_enabled: true, dont_count_slow_torrents: true, slow_torrent_dl_rate_threshold: 2, slow_torrent_ul_rate_threshold: 3, slow_torrent_inactive_timer: 60 } as Record<string, unknown>,
  legacy_managed_paused: [
    { hash: "a", name: "旧暂停任务", state: "pausedDL", status: "paused" },
    { hash: "b", name: "已运行任务", state: "downloading", status: "running" },
    { hash: "c", name: "未找到任务", state: "", status: "unknown" },
  ], legacy_query_status: "available", deprecated_fields: ["stalled_download_scheduler_enabled", "stalled_download_timeout_hours"],
});
const body = (init?: RequestInit): string => typeof init?.body === "string" ? init.body : "";
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
let policy: ReturnType<typeof defaultPolicy>;
let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let requests: Array<{ url: string; init?: RequestInit }>;
let queueReads: number;
let getStatus: number;
let failurePayload: unknown;
let applyPut: boolean;
let failReadback: boolean;
let putStatus: number;
let servicesPostStatus: number;
let networkReadFailure: boolean;
let pendingRead: Promise<Response> | undefined;
const interact = (action: () => void) => act(async () => { action(); await Promise.resolve(); });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 15)); });
const button = (text: string) => {
  const item = [...document.body.querySelectorAll("button")].find((entry) => entry.textContent?.trim() === text);
  if (!item) throw new Error(`missing button: ${text}`);
  return item;
};
const input = (label: string) => {
  const item = [...host.querySelectorAll("input")].find((entry) => (entry.getAttribute("aria-label") || entry.closest("label")?.querySelector("span")?.textContent) === label);
  if (!item) throw new Error(`missing input: ${label}`);
  return item;
};
const type = async (label: string, value: string) => {
  await interact(() => {
    const target = input(label);
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(target, value);
    target.dispatchEvent(new Event("input", { bubbles: true }));
  });
};
const mutations = () => requests.filter((request) => request.url === path && request.init?.method === "PUT");
const renderAccount = async (permissions = ["settings.manage"]) => {
  const user: User = { id: "u", username: "user", role: "user", enabled: true, permissions, is_admin: false };
  await interact(() => root.render(createElement(QueryClientProvider, { client }, createElement(MemoryRouter, { initialEntries: ["/account?tab=services"] }, createElement(AccountPage, { user, onLogout: () => undefined })))));
  await settle();
};
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  policy = defaultPolicy(); requests = []; queueReads = 0; getStatus = 200; putStatus = 200; servicesPostStatus = 200; networkReadFailure = false;
  failurePayload = undefined; applyPut = true; failReadback = false; pendingRead = undefined;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    requests.push({ url, init });
    if (url === path) {
      if (init?.method === "PUT") {
        if (putStatus !== 200) return json({ detail: "qB 队列策略保存失败" }, putStatus);
        if (applyPut) Object.assign(policy.preferences, JSON.parse(body(init)));
        policy.queue_enabled = policy.preferences.queueing_enabled as boolean;
        return json(policy);
      }
      queueReads += 1;
      if (networkReadFailure) throw new Error("private-network-details");
      if (pendingRead) return pendingRead;
      if (getStatus !== 200 || (failReadback && queueReads > 1)) return json(failurePayload ?? { detail: "qB 暂不可用" }, 502);
      return json(policy);
    }
    if (url === "/api/settings" && init?.method === "POST" && servicesPostStatus !== 200) return json({ detail: "连接保存失败" }, servicesPostStatus);
    if (url === "/api/settings") return json({ services: { qb_url: "http://qb", stalled_download_scheduler_enabled: true, stalled_download_timeout_hours: 6, post_seed_transcode_enabled: false, post_seed_transcode_ratio: 1.4 }, ai: {} });
    return json({ ok: true, items: [], account: null });
  });
});
afterEach(async () => { await interact(() => root.unmount()); client.clear(); host.remove(); vi.unstubAllGlobals(); });

describe("qB queue policy in service settings", () => {
  it("reads actual values without writes and keeps legacy tasks strictly read-only", async () => {
    await renderAccount();
    expect(host.textContent).toContain("qB 队列策略");
    expect(input("慢速下载阈值（KiB/s）").value).toBe("2");
    expect(button("保存 qB 队列策略").disabled).toBe(true);
    expect(mutations()).toHaveLength(0);
    expect(host.textContent).toContain("已暂停"); expect(host.textContent).toContain("运行中"); expect(host.textContent).toContain("未知");
    expect(host.textContent).toContain("请在 qB 中手动确认");
    expect([...document.body.querySelectorAll("button")].some((item) => /恢复.*任务/.test(item.textContent || ""))).toBe(false);
    expect(host.textContent).not.toContain("卡死任务自动让路");
    expect(host.textContent).toContain("达到分享率后预转码并安全替换");
  });
  it("sends only changed fields including false then verifies using a fresh GET", async () => {
    await renderAccount();
    await interact(() => input("慢速种子不计入队列限制").click());
    await type("慢速下载阈值（KiB/s）", "5");
    await interact(() => button("保存 qB 队列策略").click()); await settle();
    expect(mutations()).toHaveLength(1);
    expect(JSON.parse(body(mutations()[0].init))).toEqual({ dont_count_slow_torrents: false, slow_torrent_dl_rate_threshold: 5 });
    expect(queueReads).toBe(2);
    expect(host.textContent).toContain("已保存并确认 qB 当前值");
    expect(button("保存 qB 队列策略").disabled).toBe(true);
  });
  it("does not replay policy when the general services form is saved", async () => {
    await renderAccount(); await type("慢速下载阈值（KiB/s）", "8");
    await interact(() => button("保存").click()); await settle();
    const post = requests.find((request) => request.url === "/api/settings" && request.init?.method === "POST");
    expect(post).toBeDefined();
    expect(JSON.parse(body(post?.init))).toEqual({ services: { qb_url: "http://qb", post_seed_transcode_enabled: false, post_seed_transcode_ratio: 1.4 } });
    expect(mutations()).toHaveLength(0);
    expect(input("慢速下载阈值（KiB/s）").value).toBe("8");
  });
  it.each(["", "0", "-1", "1.5", "9007199254740992"])("rejects a non-positive integer draft %s without PUT", async (value) => {
    await renderAccount(); await type("慢速判定时间（秒）", value);
    expect(button("保存 qB 队列策略").disabled).toBe(true); expect(mutations()).toHaveLength(0);
    expect(host.textContent).toContain("请输入正整数");
  });
  it("disables unsupported or missing values without filling defaults or showing unknown prefs", async () => {
    policy.supported_fields = ["queueing_enabled", "dont_count_slow_torrents", "slow_torrent_dl_rate_threshold", "secret_field"];
    delete policy.preferences.dont_count_slow_torrents; policy.preferences.secret_field = "private-value";
    await renderAccount();
    expect(input("慢速种子不计入队列限制").disabled).toBe(true);
    expect(input("慢速上传阈值（KiB/s）").disabled).toBe(true);
    expect(input("慢速上传阈值（KiB/s）").value).toBe("");
    expect(host.textContent).not.toContain("private-value");
    expect(mutations()).toHaveLength(0);
  });
  it("warns when queueing is disabled and applies changes only after explicit save", async () => {
    policy.preferences.queueing_enabled = false; policy.queue_enabled = false;
    await renderAccount(); expect(host.textContent).toContain("qB 队列已关闭");
    expect(input("启用 qB 队列").checked).toBe(false); expect(mutations()).toHaveLength(0);
    await interact(() => input("启用 qB 队列").click());
    expect(mutations()).toHaveLength(0); await interact(() => button("保存 qB 队列策略").click()); await settle();
    expect(JSON.parse(body(mutations()[0].init))).toEqual({ queueing_enabled: true });
  });
  it("shows loading without enabled inputs and offers a read-only retry on unavailable qB", async () => {
    let release!: (response: Response) => void; pendingRead = new Promise((resolve) => { release = resolve; });
    await renderAccount(); expect(host.textContent).toContain("正在读取 qB 队列策略");
    expect(host.querySelector('input[aria-label="启用 qB 队列"]')).toBeNull();
    await interact(() => release(json({ detail: "qB 暂不可用" }, 502))); await settle();
    expect(host.textContent).toContain("暂无法读取 qB 队列策略");
    pendingRead = undefined; await interact(() => button("重新读取").click()); await settle();
    expect(input("启用 qB 队列").checked).toBe(true); expect(mutations()).toHaveLength(0);
  });
  it.each(["mismatch", "unavailable", "rejected"])("never announces save success when readback is %s", async (mode) => {
    await renderAccount(); applyPut = mode !== "mismatch"; failReadback = mode === "unavailable"; putStatus = mode === "rejected" ? 422 : 200;
    await type("慢速下载阈值（KiB/s）", "10");
    await interact(() => button("保存 qB 队列策略").click()); await settle();
    expect(host.textContent).not.toContain("已保存并确认 qB 当前值");
    expect(host.querySelector('[role="alert"]')?.textContent).toBeTruthy();
    expect(input("慢速下载阈值（KiB/s）").value).toBe("10");
  });
  it("reports historical query failure separately from an empty list", async () => {
    policy.legacy_query_status = "unavailable"; policy.legacy_managed_paused = [];
    await renderAccount(); expect(host.textContent).toContain("历史任务状态暂不可查询"); expect(mutations()).toHaveLength(0);
  });
  it("guards queue drafts on tab leave and requires the card save rather than parent save", async () => {
    await renderAccount(); await type("慢速下载阈值（KiB/s）", "8");
    const beforeUnload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(beforeUnload);
    expect(beforeUnload.defaultPrevented).toBe(true);
    await interact(() => button("账户").click());
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain("请先在 qB 队列策略卡片独立保存");
    expect(button("保存并离开").disabled).toBe(true);
    expect(mutations()).toHaveLength(0);
    await interact(() => button("留在此页").click());
    expect(input("慢速下载阈值（KiB/s）").value).toBe("8");
    await interact(() => button("保存 qB 队列策略").click()); await settle();
    await interact(() => button("账户").click());
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(host.querySelector('input[aria-label="慢速下载阈值（KiB/s）"]')).toBeNull();
    expect(mutations()).toHaveLength(1);
  });
  it("allows explicit discard of a queue draft without saving it", async () => {
    await renderAccount(); await type("慢速判定时间（秒）", "120");
    await interact(() => button("账户").click());
    expect(document.querySelector('[role="dialog"]')).not.toBeNull();
    await interact(() => button("不保存离开").click());
    expect(document.querySelector('[role="dialog"]')).toBeNull(); expect(mutations()).toHaveLength(0);
  });
  it("shows only whitelisted historical fields from GET 502 and leaves editing unavailable", async () => {
    getStatus = 502;
    failurePayload = { detail: { message: "private-error-message", credentials: "private-password", preferences: { qb_password: "private-token" }, legacy_query_status: "unavailable", legacy_managed_paused: [
      { hash: "oldhash", name: "旧记录任务", state: "", status: "unknown", password: "private-row-secret" },
    ] } };
    await renderAccount();
    expect(host.textContent).toContain("旧记录任务"); expect(host.textContent).toContain("未知");
    expect(host.textContent).toContain("历史任务状态暂不可查询");
    expect(host.textContent).toContain("暂无法读取 qB 队列策略");
    expect(host.textContent).not.toMatch(/private-|oldhash/);
    expect(host.querySelector('input[aria-label="启用 qB 队列"]')).toBeNull(); expect(mutations()).toHaveLength(0);
  });
  it("rereads live qB values and history on every services reentry without writing", async () => {
    await renderAccount();
    await interact(() => button("账户").click());
    policy.preferences.slow_torrent_dl_rate_threshold = 29;
    policy.legacy_managed_paused = [{ hash: "new", name: "外部新增暂停任务", state: "pausedDL", status: "paused" }];
    await interact(() => button("服务连接").click()); await settle();
    expect(queueReads).toBe(2);
    expect(input("慢速下载阈值（KiB/s）").value).toBe("29");
    expect(host.textContent).toContain("外部新增暂停任务");
    expect(host.querySelector('section[aria-label="qB 队列策略"] h2')?.textContent).toBe("qB 下载队列");
    expect(mutations()).toHaveLength(0);
  });
  it("rereads a disconnected qB on services reentry and disables stale controls", async () => {
    await renderAccount(); await interact(() => button("账户").click()); getStatus = 502;
    await interact(() => button("服务连接").click()); await settle();
    expect(queueReads).toBe(2); expect(host.textContent).toContain("暂无法读取 qB 队列策略");
    expect(input("启用 qB 队列").disabled).toBe(true); expect(mutations()).toHaveLength(0);
    const history = host.querySelector('section[aria-label="qB 队列策略"] .openlist-settings');
    expect(history?.textContent).toContain("历史任务状态暂不可查询"); expect(history?.textContent).not.toMatch(/已暂停|运行中/);
  });
  it.each([["qBittorrent 地址", "http://new-qb"], ["qB 用户名", "new-user"], ["qB 密码", "new-test-password"]])("refreshes queue values after changing %s while protecting a separate queue draft", async (label, value) => {
    await renderAccount(); await type("慢速下载阈值（KiB/s）", "8"); await type(label, value);
    policy.preferences.slow_torrent_dl_rate_threshold = 17; policy.preferences.slow_torrent_ul_rate_threshold = 44;
    policy.legacy_managed_paused = [{ hash: "new", name: "新连接任务", state: "pausedDL", status: "paused" }];
    await interact(() => button("保存").click()); await settle();
    expect(queueReads).toBe(2);
    expect(input("慢速下载阈值（KiB/s）").value).toBe("8");
    expect(input("慢速上传阈值（KiB/s）").value).toBe("44"); expect(host.textContent).toContain("新连接任务");
    expect(mutations()).toHaveLength(0);
    await interact(() => button("账户").click()); expect(button("保存并离开").disabled).toBe(true);
  });
  it("marks cached history unknown on a network refresh failure while retaining queue drafts", async () => {
    await renderAccount(); await type("慢速下载阈值（KiB/s）", "8"); await type("qBittorrent 地址", "http://new-qb"); networkReadFailure = true;
    await interact(() => button("保存").click()); await settle();
    expect(queueReads).toBe(2);
    const history = host.querySelector('section[aria-label="qB 队列策略"] .openlist-settings');
    expect(history?.textContent).toContain("旧暂停任务"); expect(history?.textContent).toContain("已运行任务");
    expect(history?.textContent).toContain("未知"); expect(history?.textContent).toContain("历史任务状态暂不可查询");
    expect(history?.textContent).not.toMatch(/已暂停|运行中/); expect(host.textContent).not.toContain("private-network-details");
    expect(input("慢速下载阈值（KiB/s）").value).toBe("8"); expect(input("慢速下载阈值（KiB/s）").disabled).toBe(true);
    await interact(() => button("账户").click()); expect(button("保存并离开").disabled).toBe(true); expect(mutations()).toHaveLength(0);
  });
  it("keeps a queue draft protected if a new connection does not support that field", async () => {
    await renderAccount(); await type("慢速下载阈值（KiB/s）", "8"); await type("qBittorrent 地址", "http://new-qb");
    policy.supported_fields = fields.filter((field) => field !== "slow_torrent_dl_rate_threshold"); delete policy.preferences.slow_torrent_dl_rate_threshold;
    await interact(() => button("保存").click()); await settle();
    expect(queueReads).toBe(2);
    expect(input("慢速下载阈值（KiB/s）").value).toBe("8"); expect(input("慢速下载阈值（KiB/s）").disabled).toBe(true);
    expect(button("保存 qB 队列策略").disabled).toBe(true); expect(mutations()).toHaveLength(0);
    await interact(() => button("账户").click()); expect(button("保存并离开").disabled).toBe(true);
  });
  it("refreshes queue after the OpenList test saves changed qB connection fields", async () => {
    await renderAccount(); await type("qBittorrent 地址", "http://new-qb");
    policy.preferences.slow_torrent_ul_rate_threshold = 55;
    await interact(() => button("测试连接").click()); await settle();
    expect(queueReads).toBe(2); expect(input("慢速上传阈值（KiB/s）").value).toBe("55"); expect(mutations()).toHaveLength(0);
  });
  it("does not refresh queue for unrelated settings or failed qB connection saves", async () => {
    await renderAccount(); await type("最大分享率", "2");
    await interact(() => button("保存").click()); await settle(); expect(queueReads).toBe(1);
    await type("qBittorrent 地址", "http://new-qb"); servicesPostStatus = 502;
    await interact(() => button("保存").click()); await settle(); expect(queueReads).toBe(1); expect(mutations()).toHaveLength(0);
  });
  it("does not query or render the card without settings permission", async () => {
    await renderAccount([]); expect(host.textContent).not.toContain("qB 队列策略"); expect(queueReads).toBe(0);
  });
});
