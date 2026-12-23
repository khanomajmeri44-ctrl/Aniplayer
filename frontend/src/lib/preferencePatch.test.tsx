// @vitest-environment happy-dom
import { act, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { i18nStore, setI18nStorageForTests } from "../i18n";
import { bumpSessionEpoch, currentSessionEpoch } from "./sessionEpoch";
import { usePreferencePatches } from "./preferencePatch";
import { UNAUTHORIZED_EVENT } from "./api";
import type { Preferences } from "../types";

class MemoryStorage implements Storage {
  private data = new Map<string, string>();
  get length() { return this.data.size; }
  clear() { this.data.clear(); }
  getItem(key: string) { return this.data.has(key) ? this.data.get(key)! : null; }
  key(index: number) { return [...this.data.keys()][index] ?? null; }
  removeItem(key: string) { this.data.delete(key); }
  setItem(key: string, value: string) { this.data.set(key, String(value)); }
}

type PatchEntry = { body: Record<string, unknown>; headers: Headers };
type GetEntry = { headers: Headers };

/** 可编程响应队列：按到达顺序消费；deferred 允许测试控制完成时机。 */
class Deferred<T> {
  promise: Promise<T>;
  resolve!: (value: T) => void;
  reject!: (reason?: unknown) => void;
  settled = false;
  constructor() {
    this.promise = new Promise((resolve, reject) => { this.resolve = (v) => { this.settled = true; resolve(v); }; this.reject = (r) => { this.settled = true; reject(r instanceof Error ? r : new Error(String(r))); }; });
  }
}

let storage: MemoryStorage;
let queryClient: QueryClient;
let patchRequests: PatchEntry[] = [];
let getRequests: GetEntry[] = [];
let patchQueue: Array<{ deferred: Deferred<Response>; body: Record<string, unknown> }> = [];
let getQueue: Array<Deferred<Response>> = [];
let serverPreferences: Preferences = {};
let unauthorizedEvents = 0;

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

async function settle(rounds = 6): Promise<void> {
  for (let i = 0; i < rounds; i += 1) await new Promise((resolve) => setTimeout(resolve, 0));
}

interface ProbeApi { updatePrefs: (patch: Partial<Preferences>) => void; applyServerLanguage: (value: unknown) => void }
let probe: ProbeApi | null = null;

function TestProbe({ userId }: { userId?: string }) {
  const api = usePreferencePatches(userId);
  useEffect(() => { probe = api; });
  return null;
}

let host: HTMLDivElement | undefined;
let root: Root | null = null;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  storage = new MemoryStorage();
  setI18nStorageForTests(storage);
  serverPreferences = {};
  patchRequests = [];
  getRequests = [];
  patchQueue = [];
  getQueue = [];
  unauthorizedEvents = 0;
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: 0 } } });
  queryClient.setQueryData(["preferences"], { ok: true, preferences: serverPreferences });
  window.addEventListener(UNAUTHORIZED_EVENT, countUnauthorized);
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    const path = String(url);
    const headers = new Headers(init.headers);
    if (path === "/api/v1/preferences" && init.method === "PATCH") {
      const body = JSON.parse(typeof init.body === "string" ? init.body : "{}") as Record<string, unknown>;
      patchRequests.push({ body, headers });
      const deferred = new Deferred<Response>();
      patchQueue.push({ deferred, body });
      return deferred.promise;
    }
    if (path === "/api/v1/preferences") {
      getRequests.push({ headers });
      const deferred = new Deferred<Response>();
      getQueue.push(deferred);
      return deferred.promise;
    }
    return jsonResponse({ ok: true }, 200);
  }));
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  act(() => {
    root!.render(createElement(QueryClientProvider, { client: queryClient }, createElement(TestProbe, { userId: "user-a" })));
  });
});

function countUnauthorized() { unauthorizedEvents += 1; }

afterEach(() => {
  window.removeEventListener(UNAUTHORIZED_EVENT, countUnauthorized);
  act(() => { root?.unmount(); });
  root = null;
  host?.remove();
  setI18nStorageForTests(null);
  i18nStore.setLocale("zh-Hans", { persist: false });
  i18nStore.setLanguagePersistence("unknown");
  vi.unstubAllGlobals();
  probe = null;
});

function succeedPatch(echo: Preferences) {
  return (entry: { deferred: Deferred<Response> }) => entry.deferred.resolve(jsonResponse({ ok: true, preferences: echo }));
}

describe("偏好语言保存防线（B1 七断言）", () => {
  it("① ja→en 快速切换：同会话串行按用户顺序提交，终态为最后选择（刷新/重登录同义）", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    act(() => { probe!.updatePrefs({ ui_language: "en" }); });
    await settle();
    // 第二条在第一条响应前排队（scope 串行）；第一条回包后才发出第二条。
    expect(patchRequests.length).toBe(1);
    succeedPatch({ ui_language: "ja" })(patchQueue[0]);
    await settle();
    expect(patchRequests.length).toBe(2);
    // 串行提交：按用户顺序（ja 先 en 后）——发送顺序即保护。
    expect(patchQueue[0].body.ui_language).toBe("ja");
    expect(patchQueue[1].body.ui_language).toBe("en");
    succeedPatch({ ui_language: "en" })(patchQueue[1]);
    await settle();
    // 缓存/语言终态 = 最后一次成功选择 en。
    expect(queryClient.getQueryData<{ preferences: Preferences }>(["preferences"])?.preferences.ui_language).toBe("en");
    expect(i18nStore.locale).toBe("en");
    expect(i18nStore.languagePersistence).toBe("saved");
    // 「刷新后仍是最后选择」：GET 回读 en 驱动账号校正。
    act(() => { probe!.applyServerLanguage("en"); });
    expect(i18nStore.locale).toBe("en");
    expect(storage.getItem("ab-lang-last")).toBe("en");
  });

  it("② 登出后迟到成功响应整体 no-op（不写缓存/快照/持久化状态）", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    await settle();
    const snapshotAtClick = storage.getItem("ab-lang-last");
    bumpSessionEpoch(); // 注销开始
    patchQueue[0].deferred.resolve(jsonResponse({ ok: true, preferences: { ui_language: "en" } }));
    await settle();
    // 迟到响应被丢弃：缓存保持点击时的乐观值 ja（响应里的 en 不落缓存），
    // 快照不变、持久化状态不更新。
    expect(queryClient.getQueryData<{ preferences: Preferences }>(["preferences"])?.preferences.ui_language).toBe("ja");
    expect(storage.getItem("ab-lang-last")).toBe(snapshotAtClick);
    expect(i18nStore.languagePersistence).toBe("unknown");
  });

  it("③ 服务端账号比对拒绝（跨标签页换号）：409 account_mismatch 不登出、不写快照、排队旧请求作废", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    await settle();
    // 409 到达前已排队的第二条（跨标签页场景：本标签页不知道身份已换）。
    act(() => { probe!.updatePrefs({ ui_language: "en" }); });
    await settle();
    const epochBefore = currentSessionEpoch();
    const snapshotBefore = storage.getItem("ab-lang-last");
    patchQueue[0].deferred.resolve(jsonResponse({ ok: false, code: "preferences.account_mismatch" }, 409));
    await settle();
    // 代次推进（排队请求作废）+ auth 失效重取，未广播登出、不写设备快照。
    expect(currentSessionEpoch()).toBe(epochBefore + 1);
    expect(unauthorizedEvents).toBe(0);
    expect(storage.getItem("ab-lang-last")).toBe(snapshotBefore);
    // 排队中的第二条 PATCH 因代次推进在发送前被拦截（零新请求）。
    expect(patchRequests.length).toBe(1);
    expect(queryClient.getQueryState(["auth"])?.fetchStatus).not.toBe("idle");
  });

  it("④ A→注销→重登 A：排队旧请求未发出（fetch 桩断言零新请求）", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    await settle();
    // 第一条在途未决（串行队列占用中），第二条排队。
    act(() => { probe!.updatePrefs({ ui_language: "en" }); });
    await settle();
    expect(patchRequests.length).toBe(1);
    bumpSessionEpoch(); // 注销 + 同账号重登：代次推进
    patchQueue[0].deferred.resolve(jsonResponse({ ok: true, preferences: { ui_language: "ja" } }));
    await settle();
    // 第二条恢复执行时发送前校验失败：从未发出。
    expect(patchRequests.length).toBe(1);
  });

  it("⑤ 旧会话迟到 401 不广播登出（新会话保持有效）", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    await settle();
    const epochAtSend = currentSessionEpoch();
    bumpSessionEpoch(); // 旧会话注销，新会话登录
    expect(epochAtSend).not.toBe(currentSessionEpoch());
    patchQueue[0].deferred.resolve(jsonResponse({ detail: "Not authenticated" }, 401));
    await settle();
    expect(unauthorizedEvents).toBe(0);
  });

  it("⑥ ja 成功→en 失败且 GET 也失败：UI 与设备快照回退确认值 ja", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    await settle();
    succeedPatch({ ui_language: "ja" })(patchQueue[0]);
    await settle();
    expect(i18nStore.locale).toBe("ja");
    expect(i18nStore.languagePersistence).toBe("saved");
    act(() => { probe!.updatePrefs({ ui_language: "en" }); });
    await settle();
    patchQueue[1].deferred.resolve(jsonResponse({ ok: false }, 500));
    await settle(2);
    // 最新失败 → 重读服务端；GET 也失败 → 回退确认值 ja（含设备快照）。
    expect(getQueue.length).toBeGreaterThan(0);
    getQueue[0].reject(new TypeError("Failed to fetch"));
    await settle(8);
    expect(i18nStore.locale).toBe("ja");
    expect(storage.getItem("ab-lang-last")).toBe("ja");
    expect(document.documentElement.lang).toBe("ja");
  });

  it("⑦ 旧后端忽略 ui_language 键：设备切换生效，账号标记未持久化（不误报成功）", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "en" }); });
    await settle();
    patchQueue[0].deferred.resolve(jsonResponse({ ok: true, preferences: {} }));
    await settle();
    expect(i18nStore.locale).toBe("en");
    expect(storage.getItem("ab-lang-last")).toBe("en");
    expect(i18nStore.languagePersistence).toBe("device-only");
  });

  it("附带：PATCH 请求携带 expected_user_id 与 X-UI-Locale 头", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    await settle();
    expect(patchRequests[0].body.expected_user_id).toBe("user-a");
    expect(patchRequests[0].headers.get("X-UI-Locale")).toBe("ja");
  });

  it("回归：快速切换 ja→en 后 pending 计数不泄漏，后续服务端校正正常生效", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    act(() => { probe!.updatePrefs({ ui_language: "en" }); });
    await settle();
    succeedPatch({ ui_language: "ja" })(patchQueue[0]);
    await settle();
    succeedPatch({ ui_language: "en" })(patchQueue[1]);
    await settle();
    // 若旧序号 onSuccess 未递减 pendingLanguageRef，此处会被永久阻塞。
    act(() => { probe!.applyServerLanguage("zh-Hant"); });
    expect(i18nStore.locale).toBe("zh-Hant");
  });

  it("回归：applyServerLanguage 引用在重渲染间保持稳定", () => {
    const first = probe!.applyServerLanguage;
    act(() => {
      root!.render(createElement(QueryClientProvider, { client: queryClient }, createElement(TestProbe, { userId: "user-a" })));
    });
    expect(probe!.applyServerLanguage).toBe(first);
  });

  it("回归：切换账号重置 persistence 状态与 pending/confirmed 缓存", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    await settle();
    succeedPatch({ ui_language: "ja" })(patchQueue[0]);
    await settle();
    expect(i18nStore.languagePersistence).toBe("saved");

    act(() => {
      root!.render(createElement(QueryClientProvider, { client: queryClient }, createElement(TestProbe, { userId: "user-b" })));
    });
    expect(i18nStore.languagePersistence).toBe("unknown");
    // 新账号服务端校正不应被旧账号残留状态阻塞。
    act(() => { probe!.applyServerLanguage("en"); });
    expect(i18nStore.locale).toBe("en");
    expect(i18nStore.languagePersistence).toBe("saved");
  });

  it("回归：跨会话代次（A→登出→A）在途旧请求不阻塞新会话 applyServerLanguage", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    await settle();
    bumpSessionEpoch();
    // 旧代次请求尚未返回或已丢弃，新代次服务端校正应立即生效。
    act(() => { probe!.applyServerLanguage("en"); });
    expect(i18nStore.locale).toBe("en");
  });

  it("回归：双失败回退同步恢复 React Query preferences 缓存为确认值", async () => {
    act(() => { probe!.updatePrefs({ ui_language: "ja" }); });
    await settle();
    succeedPatch({ ui_language: "ja" })(patchQueue[0]);
    await settle();

    act(() => { probe!.updatePrefs({ ui_language: "en" }); });
    await settle();
    expect(queryClient.getQueryData<{ preferences: Preferences }>(["preferences"])?.preferences.ui_language).toBe("en");

    patchQueue[1].deferred.resolve(jsonResponse({ ok: false }, 500));
    await settle(2);
    getQueue[0].reject(new TypeError("Failed to fetch"));
    await settle(8);

    expect(i18nStore.locale).toBe("ja");
    expect(queryClient.getQueryData<{ preferences: Preferences }>(["preferences"])?.preferences.ui_language).toBe("ja");
  });
});
