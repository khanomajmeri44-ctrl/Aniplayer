import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { EpisodeStartupAttempt, boundedStartupSubtitles, startupResumePosition, watchProgressCompleted } from "./episodeStartup";
import type { WatchProgress } from "../types";

const progress: WatchProgress = { bangumi_id: 12, episode: 2, file: 0, position: 45, duration: 1400, updated_at: 1, completed: false };
const identity = { bangumiId: 12, episode: 2, file: 0 };
function response(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), { status, headers: { "content-type": "application/json" } });
}
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("episode startup reads", () => {
  it("replays actual shared transport phases to a later consumer without another read", async () => {
    let requests = 0;
    vi.stubGlobal("fetch", () => { requests++; return Promise.resolve(new Response('{}', { headers: { "content-type": "application/json", "server-timing": "app;dur=17" } })); });
    const attempt = new EpisodeStartupAttempt(identity);
    const prewarm = attempt.consume(new AbortController().signal);
    await Promise.all(Object.values(prewarm));
    const observations: unknown[] = [];
    const formal = attempt.consume(new AbortController().signal, (stage, _status, timings) => { if (stage === "metadata") observations.push(timings); });
    await Promise.all(Object.values(formal));
    expect(requests).toBe(3);
    expect(observations).toEqual([[expect.objectContaining({ serverAppMs: 17, status: 200, outcome: "complete" })]]);
  });
  it("keeps successful transport results when a diagnostic observer throws", async () => {
    vi.stubGlobal("fetch", (path: string) => Promise.resolve(response(path.includes("video/meta") ? { duration: 1400 } : {})));
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal, () => { throw new Error("observer failed"); });
    expect(await reads.metadata).toEqual({ duration: 1400 });
    expect(await reads.subtitles).toEqual([]);
    expect(await reads.progress).toEqual({});
  });

  it("preserves the original read error when its diagnostic observer throws", async () => {
    vi.stubGlobal("fetch", (path: string) => Promise.resolve(response({}, path.includes("subtitles") ? 503 : 200)));
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal, () => { throw new Error("observer failed"); });
    await expect(reads.subtitles).rejects.toMatchObject({ status: 503 });
    await Promise.all([reads.metadata, reads.progress]);
  });

  it("does not report stages from a canceled consumer into the next page", async () => {
    const settled: string[] = [];
    vi.stubGlobal("fetch", () => new Promise(() => undefined));
    const controller = new AbortController();
    const reads = new EpisodeStartupAttempt(identity).consume(controller.signal, (stage, status) => settled.push(`${stage}:${status}`));
    const canceled = Promise.allSettled(Object.values(reads));
    controller.abort();
    expect((await canceled).every(item => item.status === "rejected")).toBe(true);
    expect(settled).toEqual([]);
  });
  it("reports individual startup read settlement before the slow metadata finishes", async () => {
    const settled: string[] = [];
    let finishMeta!: (response: Response) => void;
    vi.stubGlobal("fetch", (path: string) => path.includes("video/meta")
      ? new Promise<Response>(resolve => { finishMeta = resolve; })
      : Promise.resolve(response(path.includes("watch-progress") ? { item: progress } : { subtitles: [] })));
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal, (stage, status) => settled.push(`${stage}:${status}`));
    await Promise.all([reads.progress, reads.subtitles]);
    expect(settled).toContain("progress:complete");
    expect(settled).toContain("subtitles:complete");
    expect(settled).not.toContain("metadata:complete");
    finishMeta(response({ duration: 1400 }));
    expect(await reads.metadata).toEqual({ duration: 1400 });
    expect(settled).toContain("metadata:complete");
  });
  it("shares metadata, subtitles and authoritative progress between two startup consumers", async () => {
    const requests: string[] = [];
    vi.stubGlobal("fetch", (path: string) => {
      requests.push(path);
      return Promise.resolve(response(path.includes("video/meta") ? { duration: 1400 } : path.includes("subtitles") ? { subtitles: [{ id: "ass-zh" }] } : { item: progress }));
    });
    const attempt = new EpisodeStartupAttempt<{ duration: number }, { id: string }>(identity);
    const speculative = attempt.consume(new AbortController().signal);
    const formal = attempt.consume(new AbortController().signal);
    expect(await formal.metadata).toEqual({ duration: 1400 });
    expect(await speculative.metadata).toEqual({ duration: 1400 });
    expect(await formal.subtitles).toEqual([{ id: "ass-zh" }]);
    expect(await speculative.progress).toEqual({ "12:2:0": progress });
    expect(requests).toEqual([
      "/api/video/meta?bangumi_id=12&episode=2&file=0",
      "/api/subtitles?bangumi_id=12&episode=2&file=0",
      "/api/v1/watch-progress/item?bangumi_id=12&episode=2&file=0",
    ]);
  });

  it("canceling speculative work leaves formal reads alive, then cancels transport when the attempt ends", async () => {
    const signals: AbortSignal[] = [];
    vi.stubGlobal("fetch", (_path: string, init: RequestInit) => {
      signals.push(init.signal!);
      return new Promise((_resolve, reject) => init.signal!.addEventListener("abort", () => reject(new DOMException("canceled", "AbortError")), { once: true }));
    });
    const attempt = new EpisodeStartupAttempt(identity);
    const speculativeController = new AbortController();
    const formalController = new AbortController();
    const speculative = attempt.consume(speculativeController.signal);
    const formal = attempt.consume(formalController.signal);
    const canceled = Promise.allSettled(Object.values(speculative));
    const completed = Promise.allSettled(Object.values(formal));
    speculativeController.abort();
    expect((await canceled).every((result) => result.status === "rejected")).toBe(true);
    expect(signals.every((signal) => !signal.aborted)).toBe(true);
    formalController.abort();
    await completed;
    expect(signals.every((signal) => signal.aborted)).toBe(true);
    expect(attempt.aborted).toBe(true);
  });

  it("falls back to all progress only for an unsupported single-item endpoint", async () => {
    const requests: string[] = [];
    vi.stubGlobal("fetch", (path: string) => {
      requests.push(path);
      if (path.includes("watch-progress/item")) return Promise.resolve(response({ detail: "not found" }, 404));
      return Promise.resolve(response(path === "/api/v1/watch-progress" ? { items: { "12:2:0": progress } } : {}));
    });
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal);
    expect(await reads.progress).toEqual({ "12:2:0": progress });
    expect(requests.filter((path) => path.startsWith("/api/v1/watch-progress"))).toHaveLength(2);
  });

  it("a missing item does not request all progress", async () => {
    const requests: string[] = [];
    vi.stubGlobal("fetch", (path: string) => { requests.push(path); return Promise.resolve(response(path.includes("watch-progress") ? { item: null } : {})); });
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal);
    expect(await reads.progress).toEqual({});
    expect(requests).not.toContain("/api/v1/watch-progress");
  });

  it("waits for the real server breakpoint beyond three seconds instead of reporting missing history", async () => {
    vi.useFakeTimers();
    let complete!: (value: Response) => void;
    vi.stubGlobal("fetch", (path: string) => path.includes("watch-progress")
      ? new Promise<Response>(resolve => { complete = resolve; })
      : Promise.resolve(response({})));
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal);
    let settled = false;
    void reads.progress.then(() => { settled = true; });
    await vi.advanceTimersByTimeAsync(3500);
    expect(settled).toBe(false);
    complete(response({ item: { ...progress, position: 1078.834138 } }));
    expect(await reads.progress).toEqual({ "12:2:0": { ...progress, position: 1078.834138 } });
  });

  it("fails a hung progress read visibly at its deadline without canceling metadata", async () => {
    vi.useFakeTimers();
    let progressSignal: AbortSignal | undefined;
    let metadataSignal: AbortSignal | undefined;
    vi.stubGlobal("fetch", (path: string, init: RequestInit) => {
      if (path.includes("video/meta")) metadataSignal = init.signal!;
      if (!path.includes("watch-progress")) return Promise.resolve(response({}));
      progressSignal = init.signal!;
      return new Promise((_resolve, reject) => init.signal!.addEventListener("abort", () => reject(new DOMException("canceled", "AbortError")), { once: true }));
    });
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal);
    const result = Promise.allSettled([reads.progress]);
    await vi.advanceTimersByTimeAsync(15_000);
    expect(await result).toMatchObject([{ status: "rejected", reason: { name: "TimeoutError" } }]);
    expect(progressSignal?.aborted).toBe(true);
    expect(metadataSignal?.aborted).toBe(false);
  });

  it("retries a transient progress read before choosing the remote breakpoint", async () => {
    vi.useFakeTimers();
    let requests = 0;
    vi.stubGlobal("fetch", (path: string) => {
      if (!path.includes("watch-progress")) return Promise.resolve(response({}));
      if (++requests === 1) return Promise.reject(new TypeError("connection reset"));
      return Promise.resolve(response({ item: progress }));
    });
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal);
    await vi.advanceTimersByTimeAsync(500);
    expect(await reads.progress).toEqual({ "12:2:0": progress });
  });

  it("shares a fresh failed-progress retry across source controls without repeating the other reads", async () => {
    const paths: string[] = [];
    let complete!: (value: Response) => void;
    vi.stubGlobal("fetch", (path: string) => {
      paths.push(path);
      if (!path.includes("watch-progress")) return Promise.resolve(response({}));
      if (paths.filter(p => p.includes("watch-progress")).length === 1) return Promise.resolve(response({}, 503));
      return new Promise<Response>(resolve => { complete = resolve; });
    });
    const attempt = new EpisodeStartupAttempt(identity);
    const initial = attempt.consume(new AbortController().signal);
    await Promise.all([initial.metadata, initial.subtitles]);
    await expect(initial.progress).rejects.toMatchObject({ status: 503 });
    const one = attempt.progressForPlayback(new AbortController().signal);
    const two = attempt.progressForPlayback(new AbortController().signal);
    complete(response({ item: progress }));
    expect(await one).toEqual({ "12:2:0": progress });
    expect(await two).toEqual({ "12:2:0": progress });
    expect(paths.filter(p => p.includes("watch-progress"))).toHaveLength(2);
    expect(paths.filter(p => p.includes("video/meta"))).toHaveLength(1);
  });

  it("cancels a source control's progress retry backoff when its last consumer leaves", async () => {
    vi.useFakeTimers();
    const paths: string[] = [];
    vi.stubGlobal("fetch", (path: string) => {
      paths.push(path);
      return path.includes("watch-progress") ? Promise.reject(new TypeError("connection reset")) : Promise.resolve(response({}));
    });
    const controller = new AbortController();
    const attempt = new EpisodeStartupAttempt(identity);
    const result = Promise.allSettled([attempt.progressForPlayback(controller.signal)]);
    await vi.advanceTimersByTimeAsync(100);
    controller.abort();
    expect(await result).toMatchObject([{ status: "rejected", reason: { name: "AbortError" } }]);
    await vi.advanceTimersByTimeAsync(2000);
    expect(paths.filter(p => p.includes("watch-progress"))).toHaveLength(1);
    expect(attempt.aborted).toBe(true);
  });

  it("reports exhausted progress transport retries as failure rather than absent history", async () => {
    vi.useFakeTimers();
    let requests = 0;
    const failure = new TypeError("connection reset");
    vi.stubGlobal("fetch", (path: string) => {
      if (!path.includes("watch-progress")) return Promise.resolve(response({}));
      requests++;
      return Promise.reject(failure);
    });
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal);
    const result = Promise.allSettled([reads.progress]);
    await vi.advanceTimersByTimeAsync(1500);
    // 7e3f634a 起 fetch 网络层 TypeError 经 api() 包成可读 ApiError(network);
    // 重试耗尽后上抛的正是包装后的错误(不再是裸 TypeError)。
    const settled = (await result)[0];
    expect(settled.status).toBe("rejected");
    const reason = (settled as PromiseRejectedResult).reason as ApiError;
    expect(reason).toBeInstanceOf(ApiError);
    expect(reason.status).toBe(0);
    expect(reason.code).toBe("network");
    expect(reason.message).toContain("connection reset");
    expect(requests).toBe(3);
  });

  it("keeps the original progress deadline when an old server requires the history endpoint", async () => {
    vi.useFakeTimers();
    let unsupported!: (value: Response) => void;
    let legacySignal: AbortSignal | undefined;
    vi.stubGlobal("fetch", (path: string, init?: RequestInit) => {
      if (path.includes("watch-progress/item")) return new Promise<Response>(resolve => { unsupported = resolve; });
      if (path === "/api/v1/watch-progress") { legacySignal = init?.signal as AbortSignal; return new Promise<Response>(() => undefined); }
      return Promise.resolve(response({}));
    });
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal);
    const result = Promise.allSettled([reads.progress]);
    await vi.advanceTimersByTimeAsync(14_000);
    unsupported(response({}, 404));
    await vi.advanceTimersByTimeAsync(1000);
    expect(await result).toMatchObject([{ status: "rejected", reason: { name: "TimeoutError" } }]);
    expect(legacySignal?.aborted).toBe(true);
  });

  it("metadata consumers share one retry sequence", async () => {
    vi.useFakeTimers();
    let metadataRequests = 0;
    vi.stubGlobal("fetch", (path: string) => {
      if (path.includes("video/meta") && ++metadataRequests === 1) return Promise.reject(new TypeError("connection reset"));
      return Promise.resolve(response(path.includes("video/meta") ? { duration: 1400 } : {}));
    });
    const attempt = new EpisodeStartupAttempt<{ duration: number }>(identity);
    const observations: unknown[] = [];
    const first = attempt.consume(new AbortController().signal, (stage, _status, timings) => { if (stage === "metadata") observations.push(timings); });
    const second = attempt.consume(new AbortController().signal);
    await vi.advanceTimersByTimeAsync(500);
    expect(await first.metadata).toEqual({ duration: 1400 });
    expect(await second.metadata).toEqual({ duration: 1400 });
    expect(metadataRequests).toBe(2);
    expect(observations).toEqual([[expect.objectContaining({ outcome: "failed", status: null }), expect.objectContaining({ outcome: "complete", status: 200 })]]);
  });

  it("metadata's deadline is shared without waiting for a hung fetch", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", (path: string) => path.includes("video/meta") ? new Promise(() => undefined) : Promise.resolve(response({})));
    const attempt = new EpisodeStartupAttempt(identity);
    const first = attempt.consume(new AbortController().signal);
    const second = attempt.consume(new AbortController().signal);
    const results = Promise.allSettled([first.metadata, second.metadata]);
    await vi.advanceTimersByTimeAsync(15_000);
    expect(await results).toMatchObject([
      { status: "rejected", reason: { name: "TimeoutError" } },
      { status: "rejected", reason: { name: "TimeoutError" } },
    ]);
  });

  it.each([401, 403, 429, 500])("HTTP %s on progress does not trigger a full-history fallback", async (status) => {
    const requests: string[] = [];
    vi.stubGlobal("fetch", (path: string) => { requests.push(path); return Promise.resolve(response({}, path.includes("watch-progress") ? status : 200)); });
    const reads = new EpisodeStartupAttempt(identity).consume(new AbortController().signal);
    await expect(reads.progress).rejects.toMatchObject({ status });
    expect(requests).not.toContain("/api/v1/watch-progress");
  });
});

describe("startup subtitle boundary", () => {
  it("lets playback proceed after 1.2 seconds while retaining the shared catalog for late attachment", async () => {
    vi.useFakeTimers();
    let complete!: (items: Array<{ id: string }>) => void;
    const catalog = new Promise<Array<{ id: string }>>((resolve) => { complete = resolve; });
    let timedOut = false;
    const bounded = boundedStartupSubtitles(catalog, new AbortController().signal, () => { timedOut = true; });
    await vi.advanceTimersByTimeAsync(1199);
    expect(timedOut).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(await bounded).toEqual({ items: [], error: "字幕加载超时，已先行播放" });
    complete([{ id: "embedded-ass-zh" }]);
    expect(await catalog).toEqual([{ id: "embedded-ass-zh" }]);
    expect(timedOut).toBe(true);
  });

  it("a ready catalog cancels the timeout instead of becoming a false late catalog", async () => {
    vi.useFakeTimers();
    let timedOut = false;
    const result = boundedStartupSubtitles(Promise.resolve([{ id: "zh" }]), new AbortController().signal, () => { timedOut = true; });
    expect(await result).toEqual({ items: [{ id: "zh" }], error: "" });
    await vi.advanceTimersByTimeAsync(1200);
    expect(timedOut).toBe(false);
  });

  it("leaving the episode cancels its subtitle wait timer", async () => {
    vi.useFakeTimers();
    let timedOut = false;
    const controller = new AbortController();
    const result = boundedStartupSubtitles(new Promise<unknown[]>(() => undefined), controller.signal, () => { timedOut = true; });
    controller.abort();
    await result;
    await vi.advanceTimersByTimeAsync(1200);
    expect(timedOut).toBe(false);
  });
});

describe("startup resume authority", () => {
  it("restarts an explicitly opened episode whose authoritative history reached its actual end", () => {
    expect(startupResumePosition({ ...progress, position: 1400, duration: 1400, completed: true }, null, 600)).toBe(0);
  });
  it("preserves an actual breakpoint inside the last ninety seconds despite the completed badge", () => {
    expect(startupResumePosition({ ...progress, position: 1350, duration: 1400, completed: true }, null, 600)).toBe(1350);
  });
  it("restarts a newer offline end but preserves a newer offline backward replay", () => {
    const pending = { mediaKey: "u:wp:12:2:0", ...identity, position: 1400, duration: 1400, revision: 2000 };
    expect(startupResumePosition(progress, pending, 700)).toBe(0);
    expect(startupResumePosition({ ...progress, position: 1400, completed: true }, { ...pending, position: 80 }, 700)).toBe(80);
  });
  it("keeps a server reset to zero ahead of stale local progress", () => {
    expect(startupResumePosition({ ...progress, position: 0 }, null, 600)).toBe(0);
  });
  it("restores a newer offline revision even when it moves backward", () => {
    const pending = { mediaKey: "u:wp:12:2:0", ...identity, position: 12, duration: 1400, revision: 2000 };
    expect(startupResumePosition({ ...progress, position: 600, updated_at: 1 }, pending, 700)).toBe(12);
  });
  it("uses local progress only when the server item is absent", () => {
    expect(startupResumePosition(undefined, null, 80)).toBe(80);
  });
});

describe("watch progress completion", () => {
  it("does not mark a short clip complete near its start", () => {
    expect(watchProgressCompleted(10, 60)).toBe(false);
    expect(watchProgressCompleted(0, 60)).toBe(false);
  });
  it("uses a proportional margin for short clips", () => {
    expect(watchProgressCompleted(47.9, 60)).toBe(false);
    expect(watchProgressCompleted(48, 60)).toBe(true);
  });
  it("keeps the ninety-second margin for normal episodes", () => {
    expect(watchProgressCompleted(509.9, 600)).toBe(false);
    expect(watchProgressCompleted(510, 600)).toBe(true);
  });
  it("treats missing or invalid durations as unfinished", () => {
    expect(watchProgressCompleted(100, 0)).toBe(false);
    expect(watchProgressCompleted(100, Number.NaN)).toBe(false);
  });
});
