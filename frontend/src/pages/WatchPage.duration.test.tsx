// @vitest-environment happy-dom
import { act, createElement, Fragment, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, useNavigate } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { PlaybackAudioTrack } from "./watch/videoTypes";
import WatchPage from "./WatchPage";
import { hintedOriginalPackaging, rememberOriginalPackaging } from "../lib/originalPackagingHint";
import * as hlsRuntime from "../lib/hlsRuntime";
import * as playbackHls from "../lib/playbackHls";
import type Hls from "hls.js";
import { saveNetworkHint } from "../lib/networkHint";
import { allPendingProgress } from "../lib/offlineProgress";

// The DOM has no media decoder. Exercise the real native-HLS attachment and
// React handlers with controlled media events instead of mocking WatchPage.
vi.mock("../lib/hlsRuntime", () => ({
  loadHlsRuntime: () => Promise.resolve({ default: { isSupported: () => false } }),
  preloadMuxedHlsRuntime: () => Promise.resolve({}),
  usesMuxedTranscodeRuntime: () => true,
}));

let navigateFixture: (url: string, options?: { state: { sourceVersion: string } }) => void;
function FixtureNavigation() {
  const navigate = useNavigate();
  useEffect(() => { navigateFixture = navigate; }, [navigate]);
  return null;
}

let root: Root;
let host: HTMLDivElement;
let queryClient: QueryClient;
const writes: Array<Record<string, unknown>> = [];
let sourceDuration: number | null;
let legacyDuration: number | null;
let metadataUnavailable: boolean;
let metadataDuration: number | null;
let metadataSourceVersion: string | undefined;
let multiVariantAvailable: boolean;
let compatibilityRequired: boolean;
let startupProgress: { bangumi_id: number; episode: number; file: number; position: number; duration: number; completed: boolean } | null;
let originalStreams: boolean;
let audioTracks: PlaybackAudioTrack[] | undefined;
let alternateAudioTracks: PlaybackAudioTrack[] | undefined;
let metaFiles: Array<Record<string, unknown>>;
let encodedUntil: number;
let readyRecipe: unknown;
let metadataRecipe: unknown;
let sourceAutoHeights: number[] | undefined;
let readyStartTime: number;
let readyTranscodeStatus: string;
let startupSubtitles: Array<{ id: string; language: string; render_mode: string }>;
let readyProfile: { id: string; height: number } | undefined;
let readyOutputHeight: number | undefined;
let failHardwareStart: boolean;
let failHardwareHeartbeat: boolean;
const stoppedKeys: string[] = [];
const transcodeStarts: Array<Record<string, unknown>> = [];

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  localStorage.clear();
  writes.length = 0;
  sourceDuration = 1421.013333;
  legacyDuration = null;
  metadataUnavailable = true;
  metadataDuration = 1400;
  metadataSourceVersion = undefined;
  multiVariantAvailable = false;
  compatibilityRequired = true;
  startupProgress = null;
  originalStreams = false;
  audioTracks = undefined;
  alternateAudioTracks = undefined;
  metaFiles = [];
  encodedUntil = 60;
  readyRecipe = undefined;
  sourceAutoHeights = undefined; metadataRecipe = undefined; readyStartTime = 0; readyTranscodeStatus = "running"; startupSubtitles = [];
  readyProfile = undefined;
  readyOutputHeight = undefined;
  transcodeStarts.length = 0;
  failHardwareStart = false; failHardwareHeartbeat = false; stoppedKeys.length = 0;
  vi.spyOn(navigator, "sendBeacon").mockImplementation((_url, data) => { if (data instanceof Blob) void data.text().then(text => stoppedKeys.push(JSON.parse(text).key)); return true; });
  vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    if (input.includes('/transcode/start') && typeof init?.body === 'string') transcodeStarts.push(JSON.parse(init.body));
    if (input.includes('/transcode/stop') && typeof init?.body === 'string') stoppedKeys.push(JSON.parse(init.body).key);
    if ((input.includes('/transcode/start') && failHardwareStart && transcodeStarts.length === 1)
      || (input.includes('/transcode/heartbeat') && failHardwareHeartbeat)) {
      return Promise.resolve(new Response(JSON.stringify({ ok: true, key: 'a'.repeat(64), status: 'failed', ready: false, hardware_recovery: 'software' }), { headers: { 'Content-Type': 'application/json' } }));
    }
    if (input.includes("watch-progress/item")) return Promise.resolve(new Response(JSON.stringify({ item: startupProgress }), { headers: { "Content-Type": "application/json" } }));
    if (input.includes("watch-progress") && typeof init?.body === "string") writes.push(JSON.parse(init.body));
    if (input.includes("video/meta")) return Promise.resolve(new Response(JSON.stringify(metadataUnavailable
      ? { ok: false, error: "metadata unavailable" }
      : { ok: true, title: "Fixture episode", episode: 21, duration: metadataDuration, playback_profiles: { multi_variant_available: multiVariantAvailable, measured_recipe: metadataRecipe, source_height_adaptive: sourceAutoHeights }, file: { index: /[?&]file=1(?:&|$)/.test(input) ? 1 : 0, size: 693725976, height: sourceAutoHeights?.[0] ?? 1080, quality_options: [{ height: 1080, label: '1080P' }, { height: 720, label: '720P' }, { height: 480, label: '480P' }], compatibility_required: compatibilityRequired, source_version: metadataSourceVersion, audio_tracks: /[?&]file=1(?:&|$)/.test(input) ? alternateAudioTracks : audioTracks, ...(originalStreams ? { source_id: 'media-file-11', codec_name: 'h264', pix_fmt: 'yuv420p', audio_codec: 'aac' } : {}) }, files: metaFiles }),
    { status: metadataUnavailable ? 400 : 200, headers: { "Content-Type": "application/json" } }));
    if (input.includes('/subtitles/vtt')) return Promise.resolve(new Response('WEBVTT\n\n00:00.000 --> 00:10.000\n简中字幕\n', { headers: { 'Content-Type': 'text/vtt' } }));
    if (input.includes('/api/subtitles?')) return Promise.resolve(new Response(JSON.stringify({ ok: true, items: startupSubtitles, subtitles: startupSubtitles }), { headers: { 'Content-Type': 'application/json' } }));
    const payload = input.includes("/transcode/start") || input.includes("/transcode/status")
      ? { ok: true, key: transcodeStarts.at(-1)?.software_decode ? "b".repeat(64) : "a".repeat(64), status: readyTranscodeStatus, ready: true, playlist_url: "/api/transcode/hls/test/index.m3u8", duration: legacyDuration, source: { start_time: readyStartTime, duration: sourceDuration, audio_stream: transcodeStarts.at(-1)?.audio_stream }, transcoded_until: encodedUntil, quality: { height: readyOutputHeight, measured: readyRecipe, profile: readyProfile } }
      : { ok: true, items: [], subtitles: [], preferences: {}, item: null };
    return Promise.resolve(new Response(JSON.stringify(payload), { headers: { "Content-Type": "application/json" } }));
  });
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

function qualityMenuNote(): string {
  // 字幕菜单也渲染 .menu-note (空态说明, 2026-12-13), 画质断言必须作用域到
  // 画质面板自身, 不能依赖 DOM 首个 .menu-note。
  const panel = host.querySelector('.quality-tier-list')!.parentElement!;
  return (panel.querySelector('.menu-note')?.textContent ?? '');
}

async function openQualityMenu() {
  const menu = host.querySelector<HTMLButtonElement>('[aria-label^="清晰度"]')!;
  await settle(() => menu.click());
}

/** 2026-11-04 清晰度菜单收敛: 档位平铺(原画X/4K/1080P/720P/自动),
 * 旧「手动清晰度/省流量」模式入口已移除; 点当前档=锁定手动, 点其他档=真实切换。 */
function tierButton(label: string) {
  return Array.from(host.querySelectorAll<HTMLButtonElement>('.quality-mode-list button'))
    .find(b => b.querySelector('b')?.textContent === label)!;
}

it('locks the actual720 output when entering manual and accepts a later1080 request', async () => {
  metadataUnavailable = false;
  saveNetworkHint(900);
  const video = await recoverWithHls(true);
  expect(transcodeStarts[0].profile_id).toBe('p720');
  Object.defineProperty(video, 'videoHeight', { configurable: true, value: 720 });
  await settle(() => video.dispatchEvent(new Event('resize')));
  await openQualityMenu();
  await settle(() => tierButton('720P').click());
  expect(host.querySelector('[aria-label^="清晰度"]')?.getAttribute('aria-label')).toBe('清晰度 720P');
  expect(localStorage.getItem('ab-player-quality:test')).toBe('720');
  await openQualityMenu();
  const higher = tierButton('1080P');
  expect(higher).toBeTruthy();
  await settle(() => higher.click());
  expect(transcodeStarts).toHaveLength(2);
  expect(transcodeStarts[1].profile_id).toBe('p1080');
});

it('starts manual playback at the persisted height instead of the source height', async () => {
  metadataUnavailable = false; compatibilityRequired = false;
  localStorage.setItem('ab-player-mode:test', 'manual');
  localStorage.setItem('ab-player-quality:test', '720');
  await recoverWithHls(true);
  expect(transcodeStarts).toHaveLength(1);
  expect(transcodeStarts[0]).toMatchObject({ profile_id: 'p720', quality_height: 720 });
});

it.each([false, true])('establishes a real manual lock from an adaptive page (native=%s)', async native => {
  metadataUnavailable = false; multiVariantAvailable = true;
  const instances: AdaptiveFixtureHls[] = [];
  class AdaptiveFixtureHls {
    static isSupported() { return true; }
    static Events = { DESTROYING: 'destroy', MANIFEST_PARSED: 'manifest', LEVEL_SWITCHED: 'level', FRAG_BUFFERED: 'frag', ERROR: 'error' };
    config = { minAutoBitrate: 0 };
    levels = [{ height: 720, bitrate: 1_500_000 }, { height: 1080, bitrate: 3_000_000 }];
    currentLevel = 0; nextAutoLevel = 1; startLevel = -1; autoLevelCapping = -1;
    private selected = -1;
    get autoLevelEnabled() { return this.selected === -1; }
    get loadLevel() { return this.selected; }
    set loadLevel(value: number) { this.selected = value; }
    handlers = new Map<string, Array<() => void>>();
    on(event: string, callback: () => void) { this.handlers.set(event, [...(this.handlers.get(event) || []), callback]); }
    off(event: string, callback: () => void) { this.handlers.set(event, (this.handlers.get(event) || []).filter(item => item !== callback)); }
    loadSource() { queueMicrotask(() => this.handlers.get('manifest')?.forEach(callback => callback())); }
    attachMedia() {}
    destroy() { this.handlers.get('destroy')?.forEach(callback => callback()); }
    startLoad() {} stopLoad() {} recoverMediaError() {}
  }
  if (!native) {
    vi.spyOn(hlsRuntime, 'loadHlsRuntime').mockResolvedValue({ default: AdaptiveFixtureHls } as unknown as Awaited<ReturnType<typeof hlsRuntime.loadHlsRuntime>>);
    vi.spyOn(playbackHls, 'createPlaybackHls').mockImplementation(() => {
      const hls = new AdaptiveFixtureHls(); instances.push(hls); return hls as unknown as Hls;
    });
  }
  const video = await recoverWithHls(true);
  expect(transcodeStarts[0].profile_id).toBe('auto');
  Object.defineProperty(video, 'videoHeight', { configurable: true, value: 720 });
  await settle(() => video.dispatchEvent(new Event('resize')));
  await openQualityMenu();
  await settle(() => tierButton('720P').click());
  if (native) {
    expect(transcodeStarts).toHaveLength(2);
    expect(transcodeStarts[1].profile_id).toBe('p720');
  } else {
    expect(transcodeStarts).toHaveLength(1);
    expect(instances).toHaveLength(1);
    expect(instances[0].loadLevel).toBe(0);
    const engine = instances[0];
    expect(engine.autoLevelEnabled).toBe(false);
    const pause = vi.spyOn(video, "pause");
    await openQualityMenu();
    await settle(() => tierButton("1080P").click());
    expect(engine.loadLevel).toBe(1);
    expect(engine.currentLevel).toBe(0);
    expect(transcodeStarts).toHaveLength(1);
    expect(pause).not.toHaveBeenCalled();
    Object.defineProperty(video, "paused", { configurable: true, value: false });
    await settle(() => { video.currentTime = 10; video.dispatchEvent(new Event("timeupdate")); });
    await settle(() => { video.currentTime = 10.1; video.dispatchEvent(new Event("timeupdate")); });
    expect(host.textContent).not.toContain("分辨率已成功切换");
    engine.currentLevel = 1;
    Object.defineProperty(video, "videoHeight", { configurable: true, value: 1080 });
    await settle(() => video.dispatchEvent(new Event("resize")));
    expect(host.textContent).not.toContain("分辨率已成功切换");
    await settle(() => { video.currentTime = 10.2; video.dispatchEvent(new Event("timeupdate")); });
    expect(host.querySelector('[role="status"]')?.textContent).toContain("分辨率已成功切换至 1080P");
    await openQualityMenu();
    await settle(() => tierButton("自动").click());
    expect(engine.loadLevel).toBe(-1);
    expect(transcodeStarts).toHaveLength(1);
    expect(pause).not.toHaveBeenCalled();
  }
});

it('prepares a different quality ahead of the playhead without pausing the active video', async () => {
  metadataUnavailable = false;
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, {
    paused: { configurable: true, writable: true, value: false },
    videoHeight: { configurable: true, value: 720 },
  });
  await settle(() => { video.currentTime = 20; video.dispatchEvent(new Event("timeupdate")); });
  await settle(() => { video.currentTime = 20.1; video.dispatchEvent(new Event("timeupdate")); });
  const pause = vi.spyOn(video, "pause");
  const fetch = globalThis.fetch;
  let preparationSignal: AbortSignal | null | undefined;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => input.includes('/transcode/start')
    ? new Promise<Response>((resolve) => {
      preparationSignal = init?.signal;
      if (typeof init?.body === 'string') transcodeStarts.push(JSON.parse(init.body));
      init?.signal?.addEventListener('abort', () => resolve(new Response(null, { status: 503 })), { once: true });
    }) : fetch(input, init));
  await openQualityMenu();
  await settle(() => tierButton('1080P').click());
  expect(transcodeStarts.at(-1)).toMatchObject({ profile_id: 'p1080', start_time: expect.any(Number) });
  expect(Number(transcodeStarts.at(-1)?.start_time)).toBeGreaterThan(20.1);
  expect(transcodeStarts.at(-1)?.replace_keys).toBeUndefined();
  expect(pause).not.toHaveBeenCalled();
  expect(host.querySelector('.player-loading')).toBeNull();
  expect(host.textContent).not.toContain('分辨率已成功切换');
  await settle(() => window.dispatchEvent(new KeyboardEvent("keydown", { code: "Space", key: " ", bubbles: true })));
  expect(preparationSignal?.aborted).toBe(true);
  expect(stoppedKeys).toHaveLength(0);
});

it('adopts a prepared variant at the future playhead without a second start request', async () => {
  metadataUnavailable = false;
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, {
    paused: { configurable: true, writable: true, value: false },
    duration: { configurable: true, value: 1400 },
    videoHeight: { configurable: true, value: 720 },
  });
  await settle(() => { video.currentTime = 20; video.dispatchEvent(new Event("timeupdate")); });
  await settle(() => { video.currentTime = 20.1; video.dispatchEvent(new Event("timeupdate")); });
  const oldLeaseId = transcodeStarts[0]?.client_id;
  const pause = vi.spyOn(video, "pause");
  vi.useFakeTimers();
  try {
    readyStartTime = 24;
    readyOutputHeight = 1080;
    await openQualityMenu();
    await settle(() => tierButton('1080P').click());
    expect(transcodeStarts).toHaveLength(2);
    expect(transcodeStarts[1]?.client_id).not.toBe(oldLeaseId);
    expect(pause).not.toHaveBeenCalled();
    expect(stoppedKeys).toHaveLength(0);
    expect(host.textContent).not.toContain('分辨率已成功切换');
    await settle(() => { video.currentTime = 26.5; video.dispatchEvent(new Event("timeupdate")); });
    await act(async () => { await vi.advanceTimersByTimeAsync(200); });
    expect(pause).toHaveBeenCalledOnce();
    expect(transcodeStarts).toHaveLength(2);
    expect(stoppedKeys).toHaveLength(0);
    expect(host.textContent).not.toContain('分辨率已成功切换');
    await settle(() => video.dispatchEvent(new Event('loadedmetadata')));
    expect(stoppedKeys).toContain('a'.repeat(64));
    expect(video.currentTime).toBeCloseTo(2.5);
    expect(host.textContent).not.toContain('分辨率已成功切换');
    Object.defineProperty(video, "videoHeight", { configurable: true, value: 1080 });
    await settle(() => { video.currentTime = 2.55; video.dispatchEvent(new Event("timeupdate")); });
    await act(async () => { await vi.advanceTimersByTimeAsync(50); });
    await settle(() => { video.currentTime = 2.6; video.dispatchEvent(new Event("timeupdate")); });
    expect(host.textContent).toContain('分辨率已成功切换至 1080P');
  } finally { vi.useRealTimers(); }
});

it('keeps a real profile change pending until preparation finishes instead of announcing success', async () => {
  metadataUnavailable = false;
  const video = await recoverWithHls(true);
  const fetch = globalThis.fetch;
  let releaseStart: (() => void) | undefined;
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => input.includes('/transcode/start')
    ? new Promise<Response>(resolve => { releaseStart = () => { void fetch(input, init).then(resolve); }; })
    : fetch(input, init));
  await openQualityMenu();
  await settle(() => tierButton('1080P').click());
  expect(releaseStart).toBeTypeOf('function');
  // 手动档切换的 pending 呈现: 输出标签保持「准备中」, 不提前宣告完成。
  const pendingLabel = host.querySelector('[aria-label^="清晰度"]')?.getAttribute('aria-label');
  expect(pendingLabel).toContain('准备中');
  expect(host.querySelector('.player-loading')).not.toBeNull();
  await settle(() => releaseStart!());
  await settle(() => video.dispatchEvent(new Event('loadedmetadata')));
  expect(host.querySelector('.player-loading')).toBeNull();
});

it('lists only the actual automatic HD candidates in the page menu', async () => {
  metadataUnavailable = false;
  await recoverWithHls(true);
  await openQualityMenu();
  const note = qualityMenuNote();
  expect(note).toContain('720P'); expect(note).toContain('1080P');
  expect(note).not.toContain('360P'); expect(note).not.toContain('480P');
});

const packagingFixture = { account: 'test', bangumiId: 77, episode: 21, file: 0,
  source: { source_id: 'media-file-11', size: 693725976, height: 1080, codec_name: 'h264', pix_fmt: 'yuv420p', audio_codec: 'aac' } };

it('binds the prepared response recipe before first load and presents only the playing measured rendition', async () => {
  metadataUnavailable = false; multiVariantAvailable = true;
  readyRecipe = { status: "measured", recipe_id: "f".repeat(64), metric: "xpsnr-luma-7.1.5",
    comparison: "sampled-content", render_basis: "source", budget_basis: "delivered-kbps", source_height: 1080,
    coverage: [[0, 3]], renditions: [
      { id: "low", height: 1080, measured_kbps: 1200, quality: 38, playlist: "stream_low.m3u8" },
      { id: "high", height: 720, measured_kbps: 2400, quality: 44, playlist: "stream_high.m3u8" }] };
  type Callback = (event: string, data: unknown) => void;
  class MeasuredHls {
    static isSupported() { return true; }
    static Events = { DESTROYING: 'destroy', MANIFEST_PARSED: 'manifest', LEVEL_SWITCHED: 'level',
      FRAG_BUFFERED: 'buffered', FRAG_LOADED: 'loaded', FRAG_CHANGED: 'playing', ERROR: 'error' };
    config = { minAutoBitrate: 0, autoStartLoad: false };
    levels = [{ height: 720, bitrate: 2_400_000, uri: "stream_high.m3u8" },
      { height: 1080, bitrate: 1_200_000, uri: "stream_low.m3u8" }];
    currentLevel = -1; nextAutoLevel = -1; startLevel = -1; autoLevelCapping = -1; autoLevelEnabled = true;
    starts: number[] = []; destroyed = false;
    handlers = new Map<string, Set<Callback>>();
    on(event: string, callback: Callback) {
      if (!this.handlers.has(event)) this.handlers.set(event, new Set());
      this.handlers.get(event)!.add(callback);
    }
    off(event: string, callback: Callback) { this.handlers.get(event)?.delete(callback); }
    emit(event: string, data: unknown = {}) { for (const cb of [...(this.handlers.get(event) || [])]) cb(event, data); }
    loadSource() { queueMicrotask(() => this.emit('manifest')); }
    attachMedia() {}
    destroy() { this.destroyed = true; this.emit('destroy'); }
    startLoad() { this.starts.push(this.startLevel); }
    stopLoad() {} recoverMediaError() {}
  }
  const instances: MeasuredHls[] = [];
  vi.spyOn(hlsRuntime, 'loadHlsRuntime').mockResolvedValue({ default: MeasuredHls } as unknown as Awaited<ReturnType<typeof hlsRuntime.loadHlsRuntime>>);
  const factory = vi.spyOn(playbackHls, 'createPlaybackHls').mockImplementation(() => {
    const instance = new MeasuredHls(); instances.push(instance); return instance as unknown as Hls;
  });
  const video = await recoverWithHls(true);
  expect(factory.mock.calls[0][1].measuredRecipe).toEqual(readyRecipe);
  expect(instances).toHaveLength(1); expect(instances[0].starts).toEqual([1]);
  Object.defineProperties(video, { videoHeight: { configurable: true, value: 1080 }, readyState: { configurable: true, value: 4 } });
  await settle(() => { video.dispatchEvent(new Event('loadeddata')); instances[0].emit('level', { level: 0 }); });
  await openQualityMenu();
  expect(host.textContent).not.toContain('当前版本采样码率');
  await settle(() => instances[0].emit('playing', { frag: { type: 'main', level: 1 } }));
  expect(host.textContent).toContain('当前版本采样码率约 1200 kbps');
  Object.defineProperty(video, 'videoHeight', { configurable: true, value: 720 });
  await settle(() => { video.dispatchEvent(new Event('resize')); instances[0].emit('playing', { frag: { type: 'main', level: 0 } }); });
  expect(host.textContent).toContain('当前版本采样码率约 2400 kbps');
  expect(instances).toHaveLength(1); expect(instances[0].destroyed).toBe(false);
  expect(transcodeStarts).toHaveLength(1);
});

it('attaches the initially requested1080 media playlist once before active quality is published', async () => {
  metadataUnavailable = false;
  const instances: FixtureHls[] = [];
  class FixtureHls {
    static isSupported() { return true; }
    static Events = { DESTROYING: 'destroy', MANIFEST_PARSED: 'manifest', LEVEL_SWITCHED: 'level', FRAG_BUFFERED: 'frag', ERROR: 'error' };
    config = { minAutoBitrate: 0 };
    levels = [{}]; currentLevel = -1; nextAutoLevel = 0; startLevel = -1;
    autoLevelEnabled = true; autoLevelCapping = -1; destroyed = false;
    handlers = new Map<string, Array<() => void>>();
    on(event: string, callback: () => void) {
      this.handlers.set(event, [...(this.handlers.get(event) || []), callback]);
    }
    off(event: string, callback: () => void) { this.handlers.set(event, (this.handlers.get(event) || []).filter(item => item !== callback)); }
    loadSource() {}
    attachMedia() {}
    destroy() { this.destroyed = true; this.handlers.get('destroy')?.forEach(callback => callback()); }
    startLoad() {}
    stopLoad() {}
    recoverMediaError() {}
  }
  vi.spyOn(hlsRuntime, 'loadHlsRuntime').mockResolvedValue({ default: FixtureHls } as unknown as Awaited<ReturnType<typeof hlsRuntime.loadHlsRuntime>>);
  vi.spyOn(playbackHls, 'createPlaybackHls').mockImplementation(() => {
    const instance = new FixtureHls(); instances.push(instance); return instance as unknown as Hls;
  });
  await recoverWithHls(true);
  expect(instances).toHaveLength(1);
  await settle(() => instances[0].handlers.get('manifest')?.forEach(callback => callback()));
  expect(transcodeStarts).toHaveLength(1);
  expect(transcodeStarts[0].profile_id).toBe('p1080');
  expect(instances).toHaveLength(1);
  expect(instances[0].destroyed).toBe(false);
});

it('uses real initial metadata for a remembered original request before the meta state rerender', async () => {
  metadataUnavailable = false; compatibilityRequired = false; originalStreams = true;
  encodedUntil = 1400;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 300, duration: 1400, completed: false };
  localStorage.setItem('ab-player-mode:test', 'manual');
  rememberOriginalPackaging(packagingFixture);
  const video = await recoverWithHls(true);
  expect(transcodeStarts).toHaveLength(1);
  expect(transcodeStarts[0]).toMatchObject({ packaging: 'original-hls', quality_height: 1080, start_time: 300 });
  expect(transcodeStarts[0].profile_id).toBeUndefined();
  expect(video.src).toContain('/transcode/hls/');
  expect(localStorage.getItem('ab-player-mode:test')).toBe('manual');
});

it('forgets a failed initial original packaging attempt for the next page open', async () => {
  metadataUnavailable = false; compatibilityRequired = false; originalStreams = true;
  localStorage.setItem('ab-player-mode:test', 'manual'); rememberOriginalPackaging(packagingFixture);
  const fetch = globalThis.fetch;
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => input.includes('/transcode/start')
    ? Promise.resolve(new Response(JSON.stringify({ error: 'fixture copy rejected' }), { status: 400 })) : fetch(input, init));
  await recoverWithHls(true);
  expect(host.querySelector('.player-error')?.textContent).toContain('fixture copy rejected');
  expect(hintedOriginalPackaging(packagingFixture, 'manual', false)).toBeUndefined();
  expect(localStorage.getItem('ab-player-mode:test')).toBe('manual');
});

it('requests original packaging through the real slow-native handler without changing manual mode', async () => {
  metadataUnavailable = false;
  compatibilityRequired = false;
  originalStreams = true;
  localStorage.setItem('ab-player-mode:test', 'manual');
  const video = await recoverWithHls(true);
  vi.useFakeTimers();
  try {
    Object.defineProperties(video, {
      readyState: { configurable: true, value: 1 },
      paused: { configurable: true, value: true },
      buffered: { configurable: true, value: { length: 0 } },
    });
    await settle(() => video.dispatchEvent(new Event('waiting')));
    await act(async () => { await vi.advanceTimersByTimeAsync(4500); });
    expect(transcodeStarts).toHaveLength(1);
    expect(transcodeStarts[0]).toMatchObject({ packaging: 'original-hls', quality_height: 1080, subtitle_id: null });
    expect(transcodeStarts[0].profile_id).toBeUndefined();
    expect(localStorage.getItem('ab-player-mode:test')).toBe('manual');
    expect(localStorage.getItem('aniplayer:compat-hint:77')).toBeNull();
    const progress = host.querySelector<HTMLInputElement>('[aria-label="播放进度"]')!;
    await settle(() => {
      progress.focus(); progress.value = '300';
      progress.dispatchEvent(new Event('input', { bubbles: true }));
      progress.dispatchEvent(new PointerEvent('pointerup', { bubbles: true })); progress.blur();
    });
    expect(transcodeStarts).toHaveLength(2);
    expect(transcodeStarts[1]).toMatchObject({ packaging: 'original-hls', quality_height: 1080, subtitle_id: null, start_time: 300 });
    expect(transcodeStarts[1].profile_id).toBeUndefined();
  } finally { vi.useRealTimers(); }
});

afterEach(async () => {
  await settle(() => root.unmount());
  queryClient.clear();
  host.remove();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function settle(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}

async function recoverWithHls(autoplay = false) {
  await settle(() => {
    root.render(createElement(QueryClientProvider, { client: queryClient },
      createElement(MemoryRouter, { initialEntries: [`/watch?bangumi_id=77&episode=21&file=0${autoplay ? "&autoplay=1" : ""}`] },
        createElement(Fragment, null, createElement(WatchPage, { user: { id: "test", username: "test", role: "user", enabled: true, is_admin: false, permissions: ["monitor.view"] }, preferences: {}, onPreferences: () => undefined }), createElement(FixtureNavigation)))));
  });
  if (metadataUnavailable) {
    expect(host.querySelector(".player-error")?.textContent).toContain("metadata unavailable");
    await settle(() => (host.querySelector(".player-error button") as HTMLButtonElement).click());
  }
  const video = host.querySelector("video")!;
  Object.defineProperties(video, {
    duration: { configurable: true, value: 2.002 },
    readyState: { configurable: true, value: 4 },
    buffered: { configurable: true, value: { length: 1, start: () => 0, end: () => 60 } },
  });
  await settle(() => { video.dispatchEvent(new Event("loadedmetadata")); });
  // A later loadedmetadata event (source reattachment) must not replace the
  // already known whole-episode duration with the first EVENT HLS segment.
  await settle(() => { video.dispatchEvent(new Event("loadedmetadata")); });
  return video;
}

it("uses the current episode metadata version for the first original request", async () => {
  metadataUnavailable = false;
  compatibilityRequired = false;
  metadataSourceVersion = "a".repeat(64);
  const video = await recoverWithHls();
  expect(new URL(video.src).searchParams.get("source_version")).toBe(metadataSourceVersion);

  metadataSourceVersion = "b".repeat(64);
  await settle(() => navigateFixture("/watch?bangumi_id=77&episode=22&file=0"));
  const next = host.querySelector("video")!;
  const request = new URL(next.src);
  expect(request.searchParams.get("episode")).toBe("22");
  expect(request.searchParams.get("source_version")).toBe(metadataSourceVersion);
});

it("binds compatible playback starts to the metadata version of the current episode", async () => {
  metadataUnavailable = false;
  compatibilityRequired = true;
  metadataSourceVersion = "a".repeat(64);
  await recoverWithHls(true);
  expect(transcodeStarts.at(-1)).toMatchObject({ episode: 21, source_version: metadataSourceVersion });

  metadataSourceVersion = "b".repeat(64);
  await settle(() => navigateFixture("/watch?bangumi_id=77&episode=22&file=0&autoplay=1"));
  expect(transcodeStarts.at(-1)).toMatchObject({ episode: 22, source_version: metadataSourceVersion });
});

it("holds the chosen file version when an open source menu outlives a catalog reorder", async () => {
  const tv = "a".repeat(64), disc = "b".repeat(64);
  metadataUnavailable = false;
  compatibilityRequired = false;
  metadataSourceVersion = tv;
  metaFiles = [
    { index: 0, source_id: "tv", source_version: tv, name: "Show TV.mkv", size: 100 },
    { index: 1, source_id: "disc", source_version: disc, name: "Show BD.mkv", size: 200 },
  ];
  const video = await recoverWithHls();
  await settle(() => { video.currentTime = 30; video.dispatchEvent(new Event("timeupdate")); });
  const requests: URL[] = [];
  const fetcher = globalThis.fetch;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    if (!input.includes("/api/video/meta?")) return fetcher(input, init);
    const url = new URL(input, "http://test.local");
    requests.push(url);
    // BD shifted from 1 to 2 while another file took its old index.
    const selected = url.searchParams.get("source_version") === disc
      ? { index: 2, source_version: disc }
      : { index: 1, source_version: "c".repeat(64) };
    return Promise.resolve(new Response(JSON.stringify({
      ok: true, duration: 1400, file: { compatibility_required: false, size: 200, ...selected }, files: [],
    }), { headers: { "Content-Type": "application/json" } }));
  });

  await settle(() => host.querySelector<HTMLButtonElement>('button[aria-label="播放来源"]')!.click());
  await settle(() => [...host.querySelectorAll<HTMLButtonElement>('[role="menu"] button')]
    .find(button => button.textContent?.includes("Show BD.mkv"))!.click());
  expect(requests.map(url => [url.searchParams.get("file"), url.searchParams.get("source_version")]))
    .toEqual([["1", disc], ["2", disc]]);
  const playing = new URL(host.querySelector("video")!.src);
  expect(playing.searchParams.get("file")).toBe("2");
  expect(playing.searchParams.get("source_version")).toBe(disc);
  expect(writes.some(write => write.file === 1)).toBe(false);
});

it("keeps a discarded source version on retry instead of playing its old ordinal", async () => {
  const chosen = "b".repeat(64);
  metadataUnavailable = false;
  compatibilityRequired = false;
  await recoverWithHls();
  const fetcher = globalThis.fetch;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    if (input.includes("/api/video/meta?") || input.includes("/api/transcode/start")) {
      if (input.includes("/api/transcode/start") && typeof init?.body === "string") transcodeStarts.push(JSON.parse(init.body));
      return Promise.resolve(new Response(JSON.stringify({ ok: false, error: "片源已变化，请重新载入播放" }), {
        status: 409, headers: { "Content-Type": "application/json" },
      }));
    }
    return fetcher(input, init);
  });
  await settle(() => navigateFixture("/watch?bangumi_id=77&episode=21&file=1", { state: { sourceVersion: chosen } }));
  expect(host.querySelector(".player-error")?.textContent).toContain("片源已变化");
  await settle(() => host.querySelector<HTMLButtonElement>(".player-error button")!.click());
  expect(transcodeStarts).toEqual([expect.objectContaining({ file: 1, source_version: chosen })]);
  expect(host.querySelector("video")?.getAttribute("src")).toBeNull();
});

it("preserves a paused playback intent when retrying a failed source", async () => {
  const video = await recoverWithHls();
  expect(video.paused).toBe(true);
  expect(host.querySelector<HTMLButtonElement>('.modern-controls [aria-label="播放"]')).not.toBeNull();
});

it('keeps the paused central play target above the compact player toolbar', async () => {
  // Browser reproduction: theater180px, toolbar129px. The old74px button
  // centered at90px is covered by the timeline at75–91px. The DOM has no
  // layout engine: supply only measured boundary sizes, keep Page real.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function(this: HTMLElement) {
    return this.classList.contains('watch-theater') ? 180 : 0;
  });
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function(this: HTMLElement) {
    return this.classList.contains('modern-controls') ? 129 : 0;
  });
  await recoverWithHls(true);
  await settle(() => host.querySelector<HTMLButtonElement>('.modern-controls [aria-label="暂停"]')!.click());
  const button = host.querySelector<HTMLButtonElement>('.center-play')!;
  expect(button).not.toBeNull();
  const center = Number.parseFloat(button.style.top), size = Number.parseFloat(button.style.height);
  expect(size).toBeGreaterThanOrEqual(44);
  expect(center - size * 1.06 / 2).toBeGreaterThanOrEqual(0);
  expect(center + size * 1.06 / 2).toBeLessThanOrEqual(51);
});

it("keeps the requested resume when a decoder failure resets the source clock before first playback", async () => {
  vi.stubGlobal("MediaError", { MEDIA_ERR_ABORTED: 1, MEDIA_ERR_NETWORK: 2, MEDIA_ERR_DECODE: 3, MEDIA_ERR_SRC_NOT_SUPPORTED: 4 });
  metadataUnavailable = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 606.613642, duration: 1400, completed: false };
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  expect(transcodeStarts[0].start_time).toBe(606.613642);
  Object.defineProperty(video, "error", { configurable: true, value: { code: 3, message: "buffer append failed" } });
  video.currentTime = 0;
  await settle(() => video.dispatchEvent(new Event("error")));
  expect(transcodeStarts).toHaveLength(2);
  expect(transcodeStarts.at(-1)?.start_time).toBe(606.613642);
});

it("does not replace a pending resume with a decoded preview or write preview progress", async () => {
  metadataUnavailable = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 606.613642, duration: 1400, completed: false };
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  video.currentTime = 0.05;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  expect(writes.every(item => item.position === 606.613642)).toBe(true);
  await openQualityMenu();
  await settle(() => tierButton("1080P").click());
  expect(transcodeStarts.at(-1)?.start_time).toBe(606.613642);
});

it("lets an accepted user seek replace the pending startup resume before first playback", async () => {
  metadataUnavailable = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 606.613642, duration: 1400, completed: false };
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 },
    buffered: { configurable: true, value: { length: 1, start: () => 0, end: () => 1400 } } });
  vi.useFakeTimers();
  try {
    const input = host.querySelector<HTMLInputElement>('[aria-label="播放进度"]')!;
    await settle(() => {
      input.value = "300";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new PointerEvent("pointerup", { bubbles: true })); input.blur();
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(250); });
    expect(video.currentTime).toBe(300);
    await openQualityMenu();
    await settle(() => tierButton("1080P").click());
    expect(transcodeStarts.at(-1)?.start_time).toBe(300);
  } finally { vi.useRealTimers(); }
});

it("releases the pending resume after correct advancing frames so later actions use the live position", async () => {
  metadataUnavailable = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 606.613642, duration: 1400, completed: false };
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 }, paused: { configurable: true, value: false } });
  video.currentTime = 606.7;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  video.currentTime = 607;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  await openQualityMenu();
  await settle(() => tierButton("1080P").click());
  // The active source is at 607; the quality preparation starts six seconds ahead.
  expect(transcodeStarts.at(-1)?.start_time).toBe(613);
});

it("does not start from stale local history while a slow authoritative progress read is pending", async () => {
  metadataUnavailable = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 1078.834138, duration: 1400, completed: false };
  localStorage.setItem("ab-watch:test:77:21:0", "575.252134");
  const fetch = globalThis.fetch;
  let finish!: (value: Response) => void;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => input.includes("watch-progress/item")
    ? new Promise<Response>(resolve => { finish = resolve; }) : fetch(input, init));
  vi.useFakeTimers();
  try {
    await recoverWithHls(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(3500); });
    expect(transcodeStarts).toHaveLength(0);
    await settle(() => finish(new Response(JSON.stringify({ item: startupProgress }), { headers: { "content-type": "application/json" } })));
    expect(transcodeStarts).toHaveLength(1);
    expect(transcodeStarts[0].start_time).toBe(1078.834138);
  } finally { vi.useRealTimers(); }
});

it("does not open media or save a replacement breakpoint after a rejected progress read", async () => {
  metadataUnavailable = false;
  const fetch = globalThis.fetch;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => input.includes("watch-progress/item")
    ? Promise.resolve(new Response(JSON.stringify({ detail: "progress unavailable" }), { status: 503, headers: { "content-type": "application/json" } })) : fetch(input, init));
  const video = await recoverWithHls(true);
  expect(transcodeStarts).toHaveLength(0);
  expect(video.getAttribute("src")).toBeNull();
  expect(host.querySelector(".player-error")?.textContent).toContain("progress unavailable");
  expect(writes).toHaveLength(0);
});

it.each(["retry", "play", "space", "original"])("rechecks failed startup progress before %s can open a source", async control => {
  metadataUnavailable = false;
  const fetch = globalThis.fetch;
  let retry = false;
  let finish!: (value: Response) => void;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => input.includes("watch-progress/item")
    ? retry ? new Promise<Response>(resolve => { finish = resolve; })
      : Promise.resolve(new Response(JSON.stringify({ detail: "progress unavailable" }), { status: 503, headers: { "content-type": "application/json" } }))
    : fetch(input, init));
  await recoverWithHls(true);
  retry = true;
  if (control === "retry") await settle(() => host.querySelector<HTMLButtonElement>(".player-error button")!.click());
  if (control === "play") await settle(() => host.querySelector<HTMLButtonElement>(".center-play")!.click());
  if (control === "space") await settle(() => window.dispatchEvent(new KeyboardEvent("keydown", { code: "Space", key: " ", bubbles: true })));
  if (control === "original") {
    await openQualityMenu();
    const original = Array.from(host.querySelectorAll<HTMLButtonElement>(".quality-mode-list button")).find(b => b.textContent?.startsWith("原画"))!;
    await settle(() => original.click());
  }
  expect(transcodeStarts).toHaveLength(0);
  expect(finish).toBeTypeOf("function");
  const item = { bangumi_id: 77, episode: 21, file: 0, position: 1078.834138, duration: 1400, completed: false };
  await settle(() => finish(new Response(JSON.stringify({ item }), { headers: { "content-type": "application/json" } })));
  expect(transcodeStarts).toHaveLength(1);
  expect(transcodeStarts[0].start_time).toBe(1078.834138);
  expect(writes).toHaveLength(0);
});

it("keeps a quality change behind the pending authoritative startup read", async () => {
  metadataUnavailable = false;
  const fetch = globalThis.fetch;
  let finish!: (value: Response) => void;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => input.includes("watch-progress/item")
    ? new Promise<Response>(resolve => { finish = resolve; }) : fetch(input, init));
  await recoverWithHls(true);
  await openQualityMenu();
  const original = Array.from(host.querySelectorAll<HTMLButtonElement>(".quality-mode-list button")).find(b => b.textContent?.startsWith("原画"))!;
  await settle(() => original.click());
  expect(transcodeStarts).toHaveLength(0);
  const item = { bangumi_id: 77, episode: 21, file: 0, position: 1078.834138, duration: 1400, completed: false };
  await settle(() => finish(new Response(JSON.stringify({ item }), { headers: { "content-type": "application/json" } })));
  expect(transcodeStarts).toHaveLength(1);
  expect(transcodeStarts[0].start_time).toBe(1078.834138);
});

it("keeps the complete transcode source duration after metadata failure and late HLS metadata", async () => {
  const video = await recoverWithHls();
  expect(host.querySelector<HTMLInputElement>('input[aria-label="播放进度"]')?.max).toBe("1421.013333");
  expect(host.querySelector(".seek-control")?.textContent).toContain("23:41");
  // A paused preview is not watch progress. Model decoded advancing playback
  // before testing the duration persisted by the subsequent pause.
  Object.defineProperty(video, "paused", { configurable: true, value: false });
  video.currentTime = 9.9;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  video.currentTime = 10;
  await settle(() => { video.dispatchEvent(new Event("timeupdate")); video.dispatchEvent(new Event("pause")); });
  expect(writes.at(-1)?.duration).toBe(1421.013333);
});

it.each([2, 3])("resumes an unbuffered user seek with two seconds of data at readyState %s", async (readyState) => {
  metadataUnavailable = false;
  compatibilityRequired = false;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, {
    duration: { configurable: true, value: 1400 },
    paused: { configurable: true, value: false },
  });
  await settle(() => { video.currentTime = 10; video.dispatchEvent(new Event("timeupdate")); });
  await settle(() => { video.currentTime = 10.1; video.dispatchEvent(new Event("timeupdate")); });
  vi.useFakeTimers();
  try {
    const input = host.querySelector<HTMLInputElement>('[aria-label="播放进度"]')!;
    Object.defineProperty(video, "readyState", { configurable: true, value: 1 });
    Object.defineProperty(video, "buffered", { configurable: true, value: { length: 0 } });
    await settle(() => {
      input.focus(); input.value = "300";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new PointerEvent("pointerup", { bubbles: true })); input.blur();
    });
    Object.defineProperties(video, {
      paused: { configurable: true, value: true },
      readyState: { configurable: true, value: readyState },
      buffered: { configurable: true, value: { length: 1, start: () => 300, end: () => 302.2 } },
    });
    vi.spyOn(video, "play").mockImplementation(() => {
      Object.defineProperty(video, "paused", { configurable: true, value: false });
      return Promise.resolve();
    });
    await settle(() => video.dispatchEvent(new Event("canplay")));
    expect(video.paused).toBe(false);
  } finally { vi.useRealTimers(); }
});

it("resumes continuous playback with a current frame and 18.35 seconds buffered instead of waiting for future-data readiness", async () => {
  metadataUnavailable = false;
  compatibilityRequired = false;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, {
    duration: { configurable: true, value: 1400 },
    paused: { configurable: true, writable: true, value: false },
  });
  await settle(() => video.dispatchEvent(new Event("playing")));
  vi.useFakeTimers();
  try {
    video.currentTime = 234.319837;
    Object.defineProperties(video, {
      paused: { configurable: true, writable: true, value: true },
      readyState: { configurable: true, value: 2 },
      buffered: { configurable: true, value: { length: 1, start: () => 164.455958, end: () => 252.668 } },
    });
    const play = vi.spyOn(video, "play").mockImplementation(() => {
      Object.defineProperty(video, "paused", { value: false, writable: true });
      return Promise.resolve();
    });
    await settle(() => video.dispatchEvent(new Event("waiting")));
    await act(async () => { await vi.advanceTimersByTimeAsync(500); });
    expect(play).toHaveBeenCalledOnce();
    expect(video.paused).toBe(false);
  } finally { vi.useRealTimers(); }
});

it.each(["user-pause", "autoplay-rejection"])("keeps comments usable when playback stops before the first frame: %s", async (reason) => {
  await import("../components/BgmComments");
  metadataUnavailable = false;
  compatibilityRequired = false;
  if (reason === "autoplay-rejection") {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockRejectedValue(new DOMException("Gesture required", "NotAllowedError"));
  } else vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(() => new Promise<void>(() => {}));
  vi.useFakeTimers();
  try {
    const video = await recoverWithHls(true);
    expect(host.querySelector(".watch-comments-refresh")).toBeNull();
    if (reason === "user-pause") {
      Object.defineProperty(video, "paused", { configurable: true, value: false });
      await settle(() => (host.querySelector('button[aria-label="播放"], button[aria-label="暂停"]') as HTMLButtonElement).click());
    }
    await act(async () => { await vi.advanceTimersByTimeAsync(400); });
    await settle(() => {});
    expect(host.querySelector(".watch-comments-refresh")).not.toBeNull();
  } finally { vi.useRealTimers(); }
});

it("leaves an unknown HLS total unknown instead of advertising a two-second episode", async () => {
  sourceDuration = null;
  const video = await recoverWithHls();
  expect(host.querySelector(".seek-control")?.textContent).toBe("00:00 / 00:00");
  expect(host.querySelector<HTMLInputElement>('input[aria-label="播放进度"]')?.max).toBe("1");
  // A paused preview is not watch progress. Model decoded advancing playback
  // before testing the duration persisted by the subsequent pause.
  Object.defineProperty(video, "paused", { configurable: true, value: false });
  video.currentTime = 9.9;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  video.currentTime = 10;
  await settle(() => { video.dispatchEvent(new Event("timeupdate")); video.dispatchEvent(new Event("pause")); });
  expect(writes.at(-1)?.duration).toBe(0);
});

it("supports the legacy top-level full duration when the source duration is absent", async () => {
  sourceDuration = null;
  legacyDuration = 1421.013333;
  await recoverWithHls();
  expect(host.querySelector(".seek-control")?.textContent).toBe("00:00 / 23:41");
});

it("retains startup metadata when transcode status cannot provide a full duration", async () => {
  metadataUnavailable = false;
  sourceDuration = null;
  await recoverWithHls();
  expect(host.querySelector(".seek-control")?.textContent).toBe("00:00 / 23:20");
});

it("allows a genuinely short direct file to use its native duration", async () => {
  metadataUnavailable = false;
  metadataDuration = null;
  compatibilityRequired = false;
  await recoverWithHls();
  expect(host.querySelector(".seek-control")?.textContent).toBe("00:00 / 00:02");
});

it("opens a previously finished direct episode at its beginning rather than immediately reaching its end", async () => {
  metadataUnavailable = false;
  compatibilityRequired = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 1400, duration: 1400, completed: true };
  const video = await recoverWithHls();
  expect(video.currentTime).toBe(0);
  expect(host.querySelector(".seek-control")?.textContent).toBe("00:00 / 23:20");
  expect(video.src).toContain("episode=21");
});

it("finishes a seek preview on blur so playback time and saved progress advance again", async () => {
  metadataUnavailable = false;
  compatibilityRequired = false;
  const video = await recoverWithHls();
  Object.defineProperty(video, "duration", { configurable: true, value: 1400 });
  video.currentTime = 10;
  await settle(() => { video.dispatchEvent(new Event("timeupdate")); });
  expect(host.querySelector(".seek-control")?.textContent).toBe("00:10 / 23:20");
  vi.useFakeTimers();
  try {
    const input = host.querySelector<HTMLInputElement>('[aria-label="播放进度"]')!;
    await settle(() => {
      input.focus();
      input.value = "0";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.blur(); // AX change or focus switch: no pointerup / keyup follows.
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(250); });
    // The DOM has no decoder: model actual advancing playback after the seek,
    // rather than treating a manually assigned paused preview as playback.
    Object.defineProperty(video, "paused", { configurable: true, value: false });
    video.currentTime = 0.01;
    await settle(() => video.dispatchEvent(new Event("timeupdate")));
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    video.currentTime = 0.1;
    await settle(() => video.dispatchEvent(new Event("timeupdate")));
    video.currentTime = 12.5;
    await settle(() => { video.dispatchEvent(new Event("timeupdate")); video.dispatchEvent(new Event("pause")); });
    expect(host.querySelector(".seek-control")?.textContent).toBe("00:12 / 23:20");
    expect(writes.at(-1)?.position).toBe(12.5);
  } finally { vi.useRealTimers(); }
});

it("does not resume the outgoing gate while a second drag is still previewing", async () => {
  metadataUnavailable = false; compatibilityRequired = false;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 },
    paused: { configurable: true, writable: true, value: false } });
  vi.spyOn(video, "pause").mockImplementation(() => Object.defineProperty(video, "paused", { value: true, writable: true }));
  const play = vi.spyOn(video, "play").mockImplementation(() => {
    Object.defineProperty(video, "paused", { value: false, writable: true }); return Promise.resolve();
  });
  vi.useFakeTimers();
  try {
    const input = host.querySelector<HTMLInputElement>('[aria-label="播放进度"]')!;
    Object.defineProperty(video, "readyState", { configurable: true, value: 1 });
    Object.defineProperty(video, "buffered", { configurable: true, value: { length: 0 } });
    await settle(() => {
      input.value = "300"; input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
    });
    await settle(() => {
      input.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
      input.value = "600"; input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    Object.defineProperties(video, { readyState: { configurable: true, value: 4 },
      buffered: { configurable: true, value: { length: 1, start: () => 0, end: () => 1000 } } });
    await settle(() => { video.dispatchEvent(new Event("canplay")); video.dispatchEvent(new Event("progress")); });
    await act(async () => { await vi.advanceTimersByTimeAsync(520); });
    expect(play).not.toHaveBeenCalled();
    expect(video.paused).toBe(true);
    await settle(() => input.dispatchEvent(new PointerEvent("pointerup", { bubbles: true })));
    expect(video.currentTime).toBe(600);
    expect(play).toHaveBeenCalledOnce();
  } finally { vi.useRealTimers(); }
});

it("cancels a pending seek on explicit pause even when the video is already paused for buffering", async () => {
  metadataUnavailable = false; compatibilityRequired = false;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 },
    paused: { configurable: true, writable: true, value: false } });
  vi.spyOn(video, "pause").mockImplementation(() => Object.defineProperty(video, "paused", { value: true, writable: true }));
  vi.useFakeTimers();
  try {
    const input = host.querySelector<HTMLInputElement>('[aria-label="播放进度"]')!;
    Object.defineProperty(video, "readyState", { configurable: true, value: 1 });
    Object.defineProperty(video, "buffered", { configurable: true, value: { length: 0 } });
    await settle(() => {
      input.value = "300"; input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
    });
    await settle(() => (host.querySelector('button[aria-label="播放"], button[aria-label="暂停"]') as HTMLButtonElement).click());
    expect(window.__aniplayerMetrics?.summary().seekEvents).toEqual(expect.arrayContaining([
      expect.objectContaining({ kind: "seek_cancelled", value: 300, detail: "intent" }),
    ]));
    Object.defineProperty(video, "paused", { value: false, writable: true });
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    await settle(() => { video.currentTime = 300; video.dispatchEvent(new Event("timeupdate")); });
    await settle(() => { video.currentTime = 300.04; video.dispatchEvent(new Event("timeupdate")); });
    expect(window.__aniplayerMetrics?.summary().seekEvents).not.toEqual(expect.arrayContaining([
      expect.objectContaining({ kind: "seek_frame_advanced" }),
    ]));
  } finally { vi.useRealTimers(); }
});

it("ignores old seeked data while compatibility source assembly is waiting for its start response", async () => {
  vi.stubGlobal("MediaError", { MEDIA_ERR_ABORTED: 1, MEDIA_ERR_NETWORK: 2, MEDIA_ERR_DECODE: 3, MEDIA_ERR_SRC_NOT_SUPPORTED: 4 });
  metadataUnavailable = false; compatibilityRequired = false;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 },
    paused: { configurable: true, writable: true, value: false }, seeking: { configurable: true, writable: true, value: true } });
  vi.spyOn(video, "pause").mockImplementation(() => Object.defineProperty(video, "paused", { value: true, writable: true }));
  const play = vi.spyOn(video, "play").mockResolvedValue();
  const originalFetch = globalThis.fetch;
  let finish!: (value: Response) => void;
  const startResponse = new Promise<Response>(resolve => { finish = resolve; });
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => input.includes("/transcode/start") ? startResponse : originalFetch(input, init));
  vi.useFakeTimers();
  try {
    const input = host.querySelector<HTMLInputElement>('[aria-label="播放进度"]')!;
    await settle(() => {
      input.value = "30"; input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
    });
    Object.defineProperty(video, "error", { value: { code: 4, message: "fixture source not supported" } });
    // Cached target data may prime play before the later source failure. Only
    // calls after replacement assembly starts would revive the outgoing seek.
    expect(play).toHaveBeenCalledOnce();
    play.mockClear();
    await settle(() => video.dispatchEvent(new Event("error")));
    Object.defineProperty(video, "seeking", { value: false, writable: true });
    await settle(() => { video.dispatchEvent(new Event("seeked")); video.dispatchEvent(new Event("loadeddata")); video.dispatchEvent(new Event("canplay")); });
    expect(play).not.toHaveBeenCalled();
    expect(window.__aniplayerMetrics?.summary().seekEvents).toEqual(expect.arrayContaining([
      expect.objectContaining({ kind: "seek_cancelled", value: 30, detail: "source-change" }),
    ]));
  } finally {
    await settle(() => finish(new Response(JSON.stringify({ ok: false, error: "fixture cancelled" }), { headers: { "Content-Type": "application/json" } })));
    vi.useRealTimers();
  }
});

it("cancels the pending buffered transaction when the user switches back to original media", async () => {
  metadataUnavailable = false; compatibilityRequired = false;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 },
    paused: { configurable: true, writable: true, value: false }, seeking: { configurable: true, writable: true, value: true } });
  vi.spyOn(video, "pause").mockImplementation(() => Object.defineProperty(video, "paused", { value: true, writable: true }));
  const input = host.querySelector<HTMLInputElement>('[aria-label="播放进度"]')!;
  await settle(() => {
    input.value = "30"; input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
  });
  const menu = host.querySelector('button[aria-label^="清晰度"]') as HTMLButtonElement;
  await settle(() => menu.click());
  const original = [...host.querySelectorAll<HTMLButtonElement>(".quality-mode-list button")].find(button => button.querySelector("b")?.textContent?.startsWith("原画"))!;
  await settle(() => original.click());
  expect(window.__aniplayerMetrics?.summary().seekEvents).toEqual(expect.arrayContaining([
    expect.objectContaining({ kind: "seek_cancelled", value: 30, detail: "source-change" }),
  ]));
  Object.defineProperties(video, { paused: { value: false, writable: true }, seeking: { value: false, writable: true } });
  await settle(() => { video.currentTime = 30; video.dispatchEvent(new Event("timeupdate")); });
  await settle(() => { video.currentTime = 30.04; video.dispatchEvent(new Event("timeupdate")); });
  expect(window.__aniplayerMetrics?.summary().seekEvents).not.toEqual(expect.arrayContaining([
    expect.objectContaining({ kind: "seek_frame_advanced" }),
  ]));
});


it('shows pause for pending playback and clears waiting feedback when Space cancels it', async () => {
  metadataUnavailable = false; compatibilityRequired = false;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { readyState: { configurable: true, value: 1 }, paused: { configurable: true, value: true }, buffered: { configurable: true, value: { length: 0 } } });
  await settle(() => video.dispatchEvent(new Event('waiting')));
  expect(host.querySelector('.room-sync-hud')?.textContent).toContain('缓冲');
  expect(host.querySelector('.room-sync-hud')?.textContent).not.toContain('实时速度不可用');
  expect(host.querySelector('[aria-label="暂停"]')).not.toBeNull();
  expect(host.querySelector('.center-play')).toBeNull();
  await settle(() => window.dispatchEvent(new KeyboardEvent('keydown', { code: 'Space', key: ' ', bubbles: true })));
  expect(host.querySelector('[aria-label="播放"]')).not.toBeNull();
  expect(host.querySelector('.room-sync-hud')).toBeNull();
  await settle(() => video.dispatchEvent(new Event('progress')));
  expect(host.querySelector('.room-sync-hud')).toBeNull();
});

it('starts native waiting without media events and retains the saved target on recovery', async () => {
  metadataUnavailable = false; compatibilityRequired = false; originalStreams = true;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 300, duration: 1400, completed: false };
  localStorage.setItem('ab-player-mode:test', 'manual');
  vi.useFakeTimers();
  try {
    await settle(() => root.render(createElement(QueryClientProvider, { client: queryClient },
      createElement(MemoryRouter, { initialEntries: ['/watch?bangumi_id=77&episode=21&file=0&autoplay=1'] },
        createElement(WatchPage, { user: { id: 'test', username: 'test', role: 'user', enabled: true, is_admin: false, permissions: ['monitor.view'] }, preferences: {}, onPreferences: () => undefined })))));
    expect(host.querySelector('.room-sync-hud')?.textContent).toContain('恢复播放位置');
    await act(async () => { await vi.advanceTimersByTimeAsync(4500); });
    expect(transcodeStarts).toHaveLength(1);
    expect(transcodeStarts[0]).toMatchObject({ packaging: 'original-hls', quality_height: 1080, start_time: 300 });
  } finally { vi.useRealTimers(); }
});

it.each([true, false])('automatic native recovery retains available adaptive choices (multi=%s)', async multi => {
  metadataUnavailable = false; compatibilityRequired = false; originalStreams = true;
  multiVariantAvailable = multi;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 300, duration: 1400, completed: false };
  localStorage.setItem('ab-player-mode:test', 'auto');
  vi.useFakeTimers();
  try {
    await settle(() => root.render(createElement(QueryClientProvider, { client: queryClient },
      createElement(MemoryRouter, { initialEntries: ['/watch?bangumi_id=77&episode=21&file=0&autoplay=1'] },
        createElement(WatchPage, { user: { id: 'test', username: 'test', role: 'user', enabled: true, is_admin: false, permissions: ['monitor.view'] }, preferences: {}, onPreferences: () => undefined })))));
    await act(async () => { await vi.advanceTimersByTimeAsync(4500); });
    expect(transcodeStarts).toHaveLength(1);
    expect(transcodeStarts[0]).toMatchObject({ profile_id: multi ? 'auto' : 'p1080', start_time: 300 });
    expect(transcodeStarts[0].packaging).toBeUndefined();
  } finally { vi.useRealTimers(); }
});

it('does not strand native playback behind an outdated saved position beyond the actual media duration', async () => {
  metadataUnavailable = false; compatibilityRequired = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 300, duration: 1400, completed: false };
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 200 }, paused: { configurable: true, value: true },
    readyState: { configurable: true, value: 2 }, buffered: { configurable: true, value: { length: 1, start: () => 0, end: () => 60 } } });
  const play = vi.spyOn(video, 'play').mockResolvedValue(undefined);
  await settle(() => { video.dispatchEvent(new Event('loadedmetadata')); video.dispatchEvent(new Event('canplay')); });
  expect(play).toHaveBeenCalled();
});


it('offers a real source retry on the first Play after a startup failure instead of toggling stale intent', async () => {
  await settle(() => root.render(createElement(QueryClientProvider, { client: queryClient },
    createElement(MemoryRouter, { initialEntries: ['/watch?bangumi_id=77&episode=21&file=0&autoplay=1'] },
      createElement(WatchPage, { user: { id: 'test', username: 'test', role: 'user', enabled: true, is_admin: false, permissions: ['monitor.view'] }, preferences: {}, onPreferences: () => undefined })))));
  expect(host.querySelector('.player-error')?.textContent).toContain('metadata unavailable');
  const play = host.querySelector<HTMLButtonElement>('.modern-controls button[aria-label="播放"]');
  expect(play).not.toBeNull();
  await settle(() => play!.click());
  expect(transcodeStarts).toHaveLength(1);
  expect(host.querySelector('.player-error')).toBeNull();
});

it('retries a visible source failure with the first Space key even if autoplay intent was retained', async () => {
  await settle(() => root.render(createElement(QueryClientProvider, { client: queryClient },
    createElement(MemoryRouter, { initialEntries: ['/watch?bangumi_id=77&episode=21&file=0&autoplay=1'] },
      createElement(WatchPage, { user: { id: 'test', username: 'test', role: 'user', enabled: true, is_admin: false, permissions: ['monitor.view'] }, preferences: {}, onPreferences: () => undefined })))));
  expect(host.querySelector('.player-error')).not.toBeNull();
  await settle(() => window.dispatchEvent(new KeyboardEvent('keydown', { code: 'Space', key: ' ', bubbles: true })));
  expect(transcodeStarts).toHaveLength(1);
});

it("pagehide must retain the pending saved position during a paused preview", async () => {
  metadataUnavailable = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 606.613642, duration: 1400, completed: false };
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  video.currentTime = 0.05;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  writes.length = 0;
  await settle(() => window.dispatchEvent(new Event("pagehide")));
  expect(writes.at(-1)?.position).toBe(606.613642);
});

it("native decode reset must retain the last correct advancing frame", async () => {
  vi.stubGlobal("MediaError", { MEDIA_ERR_ABORTED: 1, MEDIA_ERR_NETWORK: 2, MEDIA_ERR_DECODE: 3, MEDIA_ERR_SRC_NOT_SUPPORTED: 4 });
  metadataUnavailable = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 606.613642, duration: 1400, completed: false };
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 }, paused: { configurable: true, value: false } });
  video.currentTime = 606.7;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  video.currentTime = 607;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  Object.defineProperty(video, "error", { configurable: true, value: { code: 3, message: "buffer append failed" } });
  video.currentTime = 0;
  await settle(() => video.dispatchEvent(new Event("error")));
  expect(transcodeStarts.at(-1)?.start_time).toBe(607);
});

it("keeps the pending saved position when the player is unmounted before playback", async () => {
  metadataUnavailable = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 606.613642, duration: 1400, completed: false };
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  video.currentTime = 0.05;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  writes.length = 0;
  await settle(() => root.render(null));
  expect(writes.at(-1)).toMatchObject({ episode: 21, position: 606.613642 });
});

it("saves outgoing pending resume under the old episode identity when navigating to another episode", async () => {
  metadataUnavailable = false;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 606.613642, duration: 1400, completed: false };
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  video.currentTime = 0.05;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  writes.length = 0;
  startupProgress = { bangumi_id: 77, episode: 22, file: 0, position: 90, duration: 1400, completed: false };
  await settle(() => navigateFixture("/watch?bangumi_id=77&episode=22&file=0&autoplay=1"));
  expect(writes.filter(item => item.episode === 21)).not.toHaveLength(0);
  expect(writes.filter(item => item.episode === 21).every(item => item.position === 606.613642)).toBe(true);
  await settle(() => window.dispatchEvent(new Event("pagehide")));
  expect(writes.at(-1)).toMatchObject({ episode: 22, position: 90 });
});

it.each(["online", "retry"])("retains confirmed playback through direct network clock reset via %s", async mode => {
  vi.stubGlobal("MediaError", { MEDIA_ERR_ABORTED: 1, MEDIA_ERR_NETWORK: 2, MEDIA_ERR_DECODE: 3, MEDIA_ERR_SRC_NOT_SUPPORTED: 4 });
  metadataUnavailable = false; compatibilityRequired = false;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 }, paused: { configurable: true, value: false } });
  video.currentTime = 606.7;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  video.currentTime = 607;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  const load = vi.spyOn(video, "load").mockImplementation(() => undefined);
  Object.defineProperty(video, "error", { configurable: true, value: { code: 2, message: "network failed" } });
  video.currentTime = 0;
  vi.useFakeTimers();
  try {
    await settle(() => video.dispatchEvent(new Event("error")));
    if (mode === "online") await settle(() => window.dispatchEvent(new Event("online")));
    else await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(load).toHaveBeenCalledTimes(1);
    await settle(() => video.dispatchEvent(new Event("loadedmetadata")));
    expect(video.currentTime).toBe(607);
  } finally { vi.useRealTimers(); }
});

it("retains confirmed playback in offline history when the decoder clock resets", async () => {
  metadataUnavailable = false; compatibilityRequired = false;
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 }, paused: { configurable: true, value: false } });
  video.currentTime = 606.7;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  video.currentTime = 607;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  video.currentTime = 0;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  expect(allPendingProgress("test").at(-1)?.position).toBe(607);
});

it.each(['auto', 'manual'])('guest native recovery respects adaptive availability and existing %s mode', async mode => {
  const sockets: RoomSocket[] = [];
  class RoomSocket {
    static CLOSING = 2;
    readyState = 1;
    onopen: (() => void) | null = null;
    onmessage: ((event: { data: string }) => void) | null = null;
    onclose: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor() { sockets.push(this); }
    send() {}
    close() { this.readyState = 3; }
  }
  vi.stubGlobal('WebSocket', RoomSocket);
  // happy-dom omits the constructor media readiness constants.
  vi.stubGlobal('HTMLMediaElement', new Proxy(HTMLMediaElement, { get: (target, key, receiver) => key === 'HAVE_FUTURE_DATA' ? 3 : Reflect.get(target, key, receiver) }));
  metadataUnavailable = false; compatibilityRequired = false; originalStreams = true; multiVariantAvailable = true; metadataRecipe = startupMeasurement;
  localStorage.setItem('ab-player-mode:test', mode);
  await settle(() => root.render(createElement(QueryClientProvider, { client: queryClient },
    createElement(MemoryRouter, { initialEntries: ['/watch?bangumi_id=77&episode=21&file=0&room=fixture&autoplay=1'] },
      createElement(WatchPage, { user: { id: 'test', username: 'test', role: 'user', enabled: true, is_admin: false, permissions: ['monitor.view'] }, preferences: {}, onPreferences: () => undefined })))));
  expect(transcodeStarts).toHaveLength(0);
  const socket = sockets[0];
  expect(socket).toBeDefined();
  const video = host.querySelector('video')!;
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 }, readyState: { configurable: true, value: 1 }, buffered: { configurable: true, value: { length: 0 } } });
  await settle(() => video.dispatchEvent(new Event('loadedmetadata')));
  await settle(() => socket.onmessage!({ data: JSON.stringify({ type: 'room', role: 'guest',
    room: { id: 'fixture', name: 'Fixture', title: 'Fixture episode', host_username: 'host', bangumi_id: 77, episode: 21, file: 0, members: 2, host_connected: true, created_at: 1, updated_at: 1 },
    state: { type: 'state', position: 300, duration: 1400, playing: true, buffering: false, playback_rate: 1, server_time: Date.now() / 1000 } }) }));
  expect(transcodeStarts).toHaveLength(1);
  expect(transcodeStarts[0]).toMatchObject({ profile_id: mode === 'auto' ? 'auto' : 'p720', start_time: expect.any(Number) });
  expect(Number(transcodeStarts[0].start_time)).toBeGreaterThanOrEqual(300);
});

it('follows a playing host for a guest who joined without an autoplay flag', async () => {
  const sockets: RoomSocket[] = [];
  class RoomSocket {
    static CLOSING = 2;
    readyState = 1;
    onopen: (() => void) | null = null;
    onmessage: ((event: { data: string }) => void) | null = null;
    onclose: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor() { sockets.push(this); }
    send() {}
    close() { this.readyState = 3; }
  }
  vi.stubGlobal('WebSocket', RoomSocket);
  vi.stubGlobal('HTMLMediaElement', new Proxy(HTMLMediaElement, {
    get: (target, key, receiver) => key === "HAVE_FUTURE_DATA" ? 3 : Reflect.get(target, key, receiver),
  }));
  metadataUnavailable = false; compatibilityRequired = false;
  await settle(() => root.render(createElement(QueryClientProvider, { client: queryClient },
    createElement(MemoryRouter, { initialEntries: ['/watch?bangumi_id=77&episode=21&file=0&room=fixture'] },
      createElement(WatchPage, { user: { id: 'test', username: 'test', role: 'user', enabled: true, is_admin: false, permissions: ['monitor.view'] }, preferences: {}, onPreferences: () => undefined })))));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
  expect(sockets[0]).toBeDefined();
  const video = host.querySelector('video')!;
  Object.defineProperties(video, {
    duration: { configurable: true, value: 1400 },
    readyState: { configurable: true, value: 4 },
    buffered: { configurable: true, value: { length: 1, start: () => 0, end: () => 60 } },
    paused: { configurable: true, writable: true, value: true },
  });
  const play = vi.spyOn(video, 'play').mockImplementation(() => {
    Object.defineProperty(video, 'paused', { configurable: true, writable: true, value: false });
    return Promise.resolve();
  });
  await settle(() => video.dispatchEvent(new Event('loadedmetadata')));
  await settle(() => sockets[0].onmessage!({ data: JSON.stringify({ type: 'room', role: 'guest',
    room: { id: 'fixture', name: 'Fixture', title: 'Fixture episode', host_username: 'host', bangumi_id: 77, episode: 21, file: 0, members: 2, host_connected: true, created_at: 1, updated_at: 1 },
    state: { type: 'state', position: 0, duration: 1400, playing: true, buffering: false, playback_rate: 1, server_time: Date.now() / 1000 } }) }));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
  expect(play).toHaveBeenCalled();
  expect(video.paused).toBe(false);

  const pause = vi.spyOn(video, "pause");
  const heartbeat = (state: { playing: boolean; buffering: boolean; position: number }) =>
    sockets[0].onmessage!({ data: JSON.stringify({ type: "state", duration: 1400, playback_rate: 1, ...state }) });
  await settle(() => heartbeat({ playing: false, buffering: true, position: 0 }));
  expect(pause).not.toHaveBeenCalled();
  await settle(() => heartbeat({ playing: true, buffering: false, position: 0.5 }));
  expect(pause).not.toHaveBeenCalled();
  await settle(() => heartbeat({ playing: false, buffering: false, position: 0.5 }));
  expect(pause).toHaveBeenCalledOnce();

  await settle(() => heartbeat({ playing: true, buffering: false, position: 0.5 }));
  vi.useFakeTimers();
  try {
    Object.defineProperties(video, {
      readyState: { configurable: true, value: 1 },
      seeking: { configurable: true, value: false },
      buffered: { configurable: true, value: { length: 0 } },
    });
    await settle(() => video.dispatchEvent(new Event("waiting")));
    await act(async () => { await vi.advanceTimersByTimeAsync(2_600); });
    expect(transcodeStarts).toHaveLength(0);
    await settle(() => video.dispatchEvent(new Event("stalled")));
    await act(async () => { await vi.advanceTimersByTimeAsync(3_400); });
    expect(transcodeStarts).toHaveLength(1);
  } finally { vi.useRealTimers(); }
});

it("prebuffers a coordinated host start and waits for the server start time", async () => {
  const sockets: RoomSocket[] = [];
  class RoomSocket {
    static OPEN = 1;
    static CLOSING = 2;
    readyState = 1;
    onopen: (() => void) | null = null;
    onmessage: ((event: { data: string }) => void) | null = null;
    onclose: (() => void) | null = null;
    onerror: (() => void) | null = null;
    sent: Array<Record<string, unknown>> = [];
    constructor() { sockets.push(this); }
    send(message: string) { this.sent.push(JSON.parse(message)); }
    close() { this.readyState = 3; }
  }
  vi.stubGlobal("WebSocket", RoomSocket);
  metadataUnavailable = false; compatibilityRequired = false;
  await settle(() => root.render(createElement(QueryClientProvider, { client: queryClient },
    createElement(MemoryRouter, { initialEntries: ["/watch?bangumi_id=77&episode=21&file=0&room=fixture"] },
      createElement(WatchPage, { user: { id: "test", username: "test", role: "user", enabled: true, is_admin: false, permissions: ["monitor.view"] }, preferences: {}, onPreferences: () => undefined })))));
  const socket = sockets[0];
  const video = host.querySelector("video")!;
  let bufferedEnd = 2;
  Object.defineProperties(video, {
    duration: { configurable: true, value: 1400 }, readyState: { configurable: true, value: 4 },
    buffered: { configurable: true, value: { length: 1, start: () => 0, end: () => bufferedEnd } },
    paused: { configurable: true, writable: true, value: true },
  });
  const play = vi.spyOn(video, "play").mockResolvedValue();
  await settle(() => video.dispatchEvent(new Event("loadedmetadata")));
  const receive = (message: Record<string, unknown>) =>
    settle(() => socket.onmessage!({ data: JSON.stringify(message) }));
  vi.useFakeTimers({ toFake: ["performance", "setTimeout", "clearTimeout"] });
  try {
    await receive({ type: "room", role: "host", room: { id: "fixture", bangumi_id: 77, episode: 21, file: 0, members: 2 } });
    expect(socket.sent).toContainEqual({ type: "sync_hello", version: 1 });
    await receive({ type: "sync_supported", version: 1, server_time: 1000 });
    await settle(() => host.querySelector<HTMLButtonElement>(".center-play")!.click());
    expect(socket.sent).toContainEqual(expect.objectContaining({ type: "sync_request", action: "play", media: [77, 21, 0] }));
    const command = { type: "room_sync", revision: 1, media: [77, 21, 0], position: 0, playback_rate: 1, playing: true, server_time: 1000 };
    await receive({ ...command, phase: "prepare", deadline: 1008 });
    expect(socket.sent).not.toContainEqual({ type: "sync_ready", revision: 1 });
    expect(play).not.toHaveBeenCalled();
    bufferedEnd = 6;
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    expect(socket.sent).toContainEqual({ type: "sync_ready", revision: 1 });
    expect(play).not.toHaveBeenCalled();
    await receive({ ...command, phase: "start", start_at: 1001 });
    await act(async () => { await vi.advanceTimersByTimeAsync(899); });
    expect(play).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(play).toHaveBeenCalledOnce();
  } finally { vi.useRealTimers(); }
});

it.each([{ native: true, decodedHeight: 720 }, { native: false, decodedHeight: 720 },
  { native: true, decodedHeight: 1080 }, { native: false, decodedHeight: 1080 }])('adopts the server fixed HD fallback without a second prepare ($native, $decodedHeight)', async ({ native, decodedHeight }) => {
  metadataUnavailable = false; multiVariantAvailable = true; encodedUntil = 1400;
  readyRecipe = { status: 'unmeasured' }; readyProfile = { id: 'p720', height: 720 }; readyOutputHeight = decodedHeight;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 300, duration: 1400, completed: false };
  const instances: FixedFallbackHls[] = [];
  class FixedFallbackHls {
    static isSupported() { return true; }
    static Events = { DESTROYING: 'destroy', MANIFEST_PARSED: 'manifest', LEVEL_SWITCHED: 'level', FRAG_BUFFERED: 'frag', ERROR: 'error' };
    config = { minAutoBitrate: 0 }; levels = [{}];
    currentLevel = 0; nextAutoLevel = 0; startLevel = -1; autoLevelCapping = -1; autoLevelEnabled = true;
    handlers = new Map<string, Array<() => void>>();
    on(event: string, callback: () => void) { this.handlers.set(event, [...(this.handlers.get(event) || []), callback]); }
    off(event: string, callback: () => void) { this.handlers.set(event, (this.handlers.get(event) || []).filter(item => item !== callback)); }
    loadSource() {}
    manifest() { this.handlers.get('manifest')?.forEach(callback => callback()); }
    attachMedia() {}
    destroy() { this.handlers.get('destroy')?.forEach(callback => callback()); }
    startLoad() {} stopLoad() {} recoverMediaError() {}
  }
  if (!native) {
    vi.spyOn(hlsRuntime, 'loadHlsRuntime').mockResolvedValue({ default: FixedFallbackHls } as unknown as Awaited<ReturnType<typeof hlsRuntime.loadHlsRuntime>>);
    vi.spyOn(playbackHls, 'createPlaybackHls').mockImplementation(() => { const engine = new FixedFallbackHls(); instances.push(engine); return engine as unknown as Hls; });
  }
  const video = await recoverWithHls(true);
  if (!native) await settle(() => instances[0].manifest());
  expect(transcodeStarts).toHaveLength(1);
  expect(transcodeStarts[0]).toMatchObject({ profile_id: 'auto', start_time: 300 });
  Object.defineProperty(video, 'videoHeight', { configurable: true, value: decodedHeight });
  await settle(() => video.dispatchEvent(new Event('resize')));
  expect(host.querySelector('[aria-label^="清晰度"]')?.getAttribute('aria-label')).toBe(`清晰度 自动 · ${decodedHeight}P`);
  // Native-HLS manual locking still requires a matching nominal fixed height.
  if (native && decodedHeight !== 720) return;
  await openQualityMenu();
  await settle(() => tierButton(`${decodedHeight}P`).click());
  expect(transcodeStarts).toHaveLength(1);
  expect(host.querySelector('[aria-label^="清晰度"]')?.getAttribute('aria-label')).toBe(`清晰度 ${decodedHeight}P`);
});


const startupMeasurement = { status: 'measured', recipe_id: 'f'.repeat(64), metric: 'xpsnr-luma-7.1.5',
  comparison: 'sampled-content', render_basis: 'source', budget_basis: 'delivered-kbps', source_height: 1080,
  coverage: [[0, 3]], renditions: [
    { id: 'low', height: 1080, measured_kbps: 1200, quality: 38, playlist: 'stream_low.m3u8' },
    { id: 'high', height: 720, measured_kbps: 2400, quality: 44, playlist: 'stream_high.m3u8' }] };

it.each(['continue', 'data-saver'])('handles the measured-budget notice through the real page (%s)', async action => {
  metadataUnavailable = false; multiVariantAvailable = true; encodedUntil = 1400;
  readyRecipe = startupMeasurement; readyStartTime = 288;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 300, duration: 1400, completed: false };
  startupSubtitles = [{ id: 'embedded-2', language: '简体中文', render_mode: 'track' }];
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:budget-subtitle');
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
  type Callback = (event: string, data: unknown) => void;
  class BudgetHls {
    static isSupported() { return true; }
    static Events = { DESTROYING: 'destroy', MANIFEST_PARSED: 'manifest', LEVEL_SWITCHED: 'level',
      FRAG_LOADING: 'loading', FRAG_BUFFERED: 'buffered', FRAG_LOADED: 'loaded', FRAG_CHANGED: 'playing', ERROR: 'error' };
    config = { minAutoBitrate: 0, autoStartLoad: false };
    levels = [{ height: 1080, bitrate: 1_200_000, uri: 'stream_low.m3u8' },
      { height: 720, bitrate: 2_400_000, uri: 'stream_high.m3u8' }];
    currentLevel = -1; nextAutoLevel = -1; startLevel = -1; autoLevelCapping = -1; autoLevelEnabled = true;
    handlers = new Map<string, Set<Callback>>();
    on(event: string, callback: Callback) { if (!this.handlers.has(event)) this.handlers.set(event, new Set()); this.handlers.get(event)!.add(callback); }
    off(event: string, callback: Callback) { this.handlers.get(event)?.delete(callback); }
    emit(event: string, data: unknown = {}) { for (const callback of [...(this.handlers.get(event) || [])]) callback(event, data); }
    loadSource() { queueMicrotask(() => this.emit('manifest')); }
    attachMedia(media: HTMLVideoElement) { media.src = 'blob:budget-media'; }
    startLoad() {} stopLoad() {} recoverMediaError() {}
    destroy() { this.emit('destroy'); }
  }
  const instances: BudgetHls[] = [];
  vi.spyOn(hlsRuntime, 'loadHlsRuntime').mockResolvedValue({ default: BudgetHls } as unknown as Awaited<ReturnType<typeof hlsRuntime.loadHlsRuntime>>);
  vi.spyOn(playbackHls, 'createPlaybackHls').mockImplementation(() => { const hls = new BudgetHls(); instances.push(hls); return hls as unknown as Hls; });
  const video = await recoverWithHls(true), hls = instances[0];
  Object.defineProperty(video, 'duration', { configurable: true, value: 60 });
  await settle(() => video.dispatchEvent(new Event('loadedmetadata')));
  expect(video.currentTime).toBe(12);
  Object.defineProperty(video, 'buffered', { configurable: true, value: { length: 1, start: () => 0, end: () => 12.5 } });
  const epoch = Date.now(), start = epoch - performance.timeOrigin + 100;
  const url = `${window.location.origin}/api/transcode/hls/test/low-0.ts`;
  const stats = { loaded: 64000, loading: { start, first: start + 100, end: start + 4100 } };
  vi.spyOn(Date, 'now').mockReturnValue(epoch + 5000);
  vi.spyOn(performance, 'getEntriesByName').mockReturnValue([{ name: url, entryType: 'resource', startTime: start,
    responseStart: start + 100, responseEnd: start + 4100, transferSize: 64300, encodedBodySize: 64000 }] as PerformanceResourceTiming[]);
  await settle(() => hls.emit('loaded', { frag: { type: 'main', sn: 0, level: 0, duration: 2, url, stats } }));
  const notice = host.querySelector<HTMLElement>('[aria-label="网络与清晰度提示"]');
  expect(notice).not.toBeNull(); expect(transcodeStarts).toHaveLength(1);
  const button = [...notice!.querySelectorAll('button')].find(item => item.textContent === (action === 'continue' ? '继续自动' : '切换省流量'))!;
  await settle(() => button.click());
  expect(host.querySelector('[aria-label="网络与清晰度提示"]')).toBeNull();
  expect(video.querySelector('track')?.getAttribute('src')).toBe('blob:budget-subtitle');
  if (action === 'continue') {
    expect(transcodeStarts).toHaveLength(1); expect(instances).toHaveLength(1);
    expect(video.currentTime).toBe(12); expect(hls.autoLevelEnabled).toBe(true);
  } else {
    expect(transcodeStarts).toHaveLength(2);
    expect(transcodeStarts[1]).toMatchObject({ profile_id: 'p360', start_time: 300, subtitle_id: null });
    expect(localStorage.getItem('ab-player-mode:test')).toBe('data-saver');
  }
});

it('starts compatible measured auto immediately at authoritative history and keeps soft subtitles', async () => {
  metadataUnavailable = false; compatibilityRequired = false; multiVariantAvailable = true;
  metadataRecipe = startupMeasurement;
  // Metadata only permits routing; ready output keeps its own proof.
  readyRecipe = { status: 'unmeasured' }; readyProfile = { id: 'p720', height: 720 }; readyOutputHeight = 720;
  readyStartTime = 288; encodedUntil = 1400;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 300, duration: 1400, completed: false };
  startupSubtitles = [{ id: 'embedded-2', language: '简体中文', render_mode: 'track' }];
  localStorage.setItem('ab-player-mode:test', 'auto');
  const blobs = new Map<string, Blob>();
  let serial = 0;
  vi.spyOn(URL, 'createObjectURL').mockImplementation(blob => { const url = `blob:startup-subtitle-${++serial}`; blobs.set(url, blob as Blob); return url; });
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(url => { blobs.delete(url); });
  const video = await recoverWithHls(true);
  expect(transcodeStarts).toHaveLength(1);
  expect(transcodeStarts[0]).toMatchObject({ profile_id: 'auto', start_time: 300, subtitle_id: null });
  expect(transcodeStarts[0].packaging).toBeUndefined();
  expect(video.getAttribute('src')).toContain('/api/transcode/hls/');
  // A 2s EVENT frontier cannot yet contain local12. Once the actual
  // media duration grows, the same absolute resume authority must apply.
  Object.defineProperty(video, 'duration', { configurable: true, value: 60 });
  await settle(() => video.dispatchEvent(new Event('loadedmetadata')));
  expect(video.currentTime).toBe(12);
  const trackUrl = video.querySelector('track')!.getAttribute('src')!;
  expect(trackUrl).toContain('blob:startup-subtitle-');
  expect(await blobs.get(trackUrl)!.text()).toContain('简中字幕');
  Object.defineProperty(video, 'videoHeight', { configurable: true, value: 720 });
  await settle(() => video.dispatchEvent(new Event('resize')));
  expect(host.querySelector('[aria-label^="清晰度"]')?.getAttribute('aria-label')).toBe('清晰度 自动 · 720P');
  expect(transcodeStarts).toHaveLength(1);
});

it.each([undefined, { status: 'unmeasured' }, { ...startupMeasurement, source_height: 720 }])('keeps compatible unmeasured/invalid sources on their existing direct startup: %j', proof => {
  metadataUnavailable = false; compatibilityRequired = false; multiVariantAvailable = true; metadataRecipe = proof;
  localStorage.setItem('ab-player-mode:test', 'auto');
  return recoverWithHls(true).then(video => {
    expect(transcodeStarts).toHaveLength(0);
    expect(video.getAttribute('src')).toContain('/api/video?');
  });
});

it.each(['manual', 'original'])('retains compatible direct startup in %s despite a valid measured recipe', async mode => {
  metadataUnavailable = false; compatibilityRequired = false; multiVariantAvailable = true; metadataRecipe = startupMeasurement;
  localStorage.setItem('ab-player-mode:test', mode);
  const video = await recoverWithHls(true);
  expect(transcodeStarts).toHaveLength(0);
  expect(video.getAttribute('src')).toContain('/api/video?');
});

it('keeps burn selection and uses only the actual unmeasured ready output proof', async () => {
  metadataUnavailable = false; compatibilityRequired = false; multiVariantAvailable = true; metadataRecipe = startupMeasurement;
  localStorage.setItem('ab-player-mode:test', 'auto');
  startupSubtitles = [{ id: 'ass-2', language: '简体中文', render_mode: 'burn' }];
  readyRecipe = { status: 'unmeasured' }; readyProfile = { id: 'p720', height: 720 }; readyOutputHeight = 1080;
  encodedUntil = 1400;
  const video = await recoverWithHls(true);
  expect(transcodeStarts).toHaveLength(1);
  expect(transcodeStarts[0]).toMatchObject({ profile_id: 'auto', subtitle_id: 'ass-2' });
  Object.defineProperty(video, 'videoHeight', { configurable: true, value: 1080 });
  await settle(() => video.dispatchEvent(new Event('resize')));
  expect(host.querySelector('[aria-label^="清晰度"]')?.getAttribute('aria-label')).toBe('清晰度 自动 · 1080P');
  expect(video.querySelector('track')).toBeNull();
  expect(transcodeStarts).toHaveLength(1);
});

it('restores the selected subtitle as a soft track when leaving burn for direct original', async () => {
  metadataUnavailable = false; compatibilityRequired = false; originalStreams = true; encodedUntil = 1400;
  startupSubtitles = [{ id: 'ass-2', language: '简体中文', render_mode: 'burn' }];
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:subtitle-soft');
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
  const video = await recoverWithHls(true);
  expect(transcodeStarts[0]).toMatchObject({ subtitle_id: 'ass-2' });
  const menu = host.querySelector('button[aria-label^="清晰度"]') as HTMLButtonElement;
  await settle(() => menu.click());
  const original = [...host.querySelectorAll<HTMLButtonElement>(".quality-mode-list button")].find(button => button.querySelector("b")?.textContent?.startsWith("原画"))!;
  await settle(() => original.click());
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 30)); });
  expect(video.querySelector('track')).not.toBeNull();
});

it('shows a measured startup failure and retries auto at the same authoritative position', async () => {
  metadataUnavailable = false; compatibilityRequired = false; multiVariantAvailable = true; metadataRecipe = startupMeasurement;
  localStorage.setItem('ab-player-mode:test', 'auto');
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 300, duration: 1400, completed: false };
  const transport = globalThis.fetch, attempts: Array<Record<string, unknown>> = [];
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => {
    if (input.includes('/transcode/start')) {
      if (typeof init?.body !== 'string') throw new Error('Expected JSON start body');
      attempts.push(JSON.parse(init.body));
      return Promise.resolve(new Response(JSON.stringify({ error: 'measured start rejected' }), { status: 400, headers: { 'Content-Type': 'application/json' } }));
    }
    return transport(input, init);
  });
  const video = await recoverWithHls(true);
  expect(host.querySelector('.player-error')?.textContent).toContain('measured start rejected');
  expect(video.getAttribute('src')).toBeNull();
  expect(attempts).toHaveLength(1);
  await settle(() => host.querySelector<HTMLButtonElement>('.player-error button')!.click());
  expect(attempts).toHaveLength(2);
  expect(attempts[0]).toMatchObject({ profile_id: 'auto', start_time: 300 });
  expect(attempts[1]).toMatchObject({ profile_id: 'auto', start_time: 300 });
});

it('aborts departing measured startup and never attaches a canceled late reply', async () => {
  metadataUnavailable = false; compatibilityRequired = false; multiVariantAvailable = true; metadataRecipe = startupMeasurement;
  localStorage.setItem('ab-player-mode:test', 'auto');
  const transport = globalThis.fetch;
  let resolve!: (response: Response) => void, startSignal: AbortSignal | undefined, startBody: Record<string, unknown> | undefined;
  const pending = new Promise<Response>(done => { resolve = done; });
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => {
    if (input.includes('/transcode/start')) {
      if (typeof init?.body !== 'string') throw new Error('Expected JSON start body');
      startSignal = init.signal as AbortSignal; startBody = JSON.parse(init.body); return pending;
    }
    return transport(input, init);
  });
  const video = await recoverWithHls(true);
  expect(startSignal?.aborted).toBe(false);
  expect(startBody?.profile_id).toBe('auto');
  await settle(() => root.unmount());
  expect(startSignal?.aborted).toBe(true);
  await settle(() => resolve(new Response(JSON.stringify({ ok: true, key: 'b'.repeat(64), status: 'running', ready: true, playlist_url: '/api/transcode/hls/late/index.m3u8' }), { headers: { 'Content-Type': 'application/json' } })));
  expect(video.getAttribute('src')).toBeNull();
  expect(host.querySelector('video')).toBeNull();
  root = createRoot(host);
});

async function playedPauseFixture(native: boolean) {
  metadataUnavailable = false; compatibilityRequired = native; encodedUntil = 1400;
  startupSubtitles = [{ id: 'pause-chs', language: '简体中文', render_mode: 'track' }];
  const transport = globalThis.fetch, subtitleRequests: string[] = [], blobs = new Map<string, Blob>();
  let blobSerial = 0;
  vi.spyOn(URL, 'createObjectURL').mockImplementation(blob => { const url = `blob:pause-subtitle-${++blobSerial}`; blobs.set(url, blob as Blob); return url; });
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(url => { blobs.delete(url); });
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => {
    if (input.includes('/subtitles/vtt')) {
      subtitleRequests.push(input);
      return Promise.resolve(new Response('WEBVTT\n\n00:30.000 --> 00:35.000\n暂停续播字幕\n', { headers: { 'Content-Type': 'text/vtt' } }));
    }
    return transport(input, init);
  });
  localStorage.setItem('ab-player-mode:test', 'manual');
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(function(this: HTMLMediaElement) {
    Object.defineProperty(this, 'paused', { configurable: true, value: false });
    this.dispatchEvent(new Event('play')); return Promise.resolve();
  });
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(function(this: HTMLMediaElement) {
    Object.defineProperty(this, 'paused', { configurable: true, value: true });
    this.dispatchEvent(new Event('pause'));
  });
  const video = await recoverWithHls(true);
  Object.defineProperties(video, { duration: { configurable: true, value: 1400 }, readyState: { configurable: true, value: 3 } });
  await settle(() => { video.currentTime = 30; video.dispatchEvent(new Event('timeupdate')); });
  await settle(() => { video.currentTime = 30.04; video.dispatchEvent(new Event('timeupdate')); });
  expect(video.paused).toBe(false);
  return { video, subtitleRequests, blobs };
}
async function pauseResumeControl(control: 'space' | 'button') {
  await settle(() => {
    if (control === 'space') window.dispatchEvent(new KeyboardEvent('keydown', { code: 'Space', key: ' ', bubbles: true }));
    else host.querySelector<HTMLButtonElement>('button[aria-label="播放"],button[aria-label="暂停"]')!.click();
  });
}
it.each([
  { native: false, control: 'space' as const, ahead: 3, weak: false },
  { native: true, control: 'button' as const, ahead: 3, weak: false },
  { native: false, control: 'button' as const, ahead: .5, weak: true },
  { native: true, control: 'space' as const, ahead: .5, weak: true },
])('resumes an unchanged buffered paused source without a recovery refill: %j', async ({ native, control, ahead, weak }) => {
  const { video, subtitleRequests, blobs } = await playedPauseFixture(native);
  const subtitleUrl = video.querySelector('track')!.getAttribute('src')!;
  const subtitleRequestCount = subtitleRequests.length;
  const lastSubtitleRequest = new URL(subtitleRequests.at(-1)!, 'https://player.test');
  expect(lastSubtitleRequest.searchParams.get('source_start')).toBe('0.000');
  expect(lastSubtitleRequest.searchParams.get('subtitle')).toBe('pause-chs');
  expect(await blobs.get(subtitleUrl)!.text()).toContain('00:30.000 --> 00:35.000');
  const source = video.getAttribute('src'), starts = transcodeStarts.length;
  await pauseResumeControl(control); expect(video.paused).toBe(true);
  if (weak) saveNetworkHint(500);
  Object.defineProperty(video, 'buffered', { configurable: true, value: { length: 1, start: () => 0, end: () => 30.04 + ahead } });
  await pauseResumeControl(control);
  expect(video.paused).toBe(false);
  expect(host.querySelector('.room-sync-hud')).toBeNull();
  expect(video.currentTime).toBe(30.04); expect(video.getAttribute('src')).toBe(source);
  expect(transcodeStarts).toHaveLength(starts);
  await settle(() => video.dispatchEvent(new Event('canplay')));
  expect(video.paused).toBe(false); expect(host.querySelector('.room-sync-hud')).toBeNull();
  expect(video.querySelector('track')?.getAttribute('src')).toBe(subtitleUrl);
  expect(subtitleRequests).toHaveLength(subtitleRequestCount);
});


it('attaches and plays a finalized short transcode tail without polling for nonexistent media', async () => {
  metadataUnavailable = false; metadataDuration = 1420.44; sourceDuration = 1420.44;
  readyTranscodeStatus = 'ready'; readyStartTime = 1416; encodedUntil = 1419.92;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 1419.9, duration: 1420.44, completed: false };
  localStorage.setItem('ab-player-mode:test', 'manual');
  const play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  const video = await recoverWithHls(true);
  expect(video.getAttribute('src')).toContain('/api/transcode/hls/test/index.m3u8');
  Object.defineProperties(video, { duration: { configurable: true, value: 4.010543 },
    buffered: { configurable: true, value: { length: 1, start: () => 0, end: () => 4.010543 } } });
  await settle(() => { video.currentTime = 3.915543; video.dispatchEvent(new Event('seeked')); video.dispatchEvent(new Event('canplay')); });
  expect(play).toHaveBeenCalled();
  expect(host.querySelector('.buffer-notice')).toBeNull();
  expect(host.querySelector('[aria-label="播放进度"]')?.getAttribute('max')).toBe('1420.44');
});


it.each([1419.885382, 1420.5])('plays the final second from a saved position of %s with a two-second manifest discrepancy', async position => {
  metadataUnavailable = false; metadataDuration = 1421.88; sourceDuration = 1421.88;
  readyTranscodeStatus = 'ready'; readyStartTime = 1416; encodedUntil = 1419.92;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position, duration: 1421.88, completed: true };
  const play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  const video = await recoverWithHls(true);

  expect(transcodeStarts).toHaveLength(1);
  expect(transcodeStarts[0].start_time).toBe(position);
  expect(host.querySelector('.player-error')).toBeNull();
  expect(video.getAttribute('src')).toContain('/api/transcode/hls/test/index.m3u8');

  play.mockClear();
  Object.defineProperties(video, { duration: { configurable: true, value: 3.92 },
    buffered: { configurable: true, value: { length: 1, start: () => 0, end: () => 3.92 } } });
  await settle(() => video.dispatchEvent(new Event('loadedmetadata')));
  expect(video.currentTime).toBeCloseTo(2.92);
  await settle(() => video.dispatchEvent(new Event('canplay')));
  expect(play).toHaveBeenCalled();
  expect(host.querySelector('.buffer-notice')).toBeNull();
  expect(host.querySelector('[aria-label="播放进度"]')?.getAttribute('max')).toBe('1421.88');
});


function seedEpisodeEnd(next?: "playable" | "unavailable") {
  metadataUnavailable = false;
  const current = { episode: 21, file: 0, name: "本集", playable: true, status: "complete" };
  queryClient.setQueryData(["episode-media", "test", 77], { ok: true, items: next
    ? [current, { episode: 22, file: 1, name: "下一集测试标题", thumbnail: "/next-cover.jpg",
      playable: next === "playable", status: next === "playable" ? "complete" : "not_aired" }]
    : [current] });
}

it.each(["button", "timer", "seek", "drag"])("handles the next episode preview through %s", async action => {
  seedEpisodeEnd("playable");
  const video = await recoverWithHls(true);
  Object.defineProperty(video, "paused", { configurable: true, value: true });
  vi.useFakeTimers();
  try {
    await settle(() => video.dispatchEvent(new Event("ended")));
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    const preview = host.querySelector(".watch-episode-end")!;
    expect(preview.textContent).toContain("下一集测试标题");
    expect(preview.textContent).toContain("23:20");
    expect(preview.querySelector("img")?.getAttribute("src")).toBe("/next-cover.jpg");
    expect(preview.textContent).toContain("5 秒后");
    expect(transcodeStarts).toHaveLength(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(4_998); });
    expect(transcodeStarts).toHaveLength(1);
    if (action === "button") {
      await settle(() => preview.querySelector("button")!.click());
    } else if (action === "seek" || action === "drag") {
      await settle(() => {
        if (action === "seek") video.dispatchEvent(new Event("seeking"));
        else host.querySelector('[aria-label="播放进度"]')!.dispatchEvent(new Event("pointerdown", { bubbles: true }));
      });
      expect(host.querySelector(".watch-episode-end")).toBeNull();
    }
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    if (action === "seek" || action === "drag") expect(transcodeStarts).toHaveLength(1);
    else expect(transcodeStarts.filter(start => start.episode === 22 && start.file === 1)).toHaveLength(1);
  } finally { vi.useRealTimers(); }
});

it.each([
  [undefined, "已经是最后一集啦～"],
  ["unavailable", "下一集暂不可播放"],
] as const)("shows the appropriate end message with no playable next episode (%s)", async (next, message) => {
  seedEpisodeEnd(next);
  const video = await recoverWithHls(true);
  vi.useFakeTimers();
  try {
    await settle(() => video.dispatchEvent(new Event("ended")));
    const preview = host.querySelector(".watch-episode-end")!;
    expect(preview.textContent).toContain(message);
    if (!next) expect(preview.textContent).toContain("ヾ(●´∀｀●)");
    expect(preview.querySelector("button")).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(transcodeStarts).toHaveLength(1);
  } finally { vi.useRealTimers(); }
});


it('replaces a confirmed failed GPU preparation with one CPU source and the same authorized request', async () => {
  metadataUnavailable = false; failHardwareStart = true;
  startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 30, duration: 1400, completed: false };
  await recoverWithHls(true);
  expect(transcodeStarts).toHaveLength(2);
  expect(transcodeStarts[1]).toEqual({ ...transcodeStarts[0], software_decode: true });
  expect(transcodeStarts[1].start_time).toBe(30);
  expect(stoppedKeys).toContain('a'.repeat(64));
  expect(host.querySelector('.player-error')).toBeNull();
});

it('recovers an owned runtime GPU failure at the latest absolute position through the existing heartbeat', async () => {
  metadataUnavailable = false;
  const video = await recoverWithHls(true);
  Object.defineProperty(video, 'paused', { configurable: true, value: false });
  video.currentTime = 36.96;
  await settle(() => video.dispatchEvent(new Event('timeupdate')));
  video.currentTime = 37;
  await settle(() => video.dispatchEvent(new Event('timeupdate')));
  failHardwareHeartbeat = true;
  await settle(() => document.dispatchEvent(new Event('visibilitychange')));
  await settle(() => video.dispatchEvent(new Event('loadedmetadata')));
  expect(transcodeStarts).toHaveLength(2);
  expect(transcodeStarts[1]).toMatchObject({ start_time: 37, software_decode: true });
  expect(transcodeStarts[1].client_id).toBe(transcodeStarts[0].client_id);
  expect(stoppedKeys).toContain('a'.repeat(64));
});


it('does not restart a failed hardware source after the user pauses before the heartbeat returns', async () => {
  const { video } = await playedPauseFixture(true);
  const transport = globalThis.fetch;
  let resolve!: (response: Response) => void;
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => input.includes('/transcode/heartbeat')
    ? new Promise<Response>(done => { resolve = done; }) : transport(input, init));
  await settle(() => document.dispatchEvent(new Event('visibilitychange')));
  await pauseResumeControl('space');
  expect(video.paused).toBe(true);
  await settle(() => resolve(new Response(JSON.stringify({ ok: true, key: 'a'.repeat(64), status: 'failed', ready: false, hardware_recovery: 'software' }), { headers: { 'Content-Type': 'application/json' } })));
  expect(transcodeStarts).toHaveLength(1);
  expect(host.querySelector('.player-error')).toBeNull();
});

it('aborts a pending CPU recovery on pause without showing a stale error or restarting playback', async () => {
  const { video } = await playedPauseFixture(true);
  const transport = globalThis.fetch;
  let signal: AbortSignal | undefined;
  let starts = 0, retired = false;
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => {
    if (input.includes('/transcode/start')) { starts++; signal = init?.signal ?? undefined; return new Promise<Response>(() => {}); }
    if (retired && input.includes('/transcode/status')) return Promise.resolve(new Response(JSON.stringify({ ok: true, key: 'a'.repeat(64), status: 'missing', ready: false }), { headers: { 'Content-Type': 'application/json' } }));
    return transport(input, init);
  });
  failHardwareHeartbeat = true;
  await settle(() => document.dispatchEvent(new Event('visibilitychange')));
  expect(signal).toBeDefined(); expect(signal?.aborted).toBe(false);
  await pauseResumeControl('space');
  expect(signal?.aborted).toBe(true);
  expect(video.paused).toBe(true);
  expect(host.querySelector('.player-error')).toBeNull();
  retired = true; failHardwareHeartbeat = false;
  await settle(() => document.dispatchEvent(new Event('visibilitychange')));
  expect(starts).toBe(1);
});

it('does not revive a completed video from a late hardware failure heartbeat', async () => {
  const { video } = await playedPauseFixture(true);
  Object.defineProperty(video, 'ended', { configurable: true, value: true });
  failHardwareHeartbeat = true;
  await settle(() => document.dispatchEvent(new Event('visibilitychange')));
  expect(transcodeStarts).toHaveLength(1);
});

it('does not start CPU fallback when Space pauses the first pending GPU preparation', async () => {
  metadataUnavailable = false;
  const transport = globalThis.fetch;
  let resolve!: (response: Response) => void;
  let starts = 0;
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => {
    if (input.includes('/transcode/start')) {
      starts++;
      if (starts === 1) return new Promise<Response>(done => { resolve = done; });
    }
    return transport(input, init);
  });
  await recoverWithHls(true);
  expect(starts).toBe(1);
  await pauseResumeControl('space');
  await settle(() => resolve(new Response(JSON.stringify({ ok: true, key: 'a'.repeat(64), status: 'failed', ready: false, hardware_recovery: 'software' }), { headers: { 'Content-Type': 'application/json' } })));
  expect(starts).toBe(1);
  expect(host.querySelector('.player-error')).toBeNull();
  expect(stoppedKeys).toContain('a'.repeat(64));
});

it('retains legal CPU fallback for initial preparation without an autoplay request', async () => {
  metadataUnavailable = false; failHardwareStart = true;
  const video = await recoverWithHls(false);
  expect(transcodeStarts).toHaveLength(2);
  expect(transcodeStarts[1].software_decode).toBe(true);
  expect(video.paused).toBe(true);
  expect(host.querySelector('.player-error')).toBeNull();
});

it.each([false, true])('reconciles a canceled start arriving after replacement (same key=%s)', async sameKey => {
  metadataUnavailable = false;
  const transport = globalThis.fetch;
  let finish!: (response: Response) => void;
  let starts = 0;
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => {
    if (input.includes('/transcode/start') && ++starts === 1) return new Promise<Response>(resolve => { finish = resolve; });
    return transport(input, init);
  });
  await recoverWithHls(true);
  await settle(() => navigateFixture('/watch?bangumi_id=77&episode=22&file=0&autoplay=1'));
  expect(starts).toBe(2);
  const lateKey = (sameKey ? 'a' : 'c').repeat(64);
  await settle(() => finish(new Response(JSON.stringify({ ok: true, key: lateKey, status: 'running', ready: true }), { headers: { 'Content-Type': 'application/json' } })));
  expect(stoppedKeys.includes(lateKey)).toBe(!sameKey);
  expect(host.querySelector('.player-error')).toBeNull();
});

it('releases a canceled start response arriving after leaving the player', async () => {
  metadataUnavailable = false;
  const transport = globalThis.fetch;
  let finish!: (response: Response) => void;
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => input.includes('/transcode/start')
    ? new Promise<Response>(resolve => { finish = resolve; }) : transport(input, init));
  await recoverWithHls(true);
  await settle(() => root.unmount());
  await settle(() => finish(new Response(JSON.stringify({ ok: true, key: 'c'.repeat(64), status: 'running', ready: true }), { headers: { 'Content-Type': 'application/json' } })));
  expect(stoppedKeys).toContain('c'.repeat(64));
});

it('does not publish a previous episode subtitle refresh into the new episode', async () => {
  metadataUnavailable = false;
  const transport = globalThis.fetch;
  let requests = 0, finish!: (response: Response) => void;
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => {
    if (input.includes('/api/subtitles?') && input.includes('episode=21')) {
      requests++;
      if (requests === 1) return Promise.resolve(new Response(JSON.stringify({ error: 'fixture catalog error' }), { status: 500, headers: { 'Content-Type': 'application/json' } }));
      return new Promise<Response>(resolve => { finish = resolve; });
    }
    return transport(input, init);
  });
  await recoverWithHls();
  await settle(() => host.querySelector<HTMLButtonElement>('[aria-label="字幕"]')!.click());
  await settle(() => host.querySelector<HTMLButtonElement>('.subtitle-menu-content .menu-error button')!.click());
  expect(requests).toBe(2);
  startupSubtitles = [{ id: 'new-source', language: 'NEW episode', render_mode: 'track' }];
  await settle(() => navigateFixture('/watch?bangumi_id=77&episode=22&file=0&autoplay=1'));
  await settle(() => finish(new Response(JSON.stringify({ subtitles: [{ id: 'old-source', language: 'OLD episode' }] }), { headers: { 'Content-Type': 'application/json' } })));
  await settle(() => host.querySelector<HTMLButtonElement>('[aria-label="字幕"]')!.click());
  expect(host.querySelector('.subtitle-menu-content')?.textContent).toContain('NEW episode');
  expect(host.querySelector('.subtitle-menu-content')?.textContent).not.toContain('OLD episode');
});

it.each(['click', 'right-hold'])('retires pending %s input when changing episode', async action => {
  metadataUnavailable = false;
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: !query.includes('max-width'), media: query, addEventListener() {}, removeEventListener() {} }));
  const video = await recoverWithHls(false);
  vi.useFakeTimers();
  try {
    await settle(() => {
      if (action === 'click') video.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      else window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
    });
    await settle(() => navigateFixture('/watch?bangumi_id=77&episode=22&file=0'));
    await act(async () => { await vi.advanceTimersByTimeAsync(600); });
    expect(video.playbackRate).toBe(1);
    expect(host.querySelector('.player-gesture-hud')?.textContent ?? '').not.toContain('快进');
    expect(host.querySelector<HTMLButtonElement>('.modern-controls [aria-label="播放"]')).not.toBeNull();
  } finally { vi.useRealTimers(); }
});

it('keeps one mobile hold owner when a second pointer touches the player', async () => {
  metadataUnavailable = false;
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: query.includes('max-width'), media: query, addEventListener() {}, removeEventListener() {} }));
  const video = await recoverWithHls(false);
  // 转码/HLS 播放在生产中经 MSE 附加, 视频源是 blob: URL; 快进走 playbackRate。
  Object.defineProperty(video, 'currentSrc', { value: 'blob:https://host/hls', configurable: true });
  vi.useFakeTimers();
  try {
    const theater = host.querySelector('.watch-theater')!;
    await settle(() => theater.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerType: 'touch', pointerId: 1 })));
    await act(async () => { await vi.advanceTimersByTimeAsync(530); });
    expect(video.playbackRate).toBe(2);
    await settle(() => theater.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerType: 'touch', pointerId: 2 })));
    await settle(() => theater.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerType: 'touch', pointerId: 1 })));
    expect(video.playbackRate).toBe(1);
  } finally { vi.useRealTimers(); }
});

it('does not enter soft fullscreen after a native request fails on a retired page', async () => {
  metadataUnavailable = false;
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  Object.defineProperty(document, 'fullscreenEnabled', { configurable: true, value: true });
  await recoverWithHls();
  let reject!: (reason: Error) => void;
  const theater = host.querySelector<HTMLElement>('.watch-theater')!;
  theater.requestFullscreen = () => new Promise<void>((_resolve, fail) => { reject = fail; });
  await settle(() => host.querySelector<HTMLButtonElement>('[aria-label="全屏"]')!.click());
  await settle(() => root.unmount());
  await settle(() => reject(new Error('fixture request rejected')));
  expect(document.documentElement.classList.contains('player-soft-fullscreen')).toBe(false);
  Reflect.deleteProperty(document, 'fullscreenEnabled');
});

it.each([false, true])('keeps the refreshed primary subtitle or explicit off when metadata arrives later (off=%s)', async explicitOff => {
  metadataUnavailable = false; compatibilityRequired = false;
  const transport = globalThis.fetch;
  let finishMeta!: () => void, catalogCalls = 0;
  const old = { id: 'old-supplemental', language: '简体', name: 'Signs and Songs', role: 'supplemental', render_mode: 'burn' };
  const fresh = { id: 'new-primary', language: '简体', name: 'Primary', role: 'primary', render_mode: 'track' };
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => {
    if (input.includes('video/meta')) return new Promise<Response>(resolve => { finishMeta = () => { void transport(input, init).then(resolve); }; });
    if (input.includes('/api/subtitles?')) return Promise.resolve(new Response(JSON.stringify({ subtitles: ++catalogCalls === 1 ? [old] : [old, fresh] }), { headers: { 'Content-Type': 'application/json' } }));
    return transport(input, init);
  });
  let upload!: { onload: (() => void) | null };
  vi.stubGlobal('XMLHttpRequest', class { status = 200; onload: (() => void) | null = null; open() {} send() { upload = { onload: this.onload }; } abort() {} });
  await settle(() => root.render(createElement(QueryClientProvider, { client: queryClient }, createElement(MemoryRouter, { initialEntries: ['/watch?bangumi_id=77&episode=21&file=0'] }, createElement(WatchPage, { user: { id: 'test', username: 'test', role: 'user', enabled: true, is_admin: false, permissions: ['monitor.view', 'subtitle.upload'] }, preferences: {}, onPreferences() {} })))));
  const input = host.querySelector<HTMLInputElement>('.subtitle-menu-content input[type=file]')!;
  Object.defineProperty(input, 'files', { configurable: true, value: [new File(['sub'], 'primary.srt')] });
  await settle(() => input.dispatchEvent(new Event('change', { bubbles: true })));
  await settle(() => upload.onload!());
  expect(host.querySelector('.subtitle-menu-content')?.textContent).toContain('Primary');
  expect(host.querySelector('.subtitle-menu-content')?.textContent).not.toContain('Signs and Songs');
  if (explicitOff) await settle(() => host.querySelector<HTMLButtonElement>('.subtitle-menu-content > button')!.click());
  await settle(() => finishMeta());
  expect(transcodeStarts.some(body => body.subtitle_id === old.id)).toBe(false);
  if (explicitOff) await settle(() => host.querySelector<HTMLButtonElement>('[aria-label="字幕"]')!.click());
  const menu = host.querySelector('.subtitle-menu-content')!;
  expect(menu.querySelector('.selected')?.textContent).toContain(explicitOff ? '关闭字幕' : 'Primary');
});

it.each([false, true])('defers a late lease until a pending replacement publishes its key (same=%s)', async sameKey => {
  metadataUnavailable = false;
  const transport = globalThis.fetch;
  const pending: Array<(value: Response) => void> = [];
  vi.stubGlobal('fetch', (input: string, init?: RequestInit) => input.includes('/transcode/start')
    ? new Promise<Response>(resolve => { pending.push(resolve); }) : transport(input, init));
  await recoverWithHls();
  await settle(() => navigateFixture('/watch?bangumi_id=77&episode=22&file=0'));
  expect(pending).toHaveLength(2);
  const response = (key: string) => new Response(JSON.stringify({ ok: true, key, status: 'running', ready: true,
    playlist_url: '/api/transcode/hls/test/index.m3u8', source: { start_time: 0, duration: 1400 }, transcoded_until: 60 }), { headers: { 'Content-Type': 'application/json' } });
  await settle(() => pending[0](response('c'.repeat(64))));
  expect(stoppedKeys).not.toContain('c'.repeat(64));
  await settle(() => pending[1](response((sameKey ? 'c' : 'a').repeat(64))));
  expect(stoppedKeys.includes('c'.repeat(64))).toBe(!sameKey);
  expect(host.querySelector('.player-error')).toBeNull();
});


it.each([[2160, 1080], [1072, 720], [720, 480], [576, 576]])(
  'requests an automatic master for compatible source-height playback %i/%i', async (native, low) => {
    metadataUnavailable = false; compatibilityRequired = false; multiVariantAvailable = true;
    sourceAutoHeights = [native, low]; metadataRecipe = { status: 'unmeasured' };
    startupProgress = { bangumi_id: 77, episode: 21, file: 0, position: 300, duration: 1400, completed: false };
    readyStartTime = 288; encodedUntil = 1400;
    localStorage.setItem('ab-player-mode:test', 'auto');
    const video = await recoverWithHls(true);
    expect(transcodeStarts).toHaveLength(1);
    expect(transcodeStarts[0]).toMatchObject({ profile_id: 'auto', start_time: 300, subtitle_id: null });
    expect(video.getAttribute('src')).toContain('/api/transcode/hls/');
    const menu = host.querySelector<HTMLButtonElement>('[aria-label^="清晰度"]')!;
    await settle(() => menu.click());
    const note = qualityMenuNote();
    expect(note).toContain(native === low ? `${native}P · 仅调码率` : `${low}P / ${native}P`);
  },
);

it("switches direct playback to the selected audio at the current position and retains it when changing quality", async () => {
  metadataUnavailable = false;
  compatibilityRequired = false;
  originalStreams = true;
  audioTracks = [
    { stream_index: 1, codec: "aac", language: "jpn", title: "", default: true },
    { stream_index: 3, codec: "aac", language: "eng", title: "Commentary", default: false },
  ];
  const video = await recoverWithHls(true);
  expect(transcodeStarts).toHaveLength(0);
  video.currentTime = 30;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  await settle(() => host.querySelector<HTMLButtonElement>('button[aria-label="音轨"]')!.click());
  const commentary = Array.from(host.querySelectorAll<HTMLButtonElement>('[role="menu"] button'))
    .find(button => button.textContent?.includes("Commentary"));
  expect(commentary).toBeTruthy();
  await settle(() => commentary!.click());
  expect(transcodeStarts.at(-1)).toMatchObject({ audio_stream: 3, start_time: 30 });
  await openQualityMenu();
  await settle(() => tierButton("720P").click());
  expect(transcodeStarts.at(-1)).toMatchObject({ audio_stream: 3, profile_id: "p720" });
});

it("rebinds the selected commentary to the new file stream index without carrying it to a different episode", async () => {
  metadataUnavailable = false;
  compatibilityRequired = false;
  audioTracks = [
    { stream_index: 1, codec: "aac", language: "jpn", title: "", default: true },
    { stream_index: 3, codec: "aac", language: "eng", title: "Commentary", default: false },
  ];
  alternateAudioTracks = [
    { stream_index: 3, codec: "aac", language: "jpn", title: "", default: true },
    { stream_index: 5, codec: "aac", language: "en", title: "Commentary", default: false },
  ];
  await recoverWithHls(true);
  await settle(() => host.querySelector<HTMLButtonElement>('button[aria-label="音轨"]')!.click());
  const commentary = Array.from(host.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]'))
    .find(button => button.textContent?.includes("Commentary"));
  await settle(() => commentary!.click());
  expect(transcodeStarts.at(-1)).toMatchObject({ audio_stream: 3, file: 0 });

  await settle(() => navigateFixture("/watch?bangumi_id=77&episode=21&file=1"));
  expect(transcodeStarts.at(-1)).toMatchObject({ audio_stream: 5, file: 1 });

  const count = transcodeStarts.length;
  await settle(() => navigateFixture("/watch?bangumi_id=77&episode=22&file=0"));
  expect(transcodeStarts).toHaveLength(count);
  expect(host.querySelector('[role="menuitemradio"][aria-checked="true"]')?.textContent).toContain("默认音轨");
});

it("preserves live playback position, passes replace_keys, and ignores target source stale progress when switching sources", async () => {
  metadataUnavailable = false;
  compatibilityRequired = true;
  metaFiles = [
    { index: 0, source_id: "src-tv", source_label: "订阅源", name: "Show - 21 [TV].mkv", size: 600_000_000 },
    { index: 1, source_id: "src-bd", source_label: "本地目录", name: "Show - 21 [BD].mkv", size: 900_000_000 },
  ];
  const video = await recoverWithHls(true);
  expect(transcodeStarts).toHaveLength(1);
  // Advance source 0 to 12:00 (720s)
  video.currentTime = 720;
  await settle(() => video.dispatchEvent(new Event("timeupdate")));
  // Target source 1 has stale older server progress (10s) which MUST NOT overwrite 720s!
  startupProgress = { bangumi_id: 77, episode: 21, file: 1, position: 10, duration: 1400, completed: false };

  await settle(() => host.querySelector<HTMLButtonElement>('button[aria-label="播放来源"]')!.click());
  const bdSource = Array.from(host.querySelectorAll<HTMLButtonElement>('[role="menu"] button'))
    .find(button => button.textContent?.includes("Show - 21 [BD].mkv"));
  expect(bdSource).toBeTruthy();
  await settle(() => bdSource!.click());

  expect(transcodeStarts).toHaveLength(2);
  expect(transcodeStarts[1]).toMatchObject({
    file: 1,
    start_time: 720,
    replace_keys: ["a".repeat(64)],
  });
  // Persisted progress for target file=1 too so an immediate refresh keeps 720s
  expect(writes.some(w => w.file === 1 && w.position === 720)).toBe(true);
});
