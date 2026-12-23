// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Hls from "hls.js";
import LightHls from "hls.js/light";
import type { LoaderCallbacks, LoaderContext } from "hls.js";
import { createPlaybackHls } from "./playbackHls";

const origin = "http://player.test";
const url = `${origin}/api/transcode/hls/${"a".repeat(64)}/index.m3u8`;
const options = { url, origin, startPosition: 600, automatic: false, rateLimited: vi.fn() };
const active: Hls[] = [];
beforeEach(() => { vi.stubGlobal("self", globalThis); });
afterEach(() => {
  for (const hls of active.splice(0)) hls.destroy();
  vi.unstubAllGlobals(); vi.useRealTimers(); vi.restoreAllMocks();
});
function create(Runtime: typeof Hls, path = url) {
  const hls = createPlaybackHls(Runtime, { ...options, url: path });
  active.push(hls);
  return hls;
}
function request(hls: Hls) {
  expect(hls.config.progressive).toBe(true);
  const loader = new hls.config.loader(hls.config);
  const callbacks = { onSuccess: vi.fn(), onError: vi.fn(), onTimeout: vi.fn(), onAbort: vi.fn(), onProgress: vi.fn() } satisfies LoaderCallbacks<LoaderContext>;
  loader.load({ url: `${origin}/segment.ts`, responseType: "arraybuffer" }, {
    loadPolicy: hls.config.fragLoadPolicy.default, highWaterMark: 188,
    timeout: 12_000, maxRetry: 0, retryDelay: 0, maxRetryDelay: 0,
  }, callbacks);
  return { loader, callbacks };
}
const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); };

it("starts automatic playback with bounded prefetch and keeps manual caps", () => {
  const automatic = createPlaybackHls(Hls, { ...options, automatic: true }); active.push(automatic);
  expect(automatic.config.maxBufferLength).toBe(24);
  expect(automatic.config.maxMaxBufferLength).toBe(30);
  const manual = create(Hls);
  expect(manual.config.maxBufferLength).toBe(60);
  expect(manual.config.maxMaxBufferLength).toBe(120);
});

describe.each([{ label: "full", Runtime: Hls }, { label: "light", Runtime: LightHls }])("$label actual HLS transport", ({ Runtime }) => {
  it("defers only a validated measured automatic master until rendition identities are bound", () => {
    const measuredRecipe = { status: "measured", recipe_id: "f".repeat(64), metric: "xpsnr-luma-7.1.5",
      comparison: "sampled-content", render_basis: "source", budget_basis: "delivered-kbps", source_height: 1080,
      coverage: [[0, 3]], renditions: [{ id: "hd", height: 720, measured_kbps: 1200, quality: 40, playlist: "stream_hd.m3u8" }] };
    const automatic = createPlaybackHls(Runtime, { ...options, automatic: true, measuredRecipe }); active.push(automatic);
    expect(automatic.config.autoStartLoad).toBe(false);
    for (const config of [{ automatic: false, measuredRecipe }, { automatic: true, measuredRecipe: { status: "unmeasured" } }]) {
      const ordinary = createPlaybackHls(Runtime, { ...options, ...config }); active.push(ordinary);
      expect(ordinary.config.autoStartLoad).toBe(true);
    }
  });
  it("loadSource's real playlist controller uses the guarded selected loader", async () => {
    vi.stubGlobal("location", { href: `${origin}/watch` });
    const fetch = vi.fn().mockResolvedValue(new Response(null, { status: 403 }));
    vi.stubGlobal("fetch", fetch);
    const hls = create(Runtime);
    const error = vi.fn();
    hls.on(Runtime.Events.ERROR, error);
    hls.loadSource(url); await flush();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(error).toHaveBeenCalled();
    expect(error.mock.calls[0][1].response.code).toBe(403);
    const next = request(hls); await flush();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(next.callbacks.onError).toHaveBeenCalledTimes(1);
    next.loader.destroy();
  });

  it("delivers TS chunks before the response ends without bypassing the request guard", async () => {
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    const fetch = vi.fn().mockResolvedValue(new Response(new ReadableStream<Uint8Array>({ start(c) { stream = c; } })));
    vi.stubGlobal("fetch", fetch);
    const hls = create(Runtime);
    expect(hls.config.progressive).toBe(true);
    const { loader, callbacks } = request(hls);
    await flush(); stream.enqueue(new Uint8Array(188)); await flush();
    expect(callbacks.onProgress).toHaveBeenCalledTimes(1);
    expect(callbacks.onSuccess).not.toHaveBeenCalled();
    const actual = fetch.mock.calls[0][0] as Request;
    expect(actual.credentials).toBe("same-origin");
    expect(actual.mode).toBe("cors");
    expect(hls.config.startPosition).toBe(600);
    expect(hls.config.maxBufferLength).toBe(60);
    stream.close(); await flush();
    expect(callbacks.onSuccess).toHaveBeenCalledTimes(1);
    loader.destroy();
  });

  it.each(["abort", "destroy"] as const)("%s cancels an active stream without late progress or double completion", async (action) => {
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    let signal!: AbortSignal;
    vi.stubGlobal("fetch", vi.fn((r: Request) => {
      signal = r.signal;
      return Promise.resolve(new Response(new ReadableStream<Uint8Array>({ start(c) { stream = c; } })));
    }));
    const { loader, callbacks } = request(create(Runtime));
    await flush(); stream.enqueue(new Uint8Array(188)); await flush();
    callbacks.onProgress.mockClear();
    callbacks.onAbort.mockImplementation(() => loader.destroy());
    loader[action]();
    expect(signal.aborted).toBe(true);
    stream.enqueue(new Uint8Array(188)); stream.close(); await flush();
    expect(callbacks.onProgress).not.toHaveBeenCalled();
    expect(callbacks.onSuccess).not.toHaveBeenCalled();
    expect(callbacks.onError).not.toHaveBeenCalled();
    expect(callbacks.onAbort).toHaveBeenCalledTimes(action === "abort" ? 1 : 0);
    loader.destroy();
  });

  it.each([401, 403, 429])("Fetch response %i terminal headers block another resource in the same session", async (code) => {
    const fetch = vi.fn().mockResolvedValue(new Response(null, { status: code, headers: code === 429 ? { "X-AB-Error": "quota-exhausted" } : {} }));
    vi.stubGlobal("fetch", fetch);
    const hls = create(Runtime);
    const first = request(hls); await flush();
    expect(first.callbacks.onError).toHaveBeenCalledTimes(1);
    first.loader.destroy();
    const second = request(hls); await flush();
    expect(second.callbacks.onError).toHaveBeenCalledTimes(1);
    expect(fetch).toHaveBeenCalledTimes(1);
    second.loader.destroy();
  });

  it("Fetch Retry-After waits survive loader recreation and cancel silently on destroy", async () => {
    vi.useFakeTimers();
    const fetch = vi.fn().mockResolvedValue(new Response(null, { status: 429, headers: { "Retry-After": "2" } }));
    vi.stubGlobal("fetch", fetch);
    const hls = create(Runtime);
    const first = request(hls); await flush(); first.loader.destroy();
    const waiting = request(hls); await flush();
    expect(fetch).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1999);
    expect(fetch).toHaveBeenCalledTimes(1);
    waiting.loader.destroy(); await vi.advanceTimersByTimeAsync(2000);
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(waiting.callbacks.onError).not.toHaveBeenCalled();
  });

  it.each([`${origin}/master.m3u8`, `https://external.test${new URL(url).pathname}`])("keeps other manifests on the guarded default transport: %s", (path) => {
    const hls = create(Runtime, path);
    expect(hls.config.progressive).toBe(false);
    expect(hls.config.loader).not.toBe(Runtime.DefaultConfig.loader);
    expect(Runtime.DefaultConfig.progressive).toBe(false);
  });

  it("falls back when a ReadableStream constructor is present but unusable", () => {
    vi.stubGlobal("ReadableStream", class { constructor() { throw new Error("unsupported"); } });
    const hls = create(Runtime);
    expect(hls.config.progressive).toBe(false);
    expect(hls.config.loader).not.toBe(Runtime.DefaultConfig.loader);
  });
});
