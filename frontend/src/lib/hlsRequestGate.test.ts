import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Hls from "hls.js";
import LightHls from "hls.js/light";
import type { HlsConfig, LoaderCallbacks, LoaderConfiguration, LoaderContext, LoaderStats } from "hls.js";
import { createGuardedHlsLoader, hasPendingMediaRequest, readMediaHttpError } from "./hlsRequestGate";

const stats: LoaderStats = { aborted: false, loaded: 0, retry: 0, total: 0, chunkCount: 0, bwEstimate: 0, loading: { start: 0, end: 0, first: 0 }, parsing: { start: 0, end: 0 }, buffering: { start: 0, end: 0, first: 0 } };
const requests: Array<{ url: string; at: number; callbacks: LoaderCallbacks<LoaderContext>; context: LoaderContext }> = [];
class Transport {
  stats = { ...stats };
  context: LoaderContext | null = null;
  abort = vi.fn();
  destroy = vi.fn();
  load(context: LoaderContext, _config: LoaderConfiguration, callbacks: LoaderCallbacks<LoaderContext>) {
    this.context = context; requests.push({ url: context.url, at: Date.now(), callbacks, context });
  }
}
const config = { ...Hls.DefaultConfig } as HlsConfig;
const policy: LoaderConfiguration = { loadPolicy: config.fragLoadPolicy.default, maxRetry: 0, timeout: 20_000, retryDelay: 0, maxRetryDelay: 0 };
function fail(index: number, code = 429, headers: Record<string, string> = { "Retry-After": "2" }) {
  const request = requests[index];
  request.callbacks.onError({ code, text: "injected" }, request.context, { getResponseHeader: (key: string) => headers[key] ?? null }, stats);
}
function load(Gate: ReturnType<typeof createGuardedHlsLoader>, url = "https://media.invalid/a.ts") {
  const loader = new Gate(config);
  loader.load({ url, responseType: "arraybuffer" }, policy, { onSuccess: vi.fn(), onError: vi.fn(), onTimeout: vi.fn() });
  return loader;
}
beforeEach(() => { requests.length = 0; vi.useFakeTimers(); vi.setSystemTime(1_700_000_000_000); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('protects main/audio transfers and their retry delay, but not completed, aborted or subtitle-only work', () => {
  const flight = (state: string, aborted = false, end = 0) => ({ state, frag: { loader: { stats: { ...stats, aborted, loading: { start: 1, first: 0, end } } } } });
  const pending = (data: unknown) => hasPendingMediaRequest({ inFlightFragments: data } as Pick<Hls, 'inFlightFragments'>);
  expect(pending({ main: flight('FRAG_LOADING') })).toBe(true);
  expect(pending({ main: flight('PARSING') })).toBe(true);
  expect(pending({ main: flight('IDLE', false, 5), audio: flight('WAITING_INIT_PTS') })).toBe(true);
  expect(pending({ main: flight('IDLE', false, 5), audio: flight('FRAG_LOADING') })).toBe(true);
  expect(pending({ main: { state: 'FRAG_LOADING_WAITING_RETRY', frag: null } })).toBe(true);
  expect(pending({ main: flight('FRAG_LOADING', false, 5) })).toBe(false);
  expect(pending({ main: flight('FRAG_LOADING', true) })).toBe(false);
  expect(pending({ main: { state: 'FRAG_LOADING', frag: null } })).toBe(false);
  expect(pending({ main: flight('IDLE', false, 5), subtitle: flight('FRAG_LOADING') })).toBe(false);
  expect(hasPendingMediaRequest(null)).toBe(false);
});

describe("真实 loader 边界的请求节流", () => {
  it("新 loader 重试同一 URL 仍遵守 Retry-After，其他资源可独立加载", () => {
    const Gate = createGuardedHlsLoader(Transport);
    load(Gate); fail(0); load(Gate);
    load(Gate, "https://media.invalid/b.ts");
    expect(requests.map((r) => r.url)).toEqual(["https://media.invalid/a.ts", "https://media.invalid/b.ts"]);
    vi.advanceTimersByTime(1_999); expect(requests).toHaveLength(2);
    vi.advanceTimersByTime(1); expect(requests).toHaveLength(3);
    expect(requests[2].at - requests[0].at).toBe(2_000);
  });
  it("destroy 取消等待，不能在退出页面后发请求", () => {
    const Gate = createGuardedHlsLoader(Transport);
    load(Gate); fail(0); const waiting = load(Gate); waiting.destroy();
    vi.advanceTimersByTime(5_000); expect(requests).toHaveLength(1);
  });
  it("额度错误锁住整个 HLS 会话，不能换 URL 绕过", () => {
    const Gate = createGuardedHlsLoader(Transport);
    load(Gate); fail(0, 429, { "X-AB-Error": "quota-exhausted" });
    load(Gate, "https://media.invalid/b.ts"); vi.advanceTimersByTime(100_000);
    expect(requests).toHaveLength(1);
  });
  it("片源变更后停止请求该 HLS 会话的其他资源", () => {
    const Gate = createGuardedHlsLoader(Transport);
    load(Gate); fail(0, 409, { "X-AB-Error": "source-changed" });
    load(Gate, "https://media.invalid/b.ts");
    vi.advanceTimersByTime(100_000);
    expect(requests).toHaveLength(1);
  });
  it("HTTP 日期等待不截短；超过预算进入终止回调", () => {
    const exhausted = vi.fn();
    const Gate = createGuardedHlsLoader(Transport, 90_000, exhausted);
    load(Gate); fail(0, 429, { "Retry-After": new Date(Date.now() + 120_000).toUTCString() });
    load(Gate); vi.advanceTimersByTime(120_000);
    expect(exhausted).toHaveBeenCalledTimes(1); expect(requests).toHaveLength(1);
  });
  it("分片 arraybuffer 错误体可以识别机器码", () => {
    const data = new TextEncoder().encode("[AB-ERROR:quota-exhausted]").buffer;
    expect(readMediaHttpError({ response: data }).bodyText).toContain("quota-exhausted");
  });
});

// Use hls.js's actual default XHR loader. Only the network is replaced; its
// synchronous onAbort/destroy behavior must not be replaced with empty mocks.
class ManualXHR {
  static instances: ManualXHR[] = [];
  readyState = 0;
  status = 0;
  statusText = "injected";
  responseType = "arraybuffer";
  responseURL = "https://media.invalid/a.ts";
  response = new ArrayBuffer(4);
  onreadystatechange: (() => void) | null = null;
  onprogress: (() => void) | null = null;
  constructor() { ManualXHR.instances.push(this); }
  open() { this.readyState = 1; }
  send() { /* The test explicitly completes the request. */ }
  abort = vi.fn();
  setRequestHeader = vi.fn();
  getResponseHeader() { return null; }
  complete(status = 200) {
    this.status = status;
    this.readyState = 4;
    this.onreadystatechange?.();
  }
}

describe.each([{ label: "full", Runtime: Hls }, { label: "light", Runtime: LightHls }])("$label hls.js XHR completion and synchronous resetLoader lifecycle", ({ Runtime }) => {
  const config = { ...Runtime.DefaultConfig } as HlsConfig;
  beforeEach(() => {
    ManualXHR.instances = [];
    vi.stubGlobal("self", globalThis);
    vi.stubGlobal("XMLHttpRequest", ManualXHR);
  });

  it.each(["success", "error", "timeout", "abort"] as const)("%s can destroy the wrapper inside its callback exactly once", (outcome) => {
    const Base = Runtime.DefaultConfig.loader;
    const destroyed = vi.spyOn(Base.prototype, "destroy");
    const aborted = vi.spyOn(Base.prototype, "abort");
    const Gate = createGuardedHlsLoader(Base);
    const loader = new Gate(config);
    const reset = () => loader.destroy(); // FragmentLoader.resetLoader contract.
    const callbacks = { onSuccess: vi.fn(reset), onError: vi.fn(reset), onTimeout: vi.fn(reset), onAbort: vi.fn(reset) };
    loader.load({ url: "https://media.invalid/a.ts", responseType: "arraybuffer" }, policy, callbacks);
    if (outcome === "success") ManualXHR.instances[0].complete();
    else if (outcome === "error") ManualXHR.instances[0].complete(500);
    else if (outcome === "timeout") vi.runAllTimers();
    else loader.abort();
    const expected = { success: "onSuccess", error: "onError", timeout: "onTimeout", abort: "onAbort" } as const;
    for (const [name, callback] of Object.entries(callbacks)) expect(callback).toHaveBeenCalledTimes(name === expected[outcome] ? 1 : 0);
    loader.destroy(); loader.abort();
    expect(destroyed).toHaveBeenCalledTimes(1);
    expect(aborted).toHaveBeenCalledTimes(outcome === "abort" ? 1 : 0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("destroy of an in-flight XHR stays silent and ignores late completion", () => {
    const Gate = createGuardedHlsLoader(Runtime.DefaultConfig.loader);
    const loader = new Gate(config);
    const callbacks = { onSuccess: vi.fn(), onError: vi.fn(), onTimeout: vi.fn(), onAbort: vi.fn() };
    loader.load({ url: "https://media.invalid/a.ts", responseType: "arraybuffer" }, policy, callbacks);
    const xhr = ManualXHR.instances[0];
    loader.destroy(); loader.destroy();
    xhr.complete(); vi.runAllTimers();
    expect(xhr.abort).toHaveBeenCalledTimes(1);
    for (const callback of Object.values(callbacks)) expect(callback).not.toHaveBeenCalled();
  });

  it("abort during Retry-After settles HLS without starting a transport", () => {
    const Gate = createGuardedHlsLoader(Transport);
    load(Gate); fail(0);
    const loader = new Gate(config);
    const onAbort = vi.fn(() => loader.destroy());
    loader.load({ url: "https://media.invalid/a.ts", responseType: "arraybuffer" }, policy, { onSuccess: vi.fn(), onError: vi.fn(), onTimeout: vi.fn(), onAbort });
    loader.abort(); loader.abort(); vi.advanceTimersByTime(10_000);
    expect(onAbort).toHaveBeenCalledTimes(1);
    expect(requests).toHaveLength(1);
    expect(loader.stats.aborted).toBe(true);
  });
});
