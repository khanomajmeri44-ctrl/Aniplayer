// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, UNAUTHORIZED_EVENT, api, summarizeValidation } from "./api";
import { i18nStore, setI18nStorageForTests } from "../i18n";
import { bumpSessionEpoch, currentSessionEpoch } from "./sessionEpoch";

function jsonResponse(body: unknown, status: number, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
}

let fetchCalls: Array<{ url: string; init: RequestInit; headers: Headers }> = [];
let responder: (() => Response) = () => jsonResponse({ ok: true }, 200);

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  setI18nStorageForTests(null);
  fetchCalls = [];
  vi.stubGlobal("fetch", vi.fn((url: string, init: RequestInit) => {
    fetchCalls.push({ url: String(url), init, headers: new Headers(init.headers) });
    return Promise.resolve(responder());
  }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  i18nStore.setLocale("zh-Hans", { persist: false });
});

describe("api 错误协议（B1）", () => {
  it("传输矩阵：中央封装统一携带 X-UI-Locale 头", async () => {
    responder = () => jsonResponse({ ok: true }, 200);
    i18nStore.setLocale("ja", { persist: false });
    await api("/api/v1/preferences");
    expect(fetchCalls[0].headers.get("X-UI-Locale")).toBe("ja");
  });

  it("code 优先渲染：识别的 code 用前端目录按 code+params，忽略服务端 locale", async () => {
    i18nStore.setLocale("en", { persist: false });
    responder = () => jsonResponse({ ok: false, detail: "用户不存在", code: "identity.user_not_found" }, 404);
    const error = await api("/api/v1/users/x").catch((err: ApiError) => err);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).message).toBe("User not found");
    expect((error as ApiError).code).toBe("identity.user_not_found");
  });

  it("旧 403（无 code）：显示本地化通用权限提示，不透传旧中文 detail", async () => {
    i18nStore.setLocale("zh-Hant", { persist: false });
    responder = () => jsonResponse({ detail: "权限不足，请联系管理员升级权限" }, 403);
    const error = await api("/api/v1/users").catch((err: ApiError) => err);
    expect((error as ApiError).message).toBe("權限不足，請聯絡管理員升級權限");
  });

  it("422 摘要按 type+loc 生成，原始 detail 数组保留在 validation", async () => {
    i18nStore.setLocale("zh-Hans", { persist: false });
    responder = () => jsonResponse({
      detail: [
        { type: "missing", loc: ["body", "title"], msg: "Field required" },
        { type: "value_error", loc: ["body", "filters", 0], msg: "short" },
      ],
    }, 422);
    const error = await api("/api/v1/example").catch((err: ApiError) => err);
    expect((error as ApiError).message).toBe("「title」为必填项");
    expect((error as ApiError).validation?.length).toBe(2);
    // 直接单测第二类：value_error → invalid；无已知标记的自定义 type → generic
    expect(summarizeValidation([{ type: "value_error", loc: ["body", "filters", 0], msg: "x" }])).toBe("「filters」的值无效");
    expect(summarizeValidation([{ type: "enum", loc: ["query", "sort"], msg: "x" }])).toBe("「sort」的取值不被支持");
    expect(summarizeValidation([{ type: "extra_forbidden", loc: ["body", "a"], msg: "x" }])).toBe("「a」填写有误，请检查后重试");
    expect(summarizeValidation([{ type: "", msg: "x" }])).toBe("请求参数校验失败，请检查后重试");
  });

  it("无 code 通用错误回落服务端 message → HTTP 状态码兜底", async () => {
    i18nStore.setLocale("en", { persist: false });
    responder = () => jsonResponse({ ok: false, error: "boom" }, 500);
    const error = await api("/api/v1/example").catch((err: ApiError) => err);
    expect((error as ApiError).message).toBe("boom");
    responder = () => jsonResponse({}, 503);
    const fallback = await api("/api/v1/example").catch((err: ApiError) => err);
    expect((fallback as ApiError).message).toBe("Request failed (HTTP 503)");
  });

  it("迟到 401 隔离：请求代次 ≠ 当前代次时抑制登出广播", async () => {
    let unauthorizedEvents = 0;
    const handler = () => { unauthorizedEvents += 1; };
    window.addEventListener(UNAUTHORIZED_EVENT, handler);
    responder = () => jsonResponse({ detail: "Not authenticated" }, 401);
    // 以旧代次发起（模拟排队后恢复的请求），随后代次已被注销/重登推进。
    const staleEpoch = currentSessionEpoch();
    const pending = api("/api/v1/preferences", { sessionEpoch: staleEpoch });
    bumpSessionEpoch();
    const freshEpoch = currentSessionEpoch();
    const error = await pending.catch((err: ApiError) => err);
    expect((error as ApiError).status).toBe(401);
    expect(unauthorizedEvents).toBe(0);
    // 当前代次的 401 仍正常广播。
    await api("/api/v1/preferences", { sessionEpoch: freshEpoch }).catch(() => undefined);
    expect(unauthorizedEvents).toBe(1);
    window.removeEventListener(UNAUTHORIZED_EVENT, handler);
  });
});
