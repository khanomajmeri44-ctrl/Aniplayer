import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { prepareTranscode } from "./transcodePreparation";
import type { TranscodeStatus } from "./videoTypes";

const gpu: TranscodeStatus = { ok: true, key: "gpu", status: "failed", ready: false, hardware_recovery: "software" };
const cpu: TranscodeStatus = { ok: true, key: "cpu", status: "running", ready: true, playlist_url: "/cpu/index.m3u8", source: { start_time: 120, duration: 1400 }, transcoded_until: 140 };
const body = () => ({ bangumi_id: 77, episode: 21, file: 0, start_time: 123.5, profile_id: "p720", quality_height: 720,
  subtitle_id: "burn-zh", client_id: "viewer", packaging: "original-hls", replace_keys: ["previous"] });
let responses: TranscodeStatus[];
let requests: Array<{ url: string; body?: Record<string, unknown> }>;
let released: string[], started: string[];

beforeEach(() => {
  vi.useFakeTimers(); responses = []; requests = []; released = []; started = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    requests.push({ url, body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined });
    const response = responses.shift();
    if (!response) throw new Error("Unexpected network request");
    return Promise.resolve(new Response(JSON.stringify(response), { headers: { "Content-Type": "application/json" } }));
  });
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

function prepare(overrides: Partial<Parameters<typeof prepareTranscode>[0]> = {}) {
  return prepareTranscode({ body: body(), signal: new AbortController().signal, deadline: Date.now() + 90_000,
    startTime: 123.5, canceled: () => false,
    started: status => started.push(status.key), stop: lease => released.push(`${lease.key}:${lease.clientId}`), ...overrides });
}

it.each(["initial", "status", "queued"])("recovers a confirmed %s hardware failure once with identical authorized inputs and a distinct source", async stage => {
  responses = stage === "initial" ? [gpu, cpu] : [
    { ...gpu, hardware_recovery: undefined, status: stage === "queued" ? "queued" : "running" }, gpu, cpu,
  ];
  const result = prepare();
  await vi.advanceTimersByTimeAsync(stage === "queued" ? 1200 : 250);
  expect(await result).toEqual(cpu);
  const starts = requests.filter(request => request.body);
  expect(starts.at(-1)?.body).toEqual({ ...body(), software_decode: true });
  expect(starts).toHaveLength(stage === "queued" ? 3 : 2);
  expect(released).toEqual(["gpu:viewer"]);
  expect(started.at(-1)).toBe("cpu");
  if (stage === "status") expect(requests[1].url).toBe("/api/transcode/status?key=gpu&client_id=viewer");
});

it.each([undefined, "software"])("never retries an ordinary/invalid failure contract (%s)", async flag => {
  const failed = { ...gpu, hardware_recovery: flag, ready: flag === "software", error: "storage failure" } as TranscodeStatus;
  responses = [failed];
  expect(await prepare()).toEqual(failed);
  expect(requests).toHaveLength(1); expect(released).toEqual([]);
});

it("never starts a third request when the CPU failure repeats the recovery signal", async () => {
  responses = [gpu, { ...gpu, key: "cpu" }];
  expect((await prepare())?.key).toBe("cpu");
  expect(requests).toHaveLength(2); expect(released).toEqual(["gpu:viewer"]);
});

it("rejects same-key CPU output instead of adopting the old GPU playlist", async () => {
  responses = [gpu, { ...cpu, key: "gpu" }];
  await expect(prepare()).rejects.toThrow("恢复未切换媒体源");
  expect(requests).toHaveLength(2);
});

it("preserves prebuffer coverage and queue cadence through the CPU handoff", async () => {
  responses = [gpu, { ...cpu, transcoded_until: 124 }, cpu];
  const result = prepare();
  await vi.advanceTimersByTimeAsync(249);
  expect(requests).toHaveLength(2);
  await vi.advanceTimersByTimeAsync(1);
  expect(await result).toEqual(cpu);
  expect(requests[2].url).toBe("/api/transcode/status?key=cpu&client_id=viewer");
});

it.each(["initial", "poll"])("fails promptly when the %s response reports a finished playlist short of the resume point", async stage => {
  const short = { ...cpu, status: "ready", source: { start_time: 100, duration: 1423.05 }, transcoded_until: 101.084 };
  responses = stage === "initial" ? [short] : [{ ...short, status: "running" }, short];
  const result = prepare({ startTime: 101.1 }).catch((reason: unknown) => reason);
  await vi.advanceTimersByTimeAsync(500);
  expect(await result).toMatchObject({ message: expect.stringContaining("可用画面未覆盖播放位置") });
  expect(requests).toHaveLength(stage === "initial" ? 1 : 2);
});

it("does not recover after cancellation or renew the original deadline", async () => {
  responses = [gpu];
  let canceled = false;
  const result = prepare({ started: () => { canceled = true; }, canceled: () => canceled });
  await expect(result).rejects.toMatchObject({ name: "AbortError" });
  expect(requests).toHaveLength(1); expect(released).toEqual([]);
  await expect(prepare({ deadline: Date.now() })).rejects.toThrow("准备超时");
  expect(requests).toHaveLength(1);
});

it("also rejects old GPU identity on a runtime-forced CPU prepare", async () => {
  responses = [{ ...cpu, key: "gpu" }];
  await expect(prepare({ body: { ...body(), software_decode: true }, failedHardwareKey: "gpu" })).rejects.toThrow("恢复未切换媒体源");
  expect(requests).toHaveLength(1);
});

it.each(["initial", "cpu-handoff"])("reconciles a late %s lease after abort without publishing it as the current start", async stage => {
  const controller = new AbortController();
  let resolve!: (response: Response) => void;
  let calls = 0;
  const late: string[] = [];
  vi.stubGlobal("fetch", () => {
    calls++;
    if (stage === "cpu-handoff" && calls === 1) return Promise.resolve(new Response(JSON.stringify(gpu), {
      headers: { "Content-Type": "application/json" },
    }));
    return new Promise<Response>(done => { resolve = done; });
  });
  const result = prepare({ signal: controller.signal, lateStarted: status => late.push(status.key) });
  const canceled = expect(result).rejects.toMatchObject({ name: "AbortError" });
  await vi.advanceTimersByTimeAsync(0);
  controller.abort();
  await canceled;
  resolve(new Response(JSON.stringify(cpu), { headers: { "Content-Type": "application/json" } }));
  await vi.advanceTimersByTimeAsync(0);
  expect(late).toEqual(["cpu"]);
  expect(started).toEqual(stage === "cpu-handoff" ? ["gpu"] : []);
  expect(calls).toBe(stage === "cpu-handoff" ? 2 : 1);
});

it("routes a superseded start response through lease reconciliation before rejecting its stale preparation", async () => {
  let resolve!: (response: Response) => void;
  let superseded = false;
  const late: string[] = [];
  vi.stubGlobal("fetch", () => new Promise<Response>(done => { resolve = done; }));
  const result = prepare({ canceled: () => superseded, lateStarted: status => late.push(status.key) });
  superseded = true;
  resolve(new Response(JSON.stringify(cpu), { headers: { "Content-Type": "application/json" } }));
  await expect(result).rejects.toMatchObject({ name: "AbortError" });
  expect(late).toEqual(["cpu"]);
  expect(started).toEqual([]);
});

it("starts attaching on the first playable window while a weak-network quality cutover waits for more media", async () => {
  const firstWindow = { ...cpu, transcoded_until: 125.5 };
  responses = [firstWindow, firstWindow, cpu];
  expect(await prepare()).toEqual(firstWindow);
  expect(requests).toHaveLength(1);

  const handoff = prepare({ weakStartup: true });
  await vi.advanceTimersByTimeAsync(250);
  expect(await handoff).toEqual(cpu);
  expect(requests).toHaveLength(3);
});
