import { afterEach, describe, expect, it, vi } from "vitest";
import { api, endpoints, UNAUTHORIZED_EVENT } from "./api";

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("startup request phase evidence", () => {
  it("separates response header wait from body transfer and parsing", async () => {
    let clock = 100;
    vi.spyOn(performance, "now").mockImplementation(() => clock);
    let body!: ReadableStreamDefaultController<Uint8Array>;
    const stream = new ReadableStream<Uint8Array>({ start(controller) { body = controller; } });
    vi.stubGlobal("fetch", () => {
      clock = 140;
      return Promise.resolve(new Response(stream, { headers: { "content-type": "application/json", "server-timing": 'db;dur=3, app;dur=25.5;desc="server only"', "x-request-id": "req-phase-1" } }));
    });
    const timings: unknown[] = [];
    const result = api("/api/demo", {}, timing => timings.push(timing));
    await Promise.resolve();
    clock = 190;
    body.enqueue(new TextEncoder().encode('{"ok":true,"value":7}'));
    body.close();
    await expect(result).resolves.toEqual({ ok: true, value: 7 });
    expect(timings).toEqual([{ headersMs: 40, bodyMs: 50, totalMs: 90, serverAppMs: 25.5, status: 200, outcome: "complete", requestId: "req-phase-1" }]);
  });

  it("retains the real API error when a timing observer throws", async () => {
    vi.stubGlobal("fetch", () => Promise.resolve(new Response('{"ok":false,"message":"denied"}', { status: 403, headers: { "content-type": "application/json" } })));
    await expect(api("/api/demo", {}, () => { throw new TypeError("observer failure"); })).rejects.toMatchObject({ status: 403 });
  });

  it("reports missing server timing honestly and isolates observer failure on success", async () => {
    vi.stubGlobal("fetch", () => Promise.resolve(new Response('{"ok":true}', { headers: { "content-type": "application/json", "server-timing": "app;dur=NaN" } })));
    let timing: unknown;
    await expect(api("/api/demo", {}, value => { timing = value; throw new Error("observer"); })).resolves.toEqual({ ok: true });
    expect(timing).toMatchObject({ serverAppMs: null, outcome: "complete", status: 200 });
  });

  it("does not invent response or server phases when fetch fails", async () => {
    vi.stubGlobal("fetch", () => Promise.reject(new TypeError("connection reset")));
    const timings: unknown[] = [];
    await expect(api("/api/demo", {}, timing => timings.push(timing))).rejects.toThrow(/无法连接服务器（connection reset）/);
    expect(timings).toEqual([expect.objectContaining({ headersMs: null, bodyMs: null, serverAppMs: null, status: null, outcome: "failed" })]);
  });

  it("distinguishes malformed response JSON from a completed request", async () => {
    vi.stubGlobal("fetch", () => Promise.resolve(new Response('{bad', { headers: { "content-type": "application/json" } })));
    const timings: unknown[] = [];
    await expect(api("/api/demo", {}, timing => timings.push(timing))).rejects.toBeInstanceOf(SyntaxError);
    expect(timings).toEqual([expect.objectContaining({ status: 200, outcome: "failed" })]);
  });
});

describe("typed API client", () => {
  it("announces a lost session for normal API calls only", async () => {
    const target = new EventTarget();
    vi.stubGlobal("window", target);
    const expired = vi.fn();
    target.addEventListener(UNAUTHORIZED_EVENT, expired);
    const rejectWith = (status: number) => Promise.resolve(new Response(JSON.stringify({ ok: false }), {
      status, headers: { "Content-Type": "application/json" },
    }));
    vi.stubGlobal("fetch", () => rejectWith(401));
    await expect(api("/api/v1/catalog")).rejects.toMatchObject({ status: 401 });
    expect(expired).toHaveBeenCalledTimes(1);
    await expect(api("/api/auth/login", { method: "POST", body: "{}" })).rejects.toMatchObject({ status: 401 });
    await expect(api("/api/v1/auth/state")).rejects.toMatchObject({ status: 401 });
    vi.stubGlobal("fetch", () => rejectWith(403));
    await expect(api("/api/v1/catalog")).rejects.toMatchObject({ status: 403 });
    expect(expired).toHaveBeenCalledTimes(1);
  });

  it("surfaces the request id with a user-facing API error", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(
      JSON.stringify({ ok: false, message: "请求无效" }),
      { status: 400, headers: { "Content-Type": "application/json", "X-Request-ID": "req-1" } },
    ))));
    await expect(api("/api/demo")).rejects.toMatchObject({
      message: "请求无效",
      status: 400,
      requestId: "req-1",
    });
  });

  it("adds JSON content type only when a request body is present", async () => {
    const calls: Array<[RequestInfo | URL, RequestInit | undefined]> = [];
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      calls.push([input, init]);
      return Promise.resolve(new Response(JSON.stringify({ ok: true }), { headers: { "Content-Type": "application/json" } }));
    });
    vi.stubGlobal("fetch", fetchMock);
    await api("/api/demo");
    await api("/api/demo", { method: "POST", body: "{}" });
    expect(new Headers(calls[0][1]?.headers).has("Content-Type")).toBe(false);
    expect(new Headers(calls[1][1]?.headers).get("Content-Type")).toBe("application/json");
  });
});


const cancelableEndpoints = [
  ["catalog", (signal: AbortSignal) => endpoints.catalog(false, signal)],
  ["watch progress", (signal: AbortSignal) => endpoints.watchProgress(signal)],
  ["calendar", (signal: AbortSignal) => endpoints.calendar("Sun", signal)],
  ["search", (signal: AbortSignal) => endpoints.search("title", signal)],
  ["jobs", (signal: AbortSignal) => endpoints.jobs(signal)],
] as const;

it.each(cancelableEndpoints)("cancels an outstanding %s request when its query is aborted", async (_name, request) => {
  const controller = new AbortController();
  let requestSignal: AbortSignal | null | undefined;
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    requestSignal = init?.signal;
    return new Promise<Response>((_, reject) => {
      init?.signal?.addEventListener("abort", () => reject(new DOMException("request canceled", "AbortError")), { once: true });
    });
  });
  const result = request(controller.signal).catch((error: unknown) => error);
  expect(requestSignal).toBe(controller.signal);
  controller.abort();
  await expect(result).resolves.toMatchObject({ name: "AbortError" });
});

describe("Bangumi account binding", () => {
  it("binds user-specific reads and writes to the initiating account, outside URLs and bodies", async () => {
    const calls: Array<[string, RequestInit]> = [];
    vi.stubGlobal("fetch", (url: string, init: RequestInit) => {
      calls.push([url, init]);
      return Promise.resolve(new Response(JSON.stringify({ ok: true }), { headers: { "content-type": "application/json" } }));
    });
    const owner = "player-identity";
    await endpoints.bgmSession(owner);
    await endpoints.bgmUploadSession("synthetic", "sample", owner);
    await endpoints.bgmUnbindSession(owner);
    await endpoints.bgmComments(2, owner);
    await endpoints.bgmPostComment(2, "test", owner);
    await endpoints.bgmDeleteComment(2, 3, owner);
    await endpoints.bgmRateSubject(4, 5, "", "do", owner);
    expect(calls).toHaveLength(7);
    for (const [url, init] of calls) {
      expect(new Headers(init.headers).get("X-Expected-User-Id")).toBe(owner);
      expect(url).not.toContain(owner);
      expect(typeof init.body === "string" ? init.body : "").not.toContain(owner);
    }
  });
});
