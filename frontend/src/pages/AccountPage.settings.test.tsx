// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AccountPage from "./AccountPage";
import type { User } from "../types";

const MANAGER: User = { id: "u-manager", username: "tester", role: "user", enabled: true, permissions: ["settings.manage"], is_admin: false };
const VIEWER: User = { id: "u-viewer", username: "viewer", role: "user", enabled: true, permissions: ["monitor.view"], is_admin: false };

let aisubsSettingsPatch: Record<string, any> = {};
let aisubsTestReply: unknown = { ok: true, message: "连接成功" };

const settingsPayload = () => ({
  ok: true,
  subtitles: {
    opensubtitles_enabled: true,
    opensubtitles_base_url: "https://api.opensubtitles.com/api/v1",
    opensubtitles_api_key_set: true,
    font_family: "",
    fonts: [
      { id: "f1", name: "测试字体", family: "Test Font", source: "uploaded" },
      { id: "sys", name: "系统字体", family: "System Font", source: "system" },
    ],
  },
  aisubs: {
    ...aisubsSettingsPatch,
    enabled: true,
    provider: "openrouter",
    base_url: "https://openrouter.ai/api/v1",
    model: "microsoft/mai-transcribe-2",
    api_key_set: true,
    language: "ja",
    segment_seconds: 600,
    overlap_seconds: 5,
    per_user_active_limit: 2,
    max_concurrent: 1,
    request_timeout: 420,
    max_retries: 3,
    translate_batch_size: 28,
    font_family: "",
    fonts: {},
  },
  hardsub: {
    enabled: true,
    scan_stride: 36,
    use_gpu: "auto",
    detect_language: "japan",
    text_score: 0.55,
    min_box_height: 14,
    font_family: "",
    fonts: {},
  },
  ai: { enabled: false, providers: [] },
  danmaku: { username: "old-admin", version: "1.0" },
  metadata: { default_source_priority: ["tmdb", "bangumi"], tmdb_base_url: "https://tmdb.example/api", tmdb_enabled: true },
  services: {},
});

const json = (value: unknown) => new Response(JSON.stringify(value), { status: 200, headers: { "content-type": "application/json" } });
const body = (init?: RequestInit): Record<string, any> => typeof init?.body === "string" ? JSON.parse(init.body) : {};

let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let posts: Array<Record<string, any>>;
let aisubsTests: Array<Record<string, any>>;

const interact = (action: () => void) => act(async () => { action(); await Promise.resolve(); });
const settle = async () => {
  for (let round = 0; round < 4; round += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
  }
};
const waitFor = async (predicate: () => boolean, label: string) => {
  for (let attempt = 0; attempt < 40; attempt += 1) {
    if (predicate()) return;
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
  }
  throw new Error(`timed out waiting for ${label}`);
};
const inputByLabel = (label: string) => {
  const item = [...host.querySelectorAll("input")].find((entry) => (entry.getAttribute("aria-label") || entry.closest("label")?.querySelector("span")?.textContent) === label);
  if (!item) throw new Error(`missing input: ${label}`);
  return item;
};
const type = async (label: string, value: string) => {
  await interact(() => {
    const target = inputByLabel(label);
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(target, value);
    target.dispatchEvent(new Event("input", { bubbles: true }));
  });
};
const button = (text: string) => {
  const item = [...document.body.querySelectorAll("button")].find((entry) => entry.textContent?.trim() === text);
  if (!item) throw new Error(`missing button: ${text}`);
  return item;
};
const tabLabels = () => [...host.querySelectorAll(".settings-tabs button")].map((entry) => entry.textContent?.trim());
const activeTab = () => host.querySelector(".settings-tabs button.active")?.textContent?.trim() || "";

const renderPage = async (user: User, path = "/account?tab=subtitles") => {
  await interact(() => root.render(createElement(QueryClientProvider, { client }, createElement(MemoryRouter, { initialEntries: [path] }, createElement(AccountPage, { user, onLogout: () => undefined })))));
  await settle();
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  posts = [];
  aisubsTests = [];
  aisubsSettingsPatch = {};
  aisubsTestReply = { ok: true, message: "连接成功" };
  vi.stubGlobal("fetch", (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/settings" && init?.method === "POST") {
      posts.push(body(init));
      return Promise.resolve(json(settingsPayload()));
    }
    if (url === "/api/v1/aisubs/test" && init?.method === "POST") {
      aisubsTests.push(body(init));
      return Promise.resolve(json(aisubsTestReply));
    }
    if (url === "/api/settings") return Promise.resolve(json(settingsPayload()));
    if (url === "/api/v1/aisubs/usage") return Promise.resolve(json({ ok: true, total: { jobs: 2, audio_seconds: 120, cost_usd: 0.004 } }));
    if (url === "/api/v1/media-roots") return Promise.resolve(json({ ok: true, items: [] }));
    if (url === "/api/v1/settings/qb/queue-policy") return Promise.resolve(json({ ok: true, supported_fields: [], preferences: {}, queue_enabled: true, legacy_managed_paused: [], legacy_query_status: "available", deprecated_fields: [] }));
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

describe("merged subtitle settings", () => {
  it("shows one 字幕 tab containing source, AI subtitles and font library", async () => {
    await renderPage(MANAGER);
    expect(tabLabels()).toContain("字幕");
    expect(tabLabels()).not.toContain("自动字幕");
    expect(activeTab()).toContain("字幕");
    expect(host.textContent).toContain("字幕与自动字幕");
    expect(host.textContent).toContain("OpenSubtitles 在线字幕");
    expect(host.textContent).toContain("AI 自动字幕");
    expect(host.textContent).toContain("性能与并发");
    expect(host.textContent).toContain("字幕字体与字体库");
    expect(host.textContent).toContain("公共媒体字体库");
    expect(host.textContent).not.toContain("普通字幕默认字体");
    expect(host.textContent).not.toContain("AutoBangumi CJK");
    expect(host.textContent).not.toContain("Haruhana");
  });

  it("saves both subtitles and aisubs sections as one draft", async () => {
    await renderPage(MANAGER);
    await type("OpenSubtitles API", "https://os.example/api");
    await type("转录模型 ID", "custom-transcribe-model");
    await interact(() => button("保存").click());
    await settle();
    expect(posts).toHaveLength(1);
    expect(posts[0].subtitles.opensubtitles_base_url).toBe("https://os.example/api");
    expect(posts[0].subtitles.font_family).toBeUndefined();
    expect(posts[0].aisubs.model).toBe("custom-transcribe-model");
    expect(posts[0].subtitles.fonts).toBeUndefined();
    expect(posts[0].aisubs.fonts_set).toBeUndefined();
  });

  it("clears saved secrets and ends the dirty state after a successful save", async () => {
    await renderPage(MANAGER);
    await type("API Key（已配置）", "sk-live-secret");
    await type("OpenSubtitles API", "https://os.example/api");
    expect(host.textContent).toContain("修改尚未保存");
    await interact(() => button("保存").click());
    await settle();
    expect(inputByLabel("API Key（已配置）").value).toBe("");
    expect(inputByLabel("OpenSubtitles API").value).toBe("https://api.opensubtitles.com/api/v1");
    expect(host.textContent).not.toContain("修改尚未保存");
  });

  it.each(["aisubs", "fonts"])("maps the legacy %s tab to the merged subtitle tab", async (legacy) => {
    await renderPage(MANAGER, `/account?tab=${legacy}`);
    expect(activeTab()).toContain("字幕");
    expect(host.textContent).toContain("字幕与自动字幕");
  });

  it("tests AI subtitles with the flat payload the backend expects", async () => {
    await renderPage(MANAGER);
    await type("转录模型 ID", "custom-transcribe-model");
    const group = host.querySelector("#subtitles-aisubs");
    const testButton = [...(group?.querySelectorAll("button") || [])].find((entry) => entry.textContent?.includes("测试连接"));
    if (!testButton) throw new Error("missing AI subtitle test button");
    await interact(() => testButton.click());
    await settle();
    expect(aisubsTests).toHaveLength(1);
    expect(aisubsTests[0].model).toBe("custom-transcribe-model");
    expect(aisubsTests[0].provider).toBe("openrouter");
    expect(aisubsTests[0].aisubs).toBeUndefined();
  });

  it("switches the ASR provider and links default base URL and model", async () => {
    await renderPage(MANAGER);
    const group = host.querySelector("#subtitles-aisubs");
    const providerTrigger = [...(group?.querySelectorAll<HTMLButtonElement>(".settings-select-trigger") || [])]
      .find((entry) => entry.textContent?.includes("OpenRouter（聚合平台"));
    if (!providerTrigger) throw new Error("missing provider select trigger");
    await interact(() => providerTrigger.click());
    await settle();
    const option = [...document.body.querySelectorAll<HTMLButtonElement>('button[role="option"]')]
      .find((entry) => entry.textContent?.includes("ElevenLabs Scribe"));
    if (!option) throw new Error("missing elevenlabs option");
    expect(option.querySelector(".settings-beta-badge")?.textContent).toBe("Beta");
    expect(providerTrigger.querySelector(".settings-beta-badge")).toBeNull();
    await interact(() => option.click());
    await settle();
    expect(providerTrigger.querySelector(".settings-beta-badge")?.textContent).toBe("Beta");
    // 默认值联动: base_url / 模型随 provider 切到 ElevenLabs 官方默认。
    expect(inputByLabel("API Base URL").value).toBe("https://api.elevenlabs.io/v1");
    expect(inputByLabel("转录模型 ID").value).toBe("scribe_v3");
    await interact(() => button("保存").click());
    await settle();
    expect(posts[0].aisubs.provider).toBe("elevenlabs");
    expect(posts[0].aisubs.base_url).toBe("https://api.elevenlabs.io/v1");
    expect(posts[0].aisubs.model).toBe("scribe_v3");
  });

  it("adds a fallback ASR model card and saves the ordered providers list", async () => {
    await renderPage(MANAGER);
    const group = host.querySelector("#subtitles-aisubs");
    const addButton = [...(group?.querySelectorAll("button") || [])].find((entry) => entry.textContent?.includes("添加备用模型"));
    if (!addButton) throw new Error("missing add fallback model button");
    await interact(() => addButton.click());
    await settle();
    const cards = group?.querySelectorAll(".ai-provider-card") || [];
    expect(cards.length).toBe(2);
    expect(cards[0].textContent).toContain("主模型");
    expect(cards[1].textContent).toContain("备用模型 1");
    // 第二张卡切到 Deepgram: base_url/模型联动官方默认。
    const cardTrigger = [...(cards[1].querySelectorAll<HTMLButtonElement>(".settings-select-trigger") || [])][0];
    if (!cardTrigger) throw new Error("missing card provider select trigger");
    await interact(() => cardTrigger.click());
    await settle();
    const option = [...document.body.querySelectorAll<HTMLButtonElement>('button[role="option"]')]
      .find((entry) => entry.textContent?.includes("Deepgram Nova-3"));
    if (!option) throw new Error("missing deepgram option");
    await interact(() => option.click());
    await settle();
    expect((cards[1].querySelector('input[placeholder="https://api.deepgram.com/v1"]') as HTMLInputElement).value).toBe("https://api.deepgram.com/v1");
    // 0 号镜像不受第二张卡影响: 顶层主模型仍是 openrouter。
    const keyInput = cards[1].querySelector('input[aria-label="第 2 个语音识别模型的 API Key"]') as HTMLInputElement;
    await interact(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(keyInput, "dg-key");
      keyInput.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await interact(() => button("保存").click());
    await settle();
    const providers = posts[0].aisubs.providers;
    expect(providers).toHaveLength(2);
    expect(providers[0].provider).toBe("openrouter");
    expect(providers[1].provider).toBe("deepgram");
    expect(providers[1].base_url).toBe("https://api.deepgram.com/v1");
    expect(providers[1].model).toBe("nova-3");
    expect(providers[1].enabled).toBe(true);
    expect(providers[1].api_key).toBe("dg-key");
    expect(posts[0].aisubs.provider).toBe("openrouter");
  });

  const clickAisubsTest = async () => {
    const group = host.querySelector("#subtitles-aisubs");
    const testButton = [...(group?.querySelectorAll("button") || [])].find((entry) => entry.textContent?.includes("测试连接"));
    if (!testButton) throw new Error("missing AI subtitle test button");
    await interact(() => testButton.click());
    await settle();
  };
  const asrCards = () => [...(host.querySelector("#subtitles-aisubs")?.querySelectorAll<HTMLElement>(".ai-provider-card") || [])];
  const asrSummary = () => [...(host.querySelector("#subtitles-aisubs")?.querySelectorAll<HTMLElement>(".success-note, .form-error") || [])]
    .filter((entry) => !entry.closest(".ai-provider-card"));

  it("tests every ASR model and shows each card's own result", async () => {
    aisubsSettingsPatch = { providers: [
      { id: "card-main", provider: "openrouter", base_url: "https://openrouter.ai/api/v1", model: "microsoft/mai-transcribe-2", enabled: true, api_key_set: true },
      { id: "card-alt", provider: "deepgram", base_url: "https://api.deepgram.com/v1", model: "nova-3", enabled: false, api_key_set: true },
      { id: "card-new", provider: "groq", base_url: "https://api.groq.com/openai/v1", model: "whisper-large-v3", enabled: true, api_key_set: false },
    ] };
    aisubsTestReply = {
      ok: false, message: "语音识别测试完成：1/2 个模型可用，其余失败（详见各模型结果）", elapsed_ms: 1840, kind: "config",
      // 顺序刻意与卡片不同: 结果按 id 对应到各自的卡片。
      results: [
        { id: "card-new", ok: false, message: "请先填写 Base URL、模型与 API Key", kind: "config", enabled: true },
        { id: "card-alt", ok: true, message: "连接成功", elapsed_ms: 910, enabled: false },
        { id: "card-main", ok: false, message: "语音识别 API Key 无效或无权限（HTTP 401）", kind: "auth", elapsed_ms: 1840, enabled: true },
      ],
    };
    await renderPage(MANAGER);
    expect(asrCards()).toHaveLength(3);
    await clickAisubsTest();
    expect(aisubsTests).toHaveLength(1);
    // 整份卡片清单(含未启用)一并提交, 由服务端逐个测试。
    const submitted = aisubsTests[0].providers as Array<Record<string, any>>;
    expect(submitted.map((entry) => [entry.id, entry.enabled])).toEqual([
      ["card-main", true], ["card-alt", false], ["card-new", true]]);
    const [main, alt, fresh] = asrCards();
    expect(main.querySelector(".form-error")?.textContent).toBe("连接失败：语音识别 API Key 无效或无权限（HTTP 401）");
    expect(main.querySelector(".success-note")).toBeNull();
    expect(alt.querySelector(".success-note")?.textContent).toBe("连接成功 · 910 ms · 当前未启用");
    expect(alt.querySelector(".form-error")).toBeNull();
    expect(fresh.querySelector(".form-error")?.textContent).toBe("连接失败：请先填写 Base URL、模型与 API Key");
    // 部分失败: 汇总行按失败展示, 不再落进绿色成功提示。
    expect(asrSummary()).toHaveLength(1);
    expect(asrSummary()[0].className).toBe("form-error");
    expect(asrSummary()[0].textContent).toContain("1/2 个模型可用");

    aisubsTestReply = {
      ok: true, message: "语音识别连接成功（3 个模型全部可用，1720 ms）", elapsed_ms: 1720, ok_count: 3, total: 3,
      results: ["card-main", "card-alt", "card-new"].map((id, index) => ({ id, ok: true, message: "连接成功", elapsed_ms: 400 + index, enabled: index !== 1 })),
    };
    await clickAisubsTest();
    expect(asrCards().every((card) => card.querySelector(".success-note") && !card.querySelector(".form-error"))).toBe(true);
    expect(asrSummary()[0].className).toBe("success-note");
    expect(asrSummary()[0].textContent).toContain("3 个模型全部可用");
    expect(asrSummary()[0].textContent).toContain("共 1720 ms");
  });

  it("keeps the single-model summary line and reports a failed test as a failure", async () => {
    const single = (ok: boolean) => ({ ok, message: ok ? "语音识别连接成功（microsoft/mai-transcribe-2，640 ms）" : "语音识别 API Key 无效或无权限（HTTP 401）",
      elapsed_ms: 640, results: [{ id: "", enabled: true, provider: "openrouter", base_url: "https://openrouter.ai/api/v1", model: "microsoft/mai-transcribe-2", ok }] });
    aisubsTestReply = single(true);
    await renderPage(MANAGER);
    await clickAisubsTest();
    // 只有一个模型: 结果只出现在汇总行, 卡片内不重复显示。
    expect(asrCards()).toHaveLength(1);
    expect(asrCards()[0].querySelector(".success-note, .form-error")).toBeNull();
    expect(asrSummary()).toHaveLength(1);
    expect(asrSummary()[0].className).toBe("success-note");
    expect(asrSummary()[0].textContent).toContain("语音识别连接成功（microsoft/mai-transcribe-2，640 ms）");

    aisubsTestReply = single(false);
    await clickAisubsTest();
    expect(asrSummary()).toHaveLength(1);
    expect(asrSummary()[0].className).toBe("form-error");
    expect(asrSummary()[0].textContent).toContain("API Key 无效");
  });

  it("keeps custom base URL and model when switching providers", async () => {
    await renderPage(MANAGER);
    await type("API Base URL", "https://proxy.example/v1");
    await type("转录模型 ID", "my-custom-stt");
    const group = host.querySelector("#subtitles-aisubs");
    const providerTrigger = [...(group?.querySelectorAll<HTMLButtonElement>(".settings-select-trigger") || [])]
      .find((entry) => entry.textContent?.includes("OpenRouter（聚合平台"));
    if (!providerTrigger) throw new Error("missing provider select trigger");
    await interact(() => providerTrigger.click());
    await settle();
    const option = [...document.body.querySelectorAll<HTMLButtonElement>('button[role="option"]')]
      .find((entry) => entry.textContent?.includes("ElevenLabs Scribe"));
    if (!option) throw new Error("missing elevenlabs option");
    await interact(() => option.click());
    await settle();
    // 显式自定义值不被联动覆盖。
    expect(inputByLabel("API Base URL").value).toBe("https://proxy.example/v1");
    expect(inputByLabel("转录模型 ID").value).toBe("my-custom-stt");
    expect(inputByLabel("转录模型 ID").placeholder).toBe("scribe_v3");
  });
});

describe("settings cleanup", () => {
  it("keeps legacy danmaku values out of the UI and save request", async () => {
    await renderPage(MANAGER, "/account?tab=danmaku");
    expect(host.textContent).not.toContain("管理员用户名");
    await type("客户端版本", "1.1");
    await interact(() => button("保存").click());
    await settle();
    expect(posts[0].danmaku).toEqual({ version: "1.1" });
  });

  it("edits TMDB settings without exposing the obsolete source order or resubmitting the API URL", async () => {
    await renderPage(MANAGER, "/account?tab=metadata");
    expect(host.textContent).not.toContain("默认来源顺序");
    expect(host.textContent).not.toContain("TMDB API");
    await interact(() => inputByLabel("启用 TMDB 元数据补全").click());
    await interact(() => button("保存").click());
    await settle();
    expect(posts[0].metadata).toEqual({ tmdb_enabled: false });
  });

  it("jumps from a Beta search result to its marked control", async () => {
    await renderPage(MANAGER);
    await type("搜索设置", "beta 截帧");
    const result = host.querySelector<HTMLButtonElement>(".settings-search-result");
    expect(result?.querySelector(".settings-beta-badge")?.textContent).toBe("Beta");
    await interact(() => result!.click());
    await waitFor(() => document.getElementById("ai-frame-identify")?.classList.contains("settings-anchor-flash") === true, "Beta toggle anchor highlight");
    expect(inputByLabel("低置信度时截取画面识别番剧").closest("label")?.querySelector(".settings-beta-badge")?.textContent).toBe("Beta");
  });
});

describe("settings search navigation", () => {
  it("finds a setting in another tab, switches tab and reveals the anchor", async () => {
    await renderPage(MANAGER);
    const search = inputByLabel("搜索设置");
    await type("搜索设置", "smtp");
    await waitFor(() => document.body.querySelector(".settings-search-results") !== null, "search results");
    const result = [...document.querySelectorAll<HTMLButtonElement>(".settings-search-result")].find((entry) => entry.querySelector("b")?.textContent === "服务端邮箱 SMTP");
    if (!result) throw new Error("missing SMTP search result");
    await interact(() => result.click());
    await waitFor(() => activeTab() === "服务连接", "services tab");
    await waitFor(() => document.getElementById("services-smtp") !== null, "smtp anchor");
    expect(host.textContent).toContain("服务端邮箱（SMTP）");
    expect(search.value).toBe("");
  });

  it("jumps within the current merged tab and highlights the font group", async () => {
    await renderPage(MANAGER);
    await type("搜索设置", "字体");
    await waitFor(() => document.body.querySelector(".settings-search-results") !== null, "search results");
    const result = [...document.querySelectorAll<HTMLButtonElement>(".settings-search-result")].find((entry) => entry.querySelector("b")?.textContent === "字幕字体与字体库");
    if (!result) throw new Error("missing font search result");
    await interact(() => result.click());
    await waitFor(() => document.getElementById("subtitles-fonts")?.classList.contains("settings-anchor-flash") === true, "font anchor highlight");
  });

  it("defaults PikPak rescue threshold to 360 hours (15 days)", async () => {
    await renderPage(MANAGER);
    await type("搜索设置", "PikPak");
    await waitFor(() => document.body.querySelector(".settings-search-results") !== null, "search results");
    const result = [...document.querySelectorAll<HTMLButtonElement>(".settings-search-result")]
      .find((entry) => entry.textContent?.includes("PikPak"));
    if (!result) throw new Error("missing PikPak search result");
    await interact(() => result.click());
    await waitFor(() => activeTab() === "服务连接", "services tab");
    expect(inputByLabel("未完成下载多少小时后自动救种").value).toBe("360");
  });

  it("defaults rolling downloads on, shows the deletion rule and saves an explicit opt-out", async () => {
    await renderPage(MANAGER, "/account?tab=services&section=pikpak");
    const rolling = inputByLabel("自动滚动下载");
    expect(rolling.checked).toBe(true);
    expect(rolling.closest("label")?.textContent).toContain("开启后由 AniPlayer 新建");
    expect(rolling.closest("label")?.textContent).toContain("无法撤销");
    expect(host.textContent).toContain("先启用自动救种");
    await interact(() => rolling.click());
    expect(rolling.checked).toBe(false);
    expect(rolling.closest("label")?.textContent).toContain("继续占用空间");
    await type("PikPak 密码", "separate-credential-draft");
    await interact(() => button("保存").click());
    await settle();
    expect(posts).toHaveLength(1);
    expect(posts[0].services.pikpak_rolling_enabled).toBe(false);
    expect(posts[0].services).not.toHaveProperty("pikpak_password");
    expect(posts[0].services).not.toHaveProperty("pikpak_refresh_token");
    expect(posts[0].services).not.toHaveProperty("pikpak_offload_status");
  });

  it("does not expose admin settings to a user without settings permission", async () => {
    await renderPage(VIEWER, "/account?tab=profile");
    await type("搜索设置", "smtp");
    expect(document.body.textContent).toContain("没有找到与「smtp」相关的设置");
    expect(tabLabels()).not.toContain("服务连接");
  });
});

describe("draft and IME safety", () => {
  it("keeps unsaved drafts when the settings query refetches (font upload path)", async () => {
    await renderPage(MANAGER);
    await type("OpenSubtitles API", "https://draft.example/api");
    // 字体库上传完成后走 settingsQuery.refetch(): 同一 ["settings"] 键的后台重取。
    await interact(() => { void client.invalidateQueries({ queryKey: ["settings"] }); });
    await settle();
    expect(inputByLabel("OpenSubtitles API").value).toBe("https://draft.example/api");
  });

  it("does not navigate when Enter confirms an IME composition in settings search", async () => {
    await renderPage(MANAGER);
    await type("搜索设置", "smtp");
    await waitFor(() => document.body.querySelector(".settings-search-results") !== null, "search results");
    const input = inputByLabel("搜索设置");
    const composing = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
    Object.defineProperty(composing, "isComposing", { value: true });
    await interact(() => input.dispatchEvent(composing));
    expect(activeTab()).toContain("字幕");
    const plain = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
    await interact(() => input.dispatchEvent(plain));
    await waitFor(() => activeTab() === "服务连接", "services tab after plain Enter");
  });
});

describe("settings navigation by task", () => {
  const visible = (anchor: string) => {
    const element = document.getElementById(anchor);
    return Boolean(element && !element.closest("[hidden]"));
  };

  it("offers personal shortcuts and opens the matching pane without exposing management entries", async () => {
    await renderPage(VIEWER, "/account");
    const links = host.querySelector(".settings-shortcuts");
    expect(links?.textContent).toContain("字幕样式");
    expect(links?.textContent).not.toContain("媒体目录");
    await interact(() => button("字幕样式").click());
    expect(visible("personal-subtitle-style")).toBe(true);
    expect(visible("personal-language")).toBe(false);
    expect(posts).toEqual([]);
  });

  it("keeps service drafts across pane changes and preserves the unsaved leave check", async () => {
    await renderPage(MANAGER, "/account?tab=services");
    expect(visible("services-qb")).toBe(true);
    expect(visible("services-smtp")).toBe(false);
    await type("qBittorrent 地址", "http://downloader.test");
    await type("搜索设置", "smtp");
    await interact(() => host.querySelector<HTMLButtonElement>(".settings-search-result")!.click());
    expect(visible("services-smtp")).toBe(true);
    expect(visible("services-qb")).toBe(false);
    expect(posts).toEqual([]);
    await interact(() => button("账户").click());
    expect(document.querySelector(".settings-leave-confirm")).toBeTruthy();
    await interact(() => button("留在此页").click());
    await interact(() => button("下载与做种").click());
    expect(visible("services-qb")).toBe(true);
    expect(inputByLabel("qBittorrent 地址").value).toBe("http://downloader.test");
    await interact(() => button("保存").click());
    await settle();
    expect(posts).toEqual([{ services: { qb_url: "http://downloader.test" } }]);
  });

  it.each([
    ["services&section=pikpak", "services-pikpak", "services-qb"],
    ["fonts", "subtitles-fonts", "subtitles-source"],
    ["aisubs", "subtitles-aisubs", "subtitles-fonts"],
  ])("resolves previous links for %s to a visible pane", async (query, target, other) => {
    await renderPage(MANAGER, "/account?tab=" + query);
    expect(visible(target)).toBe(true);
    expect(visible(other)).toBe(false);
  });

  it.each([
    ["单用户并行任务上限", "subtitles-aisubs-advanced", "单用户并行任务上限"],
    ["自动补全缺失集数", "services-downloads", "自动补全缺失集数"],
  ])("names and highlights the specific field for %s", async (query, group, label) => {
    await renderPage(MANAGER, "/account");
    await type("搜索设置", query);
    const result = host.querySelector<HTMLButtonElement>(".settings-search-result")!;
    expect(result.textContent).toContain(label);
    await interact(() => result.click());
    await waitFor(() => visible(group), "target pane");
    const field = inputByLabel(label).closest("label");
    await waitFor(() => field?.classList.contains("settings-anchor-flash") === true, "specific field");
  });

  it("makes the search shortcut usable outside inputs without hijacking text entry", async () => {
    await renderPage(MANAGER, "/account?tab=services");
    const key = () => new KeyboardEvent("keydown", { key: "/", bubbles: true, cancelable: true });
    await interact(() => document.dispatchEvent(key()));
    expect(document.activeElement).toBe(inputByLabel("搜索设置"));
    const address = inputByLabel("qBittorrent 地址");
    await interact(() => { address.focus(); address.dispatchEvent(key()); });
    expect(document.activeElement).toBe(address);
  });

  it("finds the real speech provider control and only exposes MCP to admins", async () => {
    await renderPage(MANAGER);
    await type("搜索设置", "MCP");
    expect(host.querySelector(".settings-search-result")).toBeNull();
    await type("搜索设置", "ElevenLabs");
    await interact(() => host.querySelector<HTMLButtonElement>(".settings-search-result")!.click());
    expect(visible("subtitles-elevenlabs")).toBe(true);
    expect(document.getElementById("subtitles-elevenlabs")?.querySelector('[aria-haspopup="listbox"]')).toBeTruthy();
  });
});
