// @vitest-environment happy-dom
import { act } from "react";
import Hls from "hls.js";
import { connectAdaptiveHls } from "./connectAdaptiveHls";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { clearNetworkHint, readNetworkHint, saveNetworkHint } from "../../lib/networkHint";
import { ladderForSource } from "../../lib/playbackPolicy";
import { useWatchAdaptiveQuality, type AutoQualitySnapshot } from "./useWatchAdaptiveQuality";
import type { MeasuredAbrSummary } from "./measuredAbrTrace";

let root: Root;
let host: HTMLDivElement;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers(); vi.setSystemTime(100); clearNetworkHint();
  vi.spyOn(performance, "timeOrigin", "get").mockReturnValue(0);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => { root.unmount(); await Promise.resolve(); }); host.remove(); vi.useRealTimers(); vi.restoreAllMocks(); });

function snapshot(): AutoQualitySnapshot {
  return { mode: "auto", sourceHeight: 1080, sourceHasPlayed: true, sourceStartedAt: 0,
    loading: false, polling: false, intent: true, terminal: false, cooldownUntil: 0,
    profileId: "p1080", ladder: ladderForSource(1080), stalls: 2, manualHeight: null,
    video: { currentSrc: "media-A", src: "media-A", currentTime: 10, playbackRate: 1,
      paused: false, seeking: false, ended: false, videoHeight: 1080,
      buffered: { length: 1, start: () => 0, end: () => 10.5 } }, hls: null };
}

async function mount(state: AutoQualitySnapshot, media: HTMLVideoElement | null = null,
  trace?: (summary: MeasuredAbrSummary) => void) {
  const changed: string[] = [];
  let controls: ReturnType<typeof useWatchAdaptiveQuality>[0];
  let rendition: ReturnType<typeof useWatchAdaptiveQuality>[1];
  let networkLimited: boolean | undefined;
  function Harness() {
    [controls, rendition, networkLimited] = useWatchAdaptiveQuality(state.mode, { read: () => state,
      changeProfile: (id) => { changed.push(id); state.cooldownUntil = Date.now() + 30000; },
      coolUntil: (at) => { state.cooldownUntil = at; },
      clearStalls: () => { state.stalls = 0; }, record: () => {}, trace }, media);
    return null;
  }
  await act(async () => { root.render(<Harness />); await Promise.resolve(); });
  return { changed, controls: controls!, current: () => ({ currentRendition: rendition!, networkLimited, controls: controls! }) };
}

it("recovers an established rebuffering stream while retaining the HD floor", async () => {
  const state = snapshot(); state.loading = true;
  const { changed, controls } = await mount(state);
  controls.evaluate();
  expect(changed).toEqual(["p720"]);
  controls.evaluate();
  expect(changed).toEqual(["p720"]);
});

it("records the first request during Chromium's native initial PTS alignment but not a real seek", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  state.sourceHasPlayed = false;
  state.video = { ...state.video, seeking: true, currentTime: 0.1 };
  const summaries: MeasuredAbrSummary[] = [];
  const { controls } = await mount(state, null, summary => summaries.push(summary));
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  controls.fragmentLoading(hls, proofAt(1, 1));
  expect(summaries.at(-1)?.lastDecision?.requests.map(row => row.fragSn)).toEqual([1]);
  state.sourceHasPlayed = true;
  state.video = { ...state.video, currentTime: 5 };
  controls.fragmentLoading(hls, proofAt(1, 2));
  expect(summaries.at(-1)?.lastDecision?.requests.map(row => row.fragSn)).toEqual([1]);
});

it("does not hijack startup, seeks, terminal errors, user pause or manual quality", async () => {
  const state = snapshot();
  const { changed, controls } = await mount(state);
  for (const patch of [{ sourceHasPlayed: false, loading: true }, { polling: true }, { intent: false },
    { terminal: true }, { mode: "manual" as const }]) {
    Object.assign(state, snapshot(), patch); controls.evaluate();
  }
  Object.assign(state, snapshot()); state.video = { ...state.video, seeking: true }; controls.evaluate();
  expect(changed).toEqual([]);
});

it("a manual pause stays paused and interval work ends on unmount", async () => {
  const state = snapshot(); state.intent = false;
  const { changed } = await mount(state);
  await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
  expect(changed).toEqual([]);
  await act(async () => { root.unmount(); await Promise.resolve(); });
  state.intent = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
  expect(changed).toEqual([]);
  root = createRoot(host);
});

it("a native seek clears the previous position's stall evidence", async () => {
  const state = snapshot(), media = document.createElement("video");
  const { changed, controls } = await mount(state, media);
  media.dispatchEvent(new Event("seeking"));
  controls.evaluate();
  expect(changed).toEqual([]);
});

it("does not rebuild a known fixed1080 media playlist just because it has no master RESOLUTION", async () => {
  const state = snapshot();
  const hls = { levels: [{}], currentLevel: -1, nextAutoLevel: 0, startLevel: -1,
    autoLevelEnabled: true, autoLevelCapping: -1, config: { minAutoBitrate: 0 } };
  state.hls = hls;
  const { controls, changed } = await mount(state);
  controls.configure(hls);
  expect(changed).toEqual([]);
  expect(hls.currentLevel).toBe(-1);
});

it("uses the attaching profile before publication and never inherits a stale active profile", async () => {
  const state = snapshot(); state.profileId = null; state.polling = true;
  const hls = { levels: [{}], currentLevel: -1, nextAutoLevel: 0, startLevel: -1,
    autoLevelEnabled: true, autoLevelCapping: -1, config: { minAutoBitrate: 0 } };
  state.hls = hls;
  const { controls, changed } = await mount(state);
  controls.configure(hls, { profileId: "p1080" });
  expect(changed).toEqual([]);
  expect(state.profileId).toBeNull();
  state.profileId = "p1080";
  controls.configure(hls, { profileId: null });
  expect(changed).toEqual(["p720"]);
  state.hls = { ...hls };
  controls.configure(hls, { profileId: "p360" });
  expect(changed).toEqual(["p720"]);
});

it("releases a pressure cap only within the automatic HD ceiling", async () => {
  const state = snapshot(); state.stalls = 0; state.profileId = "auto";
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 40 } };
  const hls = { levels: [{ height: 720, bitrate: 1_500_000 }, { height: 1080, bitrate: 3_000_000 },
    { height: 2160, bitrate: 15_000_000 }], currentLevel: 0, nextAutoLevel: 0,
    startLevel: -1, autoLevelEnabled: true, autoLevelCapping: 0, config: { minAutoBitrate: 0 } };
  state.hls = hls;
  const { controls } = await mount(state);
  vi.setSystemTime(10000);
  vi.spyOn(performance, "getEntriesByName").mockImplementation((name) => [{ name, entryType: "resource",
    startTime: 100, responseStart: Date.now() - 100, responseEnd: Date.now(), transferSize: 1_000_300, encodedBodySize: 1_000_000 }] as PerformanceResourceTiming[]);
  for (const sn of [1, 2]) controls.fragmentBuffered(hls, {
    frag: { sn, level: 0, cc: 0, duration: 2, type: "main", url: `https://media.example/${sn}.ts` },
    stats: { loaded: 1_000_000, loading: { start: 100, first: Date.now() - 100, end: Date.now() } },
  });
  expect(hls.autoLevelCapping).toBe(1);
});

const measured = {
  status: "measured", recipe_id: "f".repeat(64), metric: "xpsnr-luma-7.1.5",
  comparison: "sampled-content", render_basis: "source", budget_basis: "delivered-kbps",
  source_height: 1080, coverage: [[0, 3]], renditions: [
    { id: "low", height: 1080, measured_kbps: 1200, quality: 38, playlist: "stream_low.m3u8" },
    { id: "high", height: 720, measured_kbps: 2400, quality: 44, playlist: "stream_high.m3u8" }],
};
const ladderMeasured = { ...measured, renditions: [
  { id: "low", height: 720, measured_kbps: 1000, quality: 30, playlist: "stream_low.m3u8" },
  { id: "mid", height: 720, measured_kbps: 2000, quality: 40, playlist: "stream_mid.m3u8" },
  { id: "high", height: 1080, measured_kbps: 4000, quality: 50, playlist: "stream_high.m3u8" }] };
function ladderHls() {
  return { levels: [{ height: 1080, uri: "stream_high.m3u8", bitrate: 4_000_000 },
    { height: 720, uri: "stream_low.m3u8", bitrate: 1_000_000 },
    { height: 720, uri: "stream_mid.m3u8", bitrate: 2_000_000 }],
    currentLevel: 1, nextAutoLevel: -1, startLevel: -1, autoLevelEnabled: true,
    autoLevelCapping: -1, config: { minAutoBitrate: 0 } };
}
const manifestUrl = "http://localhost:3000/hls/index.m3u8";
function measuredHls() {
  return { levels: [{ height: 720, uri: "stream_high.m3u8", bitrate: 2_400_000 },
    { height: 1080, uri: "stream_low.m3u8", bitrate: 1_200_000 }],
    currentLevel: 1, nextAutoLevel: -1, startLevel: -1, autoLevelEnabled: true,
    autoLevelCapping: -1, config: { minAutoBitrate: 0 } };
}
function networkProof(sn: number, payloadMs = 1000) {
  // The attachment starts at100ms; completed fixtures arrive after real load time.
  if (Date.now() < 10000) vi.setSystemTime(10000);
  return { frag: { sn, level: 0, cc: 0, duration: 2, type: "main", url: `https://media.example/${sn}.ts` },
    stats: { loaded: 1_000_000, loading: { start: 100, first: Date.now() - payloadMs, end: Date.now() } } };
}
function realResourceProof(payloadMs = 1000, bytes = 1_000_000) {
  vi.spyOn(performance, "getEntriesByName").mockImplementation((name) => [{ name, entryType: "resource",
    startTime: 100, responseStart: Date.now() - payloadMs, responseEnd: Date.now(), transferSize: bytes + 300, encodedBodySize: bytes }] as PerformanceResourceTiming[]);
}

it("starts at measured delivery cost and changes quality on one existing HLS instance without a rebuild", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 40 } };
  const { controls, changed } = await mount(state); realResourceProof();
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  expect(hls.startLevel).toBe(1); //1080 costs less; the better measured point is720.
  controls.fragmentLoaded(hls, networkProof(1));
  vi.setSystemTime(16000); controls.fragmentLoaded(hls, networkProof(2));
  expect(hls.nextAutoLevel).toBe(0);
  hls.nextAutoLevel = -1; //hls.js consumes its public one-fragment force.
  controls.fragmentLoaded(hls, networkProof(3));
  expect(hls.nextAutoLevel).toBe(0);
  expect(changed).toEqual([]); expect(state.hls).toBe(hls);
  expect(hls.currentLevel).toBe(1); expect(hls.autoLevelEnabled).toBe(true);
});

it("labels measured bitrate only after the main playing fragment and decoder agree", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls;
  const owner = await mount(state);
  owner.controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  act(() => { owner.controls.levelSwitched(hls, 0); });
  expect(owner.current().currentRendition).toBeNull();
  act(() => { owner.controls.fragmentChanged(hls, 1); });
  expect(owner.current().currentRendition?.id).toBe("low");
  expect(owner.current().controls).toBe(owner.controls);
  act(() => { owner.controls.fragmentChanged(hls, 0); });
  expect(owner.current().currentRendition).toBeNull();
  state.video = { ...state.video, videoHeight: 720 };
  act(() => { owner.controls.fragmentChanged(hls, 0); });
  expect(owner.current().currentRendition?.measured_kbps).toBe(2400);
  act(() => { owner.controls.detach(hls); });
  expect(owner.current().currentRendition).toBeNull();
});

it("drops old measured owners and honors manual selection and pause", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls;
  const { controls, changed } = await mount(state); realResourceProof();
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  hls.nextAutoLevel = -1; state.mode = "manual";
  controls.fragmentLoaded(hls, networkProof(1)); expect(hls.nextAutoLevel).toBe(-1);
  state.mode = "auto"; state.intent = false;
  controls.fragmentLoaded(hls, networkProof(2)); expect(hls.nextAutoLevel).toBe(1);
  hls.nextAutoLevel = -1;
  state.intent = true; state.hls = measuredHls();
  controls.fragmentLoaded(hls, networkProof(3)); expect(hls.nextAutoLevel).toBe(-1);
  expect(changed).toEqual([]);
});

it("does not freshen an old fast budget when a real completed fragment took21s", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.stalls = 0;
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 40 } };
  const { controls } = await mount(state); realResourceProof();
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  controls.fragmentLoaded(hls, networkProof(1));
  vi.setSystemTime(16000); controls.fragmentLoaded(hls, networkProof(2));
  expect(hls.nextAutoLevel).toBe(0);
  vi.setSystemTime(37000); state.stalls = 2; realResourceProof(21000);
  controls.fragmentLoaded(hls, networkProof(3, 21000));
  expect(hls.nextAutoLevel).toBe(1);
});

it.each([0, 720])("accepts authoritative source recipe with unknown metadata and decoder height%s", async (height) => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.sourceHeight = 0;
  state.video = { ...state.video, videoHeight: height };
  const { controls } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  expect(hls.startLevel).toBe(1);
});

it("releases a 720 cap when throughput sustains 1080 even if the ladder tops above 1080", async () => {
  const state = snapshot(); state.stalls = 0; state.profileId = "auto";
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 40 } };
  const hls = { levels: [{ height: 720, bitrate: 1_500_000 }, { height: 1080, bitrate: 3_000_000 },
    { height: 2160, bitrate: 15_000_000 }], currentLevel: 0, nextAutoLevel: 0,
    startLevel: -1, autoLevelEnabled: true, autoLevelCapping: 0, config: { minAutoBitrate: 0 } };
  state.hls = hls;
  const { controls } = await mount(state);
  vi.setSystemTime(10000);
  // 300kB / 0.4s ≈ 6 Mbps: 足以稳定 1080(3Mbps), 不足以稳定 2160(15Mbps)。
  vi.spyOn(performance, "getEntriesByName").mockImplementation((name) => [{ name, entryType: "resource",
    startTime: 100, responseStart: Date.now() - 400, responseEnd: Date.now(), transferSize: 300_100, encodedBodySize: 300_000 }] as PerformanceResourceTiming[]);
  for (const sn of [1, 2]) controls.fragmentBuffered(hls, {
    frag: { sn, level: 0, cc: 0, duration: 2, type: "main", url: `https://media.example/r${sn}.ts` },
    stats: { loaded: 300_000, loading: { start: 100, first: Date.now() - 400, end: Date.now() } },
  });
  expect(hls.autoLevelCapping).toBe(1);
});

it("persists the completed slow payload for the next startup instead of the old fast hint", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.stalls = 0;
  const { controls } = await mount(state); realResourceProof();
  controls.fragmentBuffered(hls, networkProof(1));
  expect(readNetworkHint()).toBe(8000);
  vi.setSystemTime(40000); realResourceProof(21000);
  controls.fragmentBuffered(hls, networkProof(2, 21000));
  expect(readNetworkHint()).toBe(381);
  controls.fragmentBuffered(hls, { ...networkProof(3),
    stats: { loaded: 1_000_000, aborted: true, loading: { start: 100, first: 200, end: 22200 } } });
  expect(readNetworkHint()).toBe(381);
});


it("does not persist a stale response delivered to the callback after a long task", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.stalls = 0;
  const { controls } = await mount(state);
  vi.setSystemTime(40000); saveNetworkHint(4321);
  vi.spyOn(performance, "getEntriesByName").mockImplementation((name) => [{ name, entryType: "resource",
    startTime: 100, responseStart: 19000, responseEnd: 20000,
    transferSize: 1_000_300, encodedBodySize: 1_000_000 }] as PerformanceResourceTiming[]);
  controls.fragmentBuffered(hls, networkProof(1));
  expect(controls.throughputKbps()).toBeNull();
  expect(readNetworkHint()).toBe(4321);
});


it("counts one response once across loaded and buffered callbacks", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.stalls = 0;
  const { controls } = await mount(state); realResourceProof();
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  const proof = networkProof(1);
  controls.fragmentLoaded(hls, proof);
  expect(controls.throughputKbps()).toBe(8000);
  realResourceProof(8000);
  controls.fragmentBuffered(hls, proof);
  expect(controls.throughputKbps()).toBe(8000);
});


it("promotes actual R-D quality on short uncached LAN payloads, then downshifts and recovers on real delivery", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 40 } };
  const { controls, changed } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  function deliver(sn: number, ms: number) {
    realResourceProof(ms, 8272);
    const data = networkProof(sn, ms); data.stats.loaded = 8272;
    controls.fragmentLoaded(hls, data);
  }
  deliver(1, 2);
  vi.setSystemTime(16000); deliver(2, 2);
  expect(hls.nextAutoLevel).toBe(0); // Better measured720, not cheaper1080.
  state.stalls = 2; vi.setSystemTime(17000); deliver(3, 40); //1654kbps, fits only low point.
  expect(hls.nextAutoLevel).toBe(1);
  state.stalls = 0; vi.setSystemTime(18000); deliver(4, 2);
  vi.setSystemTime(24000); deliver(5, 2);
  // A downgrade leaves startup for recovering: no 2s single-sample bounce.
  expect(hls.nextAutoLevel).toBe(1);
  vi.setSystemTime(33000); deliver(6, 2);
  expect(hls.nextAutoLevel).toBe(0); // Two proofs plus the15s steady dwell.
  vi.setSystemTime(39000); deliver(7, 2);
  expect(hls.nextAutoLevel).toBe(0);
  expect(changed).toEqual([]); expect(state.hls).toBe(hls);
});

it("promotes one unused startup sample without rebuilding or waiting for6s", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  state.loading = true; state.sourceHasPlayed = false;
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 24 } };
  const { controls, changed } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  realResourceProof(20, 200000);
  const first = networkProof(100, 20); first.stats.loaded = 200000;
  controls.fragmentLoaded(hls, first);
  expect(hls.nextAutoLevel).toBe(0);
  vi.setSystemTime(10100);
  const second = networkProof(101, 20); second.stats.loaded = 200000;
  controls.fragmentLoaded(hls, second);
  expect(hls.nextAutoLevel).toBe(0);
  expect(changed).toEqual([]); expect(hls.currentLevel).toBe(1); expect(state.hls).toBe(hls);
});


it.each([{ rate: 1, want: 0 }, { rate: 2, want: 1 }])("starts measured output from validated real-origin budget at rate$rate", async ({ rate, want }) => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto";
  state.video = { ...state.video, playbackRate: rate };
  saveNetworkHint(4000); //Conservative2600kbps at1x;1300kbps at2x.
  const { controls, changed } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  expect(hls.startLevel).toBe(want); expect(hls.nextAutoLevel).toBe(want);
  expect(hls.autoLevelEnabled).toBe(true); expect(changed).toEqual([]);
});

it("drops pre-seek startup proofs so one new sample only steps to mid", async () => {
  const state = snapshot(), hls = ladderHls(), media = document.createElement("video");
  state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  let payloadMs = 6000;
  vi.spyOn(performance, "getEntriesByName").mockImplementation((name) => {
    const now = Date.now();
    return [{ name, entryType: "resource", startTime: now - payloadMs - 50,
      responseStart: now - payloadMs, responseEnd: now, transferSize: 1_000_300,
      encodedBodySize: 1_000_000 }] as PerformanceResourceTiming[];
  });
  const { controls } = await mount(state, media);
  controls.configure(hls, { profileId: "auto", measuredRecipe: ladderMeasured, manifestUrl });
  expect(hls.startLevel).toBe(1);
  vi.setSystemTime(10000);
  controls.fragmentLoaded(hls, networkProof(1));
  expect(hls.nextAutoLevel).toBe(1);
  state.video = { ...state.video, seeking: true };
  media.dispatchEvent(new Event("seeking"));
  state.video = { ...state.video, seeking: false,
    buffered: { length: 1, start: () => 0, end: () => 40 } };
  payloadMs = 100;
  vi.setSystemTime(16000);
  const now = Date.now(), start = now - 150;
  vi.spyOn(performance, "getEntriesByName").mockImplementation((name) => [{ name, entryType: "resource",
    startTime: start, responseStart: now - 100, responseEnd: now, transferSize: 1_000_300,
    encodedBodySize: 1_000_000 }] as PerformanceResourceTiming[]);
  controls.fragmentLoaded(hls, {
    frag: { sn: 2, level: 0, cc: 0, duration: 2, type: "main", url: "https://media.example/2.ts" },
    stats: { loaded: 1_000_000, loading: { start, first: now - 100, end: now } } });
  // The old proof was invalidated; one fresh proof cannot jump to high.
  expect(hls.nextAutoLevel).toBe(2);
});

it("drops pre-ratechange startup proofs so one new sample only steps to mid", async () => {
  const state = snapshot(), hls = ladderHls(), media = document.createElement("video");
  state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  let payloadMs = 6000;
  vi.spyOn(performance, "getEntriesByName").mockImplementation((name) => {
    const now = Date.now();
    return [{ name, entryType: "resource", startTime: now - payloadMs - 50,
      responseStart: now - payloadMs, responseEnd: now, transferSize: 1_000_300,
      encodedBodySize: 1_000_000 }] as PerformanceResourceTiming[];
  });
  const { controls } = await mount(state, media);
  controls.configure(hls, { profileId: "auto", measuredRecipe: ladderMeasured, manifestUrl });
  vi.setSystemTime(10000);
  controls.fragmentLoaded(hls, networkProof(1));
  expect(hls.nextAutoLevel).toBe(1);
  state.video = { ...state.video, playbackRate: 2 };
  media.dispatchEvent(new Event("ratechange"));
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 40 } };
  payloadMs = 100;
  vi.setSystemTime(16000);
  const now = Date.now(), start = now - 150;
  vi.spyOn(performance, "getEntriesByName").mockImplementation((name) => [{ name, entryType: "resource",
    startTime: start, responseStart: now - 100, responseEnd: now, transferSize: 1_000_300,
    encodedBodySize: 1_000_000 }] as PerformanceResourceTiming[]);
  const fast = {
    frag: { sn: 2, level: 0, cc: 0, duration: 2, type: "main", url: "https://media.example/2.ts" },
    stats: { loaded: 1_000_000, loading: { start, first: now - 100, end: now } } };
  vi.setSystemTime(start);
  controls.fragmentLoading(hls, fast);
  vi.setSystemTime(now);
  controls.fragmentLoaded(hls, fast);
  expect(hls.nextAutoLevel).toBe(2);
});

it("does not use an expired high-bandwidth hint to select a measured initial point", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls;
  saveNetworkHint(4000); vi.setSystemTime(10000 + 15 * 60000);
  const { controls } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  expect(hls.startLevel).toBe(1);
});

it("smoothly requests a proved measured upgrade on its timer once while keeping automatic playback ownership", async () => {
  const state = snapshot(), base = measuredHls();
  const hls: NonNullable<AutoQualitySnapshot["hls"]> = { ...base, nextLevel: 1,
    levels: [{ ...base.levels[0], details: { live: false,
      fragments: Array.from({ length: 60 }, (_, sn) => ({ start: sn * 2, duration: 2 })) } }, base.levels[1]] };
  state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  state.video = { ...state.video, paused: false, buffered: { length: 1, start: () => 0, end: () => 50 } };
  const writes: number[] = [];
  Object.defineProperty(hls, "nextLevel", { get: () => 1, set: (value: number) => { writes.push(value); hls.autoLevelEnabled = value === -1; } });
  const { controls, changed } = await mount(state); realResourceProof();
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  controls.fragmentLoaded(hls, networkProof(1));
  vi.setSystemTime(16000); controls.fragmentLoaded(hls, networkProof(2));
  expect(hls.nextAutoLevel).toBe(0); expect(writes).toEqual([]);
  await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
  expect(writes).toEqual([-1]); expect(hls.autoLevelEnabled).toBe(true);
  expect(changed).toEqual([]); expect(hls.currentLevel).toBe(1); expect(state.hls).toBe(hls);
  await act(async () => { await vi.advanceTimersByTimeAsync(1500); }); expect(writes).toEqual([-1]);
});


it.each([
  { label: "manual", block: (s: AutoQualitySnapshot) => { s.mode = "manual"; } },
  { label: "pause intent", block: (s: AutoQualitySnapshot) => { s.intent = false; } },
  { label: "paused decoder", block: (s: AutoQualitySnapshot) => { s.video = { ...s.video, paused: true }; } },
  { label: "loading", block: (s: AutoQualitySnapshot) => { s.loading = true; } },
  { label: "polling", block: (s: AutoQualitySnapshot) => { s.polling = true; } },
  { label: "seek authority", block: (s: AutoQualitySnapshot) => { s.controlledSeeking = true; } },
  { label: "terminal", block: (s: AutoQualitySnapshot) => { s.terminal = true; } },
  { label: "replacement HLS", block: (s: AutoQualitySnapshot) => { s.hls = measuredHls(); } },
])("does not execute a pending smooth switch across $label", async ({ block }) => {
  const state = snapshot(), base = measuredHls();
  const hls: NonNullable<AutoQualitySnapshot["hls"]> = { ...base, nextLevel: 1,
    levels: [{ ...base.levels[0], details: { live: false,
      fragments: Array.from({ length: 60 }, (_, sn) => ({ start: sn * 2, duration: 2 })) } }, base.levels[1]] };
  state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 50 } };
  const writes: number[] = [];
  Object.defineProperty(hls, "nextLevel", { get: () => 1, set: (value: number) => { writes.push(value); } });
  const { controls } = await mount(state); realResourceProof();
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  controls.fragmentLoaded(hls, networkProof(1)); vi.setSystemTime(16000); controls.fragmentLoaded(hls, networkProof(2));
  expect(hls.nextAutoLevel).toBe(0); block(state);
  await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
  expect(writes).toEqual([]);
});

it("corrects an optimistic initial hint after the first slow network payload when startup buffer is empty", async () => {
  saveNetworkHint(10000);
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto";
  state.stalls = 0; state.sourceHasPlayed = false; state.loading = true;
  state.video = { ...state.video, buffered: { length: 0, start: () => 0, end: () => 0 } };
  const { controls, changed } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  expect(hls.startLevel).toBe(0); //The better measured720 point costs2400kbps.
  vi.setSystemTime(16000); realResourceProof(5000);
  controls.fragmentLoaded(hls, networkProof(1, 5000));
  expect(hls.nextAutoLevel).toBe(1); //The real1080 point is cheaper,1200kbps.
  expect(hls.autoLevelEnabled).toBe(true);
  expect(changed).toEqual([]);
  expect(state.stalls).toBe(0);
});

it.each(["buffered", "cached", "waiting", "paused", "manual", "seeking", "old-owner"])("does not use %s as urgent measured starvation", async (condition) => {
  saveNetworkHint(10000);
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  const { controls, changed } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  expect(hls.startLevel).toBe(0);
  vi.setSystemTime(16000);
  const proof = networkProof(1, condition === "waiting" ? 10 : 5000);
  if (condition === "buffered") state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 40 } };
  if (condition === "paused") state.intent = false;
  if (condition === "manual") state.mode = "manual";
  if (condition === "seeking") state.controlledSeeking = true;
  if (condition === "old-owner") state.hls = measuredHls();
  realResourceProof(condition === "waiting" ? 10 : 5000);
  if (condition === "cached") vi.spyOn(performance, "getEntriesByName").mockReturnValue([]);
  controls.fragmentLoaded(hls, proof);
  expect(hls.nextAutoLevel).toBe(0);
  expect(changed).toEqual([]);
});

function inflightEngine() {
  const hls = measuredHls();
  hls.levels.reverse(); //Native HLS levels are ordered by delivery cost.
  const listeners = new Map<string, Set<(event: string, data: unknown) => void>>();
  return Object.assign(hls, {
    on(event: string, callback: (event: string, data: unknown) => void) {
      if (!listeners.has(event)) listeners.set(event, new Set());
      listeners.get(event)!.add(callback);
    },
    off(event: string, callback: (event: string, data: unknown) => void) { listeners.get(event)?.delete(callback); },
    emit(event: string, data: unknown = {}) { for (const callback of [...(listeners.get(event) ?? [])]) callback(event, data); },
  });
}

it("retains a native emergency downgrade before the first slow fragment completes", async () => {
  saveNetworkHint(10000);
  const state = snapshot(), engine = inflightEngine(); state.hls = engine; state.profileId = "auto"; state.stalls = 0;
  const { controls, changed } = await mount(state);
  const disconnect = connectAdaptiveHls(engine as unknown as Hls, Hls.Events, controls, {
    attachment: { profileId: "auto", attempt: 1, measuredRecipe: measured }, manifestUrl, startPosition: 0,
    isCurrent: () => state.hls === engine, onBuffered: () => {},
  });
  engine.emit(Hls.Events.MANIFEST_PARSED);
  expect(engine.startLevel).toBe(1);
  vi.setSystemTime(12000);
  const stats = { loaded: 50000, aborted: false, loading: { start: 10500, first: 11000, end: 0 } };
  const frag = { sn: 1, level: 1, type: "main", cc: 0, duration: 2, url: "https://media.example/slow.ts", stats };
  engine.emit(Hls.Events.FRAG_LOADING, { frag });
  engine.nextAutoLevel = 0; //Public HLS ABR emergency decision, no completed payload yet.
  engine.emit(Hls.Events.FRAG_LOAD_EMERGENCY_ABORTED, { frag, part: null, stats });
  controls.evaluate();
  expect(engine.nextAutoLevel).toBe(0);
  await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  expect(engine.nextAutoLevel).toBe(0);
  expect(controls.throughputKbps()).toBeNull();
  expect(changed).toEqual([]);
  disconnect();
});

it.each([true, false])("retains a further native drop before the next timer with playback intent=%s", async (intent) => {
  saveNetworkHint(10000);
  const third = { id: "lowest", height: 720, measured_kbps: 600, quality: 32, playlist: "stream_lowest.m3u8" };
  const recipe = { ...measured, renditions: [third, ...measured.renditions] };
  const state = snapshot(), engine = inflightEngine();
  engine.levels.unshift({ height: 720, uri: third.playlist, bitrate: 600_000 });
  state.hls = engine; state.profileId = "auto"; state.stalls = 0;
  const { controls, changed } = await mount(state);
  controls.configure(engine, { profileId: "auto", measuredRecipe: recipe, manifestUrl });
  expect(engine.startLevel).toBe(2);
  vi.setSystemTime(12000);
  const stats = { loaded: 50000, aborted: false, loading: { start: 10500, first: 11000, end: 0 } };
  const frag = { sn: 1, level: 2, type: "main", cc: 0, duration: 2, url: "https://media.example/slow.ts", stats };
  controls.fragmentLoading(engine, { frag, stats });
  engine.nextAutoLevel = 1;
  controls.fragmentEmergencyAborted(engine, { frag, stats });
  expect(engine.nextAutoLevel).toBe(1);
  //Native async abortAndSwitch lowers again without emitting another emergency.
  engine.nextAutoLevel = 0;
  if (!intent) { state.intent = false; controls.evaluate(); expect(engine.nextAutoLevel).toBe(0); }
  const replacement = { ...frag, level: 0, stats: { ...stats, loading: { start: 12100, first: 12110, end: 12200 } } };
  vi.setSystemTime(12210);
  controls.fragmentLoading(engine, { frag: replacement, stats: replacement.stats });
  state.intent = intent;
  engine.nextAutoLevel = 2; //Native ABR recomputes after consuming its one-fragment force.
  controls.fragmentLoaded(engine, { frag: replacement, stats: replacement.stats });
  expect(engine.nextAutoLevel).toBe(0);
  expect(controls.throughputKbps()).toBeNull(); //No ResourceTiming: cache cannot create proof.
  expect(readNetworkHint()).toBe(10000);
  state.intent = true; controls.evaluate(); expect(engine.nextAutoLevel).toBe(0);
  expect(changed).toEqual([]);
});

it("recovers after a completed emergency replacement using sustained real payloads", async () => {
  saveNetworkHint(10000);
  const state = snapshot(), engine = inflightEngine(); state.hls = engine; state.profileId = "auto"; state.stalls = 0;
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 60 } };
  const { controls, changed } = await mount(state);
  controls.configure(engine, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  vi.setSystemTime(12000);
  const slow = { ...networkProof(1), stats: { loaded: 50000, loading: { start: 10500, first: 11000, end: 0 } } };
  controls.fragmentLoading(engine, slow); engine.nextAutoLevel = 0;
  controls.fragmentEmergencyAborted(engine, slow);
  expect(engine.nextAutoLevel).toBe(0);
  vi.spyOn(performance, "getEntriesByName").mockImplementation((name) => [{ name, entryType: "resource",
    startTime: Date.now() - 150, responseStart: Date.now() - 100, responseEnd: Date.now(),
    transferSize: 1_000_300, encodedBodySize: 1_000_000 }] as PerformanceResourceTiming[]);
  for (const [sn, now] of [[2, 12500], [3, 19000], [4, 23000], [5, 28000]]) {
    vi.setSystemTime(now);
    const proof = { ...networkProof(sn, 100), stats: { loaded: 1_000_000,
      loading: { start: now - 150, first: now - 100, end: now } } };
    controls.fragmentLoading(engine, proof); controls.fragmentLoaded(engine, proof);
    // Emergency leaves startup for recovering; the old high target returns
    // only after two proofs spanning6s and the steady 15s dwell.
    expect(engine.nextAutoLevel).toBe(now >= 28000 ? 1 : 0);
  }
  expect(changed).toEqual([]); expect(state.hls).toBe(engine); expect(engine.autoLevelEnabled).toBe(true);
});

it.each(["manual", "pause", "seek", "terminal", "old-owner", "source", "detach"])("ignores an old emergency after %s", async (condition) => {
  saveNetworkHint(10000);
  const state = snapshot(), engine = inflightEngine(); state.hls = engine; state.profileId = "auto";
  const { controls } = await mount(state);
  controls.configure(engine, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  vi.setSystemTime(12000);
  const value = { ...networkProof(1), stats: { loaded: 50000, loading: { start: 10500, first: 11000, end: 0 } } };
  controls.fragmentLoading(engine, value);
  if (condition === "manual") state.mode = "manual";
  if (condition === "pause") state.intent = false;
  if (condition === "seek") controls.interrupt();
  if (condition === "terminal") state.terminal = true;
  if (condition === "old-owner") state.hls = inflightEngine();
  if (condition === "source") state.video = { ...state.video, src: "media-B", currentSrc: "media-B" };
  if (condition === "detach") controls.detach(engine);
  engine.nextAutoLevel = 0;
  controls.fragmentEmergencyAborted(engine, value);
  //Rejected events neither change an engine's public fallback nor publish a sample/hint.
  expect(engine.nextAutoLevel).toBe(0); expect(controls.throughputKbps()).toBeNull(); expect(readNetworkHint()).toBe(10000);
});

it.each([
  { label: "playing", gatePaused: false, startup: false, loading: false },
  { label: "buffer-gate pause after loading cleared", gatePaused: true, startup: false, loading: false },
  { label: "initial resumed buffer-gate pause", gatePaused: true, startup: true, loading: true },
])("abandons an unfinished slow payload during $label without native emergency or throughput proof", async ({ gatePaused, startup, loading }) => {
  saveNetworkHint(10000);
  const state = snapshot(), engine = inflightEngine(); state.hls = engine; state.profileId = "auto"; state.stalls = 0;
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 11 } };
  const stats = { loaded: 64_000, total: 2_000_000, aborted: false, loading: { start: 10500, first: 10600, end: 0 } };
  const frag = { sn: 1, level: 1, type: "main", cc: 0, duration: 2, url: "https://media.example/slow.ts", stats };
  const actions: string[] = [];
  Object.assign(engine, { stopLoad: () => { actions.push("stop"); stats.aborted = true; },
    startLoad: (position: number, skipSeek: boolean) => { actions.push(`start:${position}:${skipSeek}`); } });
  state.loading = loading; state.sourceHasPlayed = !startup; state.video = { ...state.video, paused: gatePaused };
  if (startup) { state.video.currentTime = 0; Object.assign(engine, { startPosition: 600 }); }
  const { controls, changed } = await mount(state);
  controls.configure(engine, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  expect(engine.startLevel).toBe(1);
  vi.setSystemTime(12000); controls.fragmentLoading(engine, { frag, stats });
  for (const now of [13500, 15000, 16500, 18000]) {
    vi.setSystemTime(now); stats.loaded += 16_000; controls.evaluate(true);
  }
  expect(engine.nextAutoLevel).toBe(0);
  expect(actions).toEqual(["stop", `start:${startup ? 600 : 10}:${!startup}`]);
  expect(engine.autoLevelEnabled).toBe(true); expect(state.hls).toBe(engine); expect(state.video.currentTime).toBe(startup ? 0 : 10); expect(state.video.paused).toBe(gatePaused);
  expect(controls.throughputKbps()).toBeNull(); expect(readNetworkHint()).toBe(10000); expect(changed).toEqual([]);
  vi.setSystemTime(19500); controls.evaluate(true); expect(actions).toHaveLength(2);
});

it.each(["pause-intent", "paused-user", "host-pause", "manual", "seek", "terminal", "polling", "ended", "old-owner", "source", "unknown-size", "almost-done", "no-payload", "sufficient-buffer", "missing-api"])("does not abandon an in-flight request across %s", async (condition) => {
  saveNetworkHint(10000);
  const state = snapshot(), engine = inflightEngine(); state.hls = engine; state.profileId = "auto"; state.stalls = 0;
  const stats = { loaded: 64000, total: 2_000_000, aborted: false, loading: { start: 10500, first: 10600, end: 0 } };
  const frag = { sn: 1, level: 1, type: "main", duration: 2, stats };
  let cancellations = 0;
  Object.assign(engine, { stopLoad: () => { cancellations++; }, startLoad: () => {} });
  const { controls } = await mount(state);
  controls.configure(engine, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  vi.setSystemTime(12000); controls.fragmentLoading(engine, { frag, stats });
  if (condition === "pause-intent") state.intent = false;
  if (condition === "paused-user") { state.intent = false; state.video = { ...state.video, paused: true }; }
  if (condition === "host-pause") Object.assign(state, { hostPaused: true });
  if (condition === "manual") state.mode = "manual";
  if (condition === "seek") controls.interrupt();
  if (condition === "terminal") state.terminal = true;
  if (condition === "polling") state.polling = true;
  if (condition === "ended") state.video = { ...state.video, ended: true };
  if (condition === "old-owner") state.hls = inflightEngine();
  if (condition === "source") state.video = { ...state.video, currentSrc: "media-B" };
  if (condition === "unknown-size") stats.total = 0;
  if (condition === "almost-done") stats.total = 160000;
  if (condition === "sufficient-buffer") state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 10010 } };
  if (condition === "missing-api") Object.assign(engine, { stopLoad: undefined });
  for (const now of [13500, 15000, 16500, 18000]) {
    vi.setSystemTime(now); stats.loaded += condition === "no-payload" ? 0 : 16000;
    if (condition === "no-payload") stats.loading.first = 0;
    controls.evaluate(true);
  }
  expect(cancellations).toBe(0); expect(controls.throughputKbps()).toBeNull(); expect(readNetworkHint()).toBe(10000);
});

it("bounds further cost cuts while an emergency replacement itself remains unfinished", async () => {
  saveNetworkHint(10000);
  const third = { id: "lowest", height: 720, measured_kbps: 600, quality: 32, playlist: "stream_lowest.m3u8" };
  const recipe = { ...measured, renditions: [third, ...measured.renditions] };
  const state = snapshot(), engine = inflightEngine(); engine.levels.unshift({ height: 720, uri: third.playlist, bitrate: 600_000 });
  state.hls = engine; state.profileId = "auto"; state.stalls = 0;
  let stats = { loaded: 640000, total: 20_000_000, aborted: false, loading: { start: 10500, first: 10600, end: 0 } };
  let cuts = 0;
  Object.assign(engine, { stopLoad: () => { cuts++; stats.aborted = true; }, startLoad: () => {} });
  const { controls } = await mount(state);
  controls.configure(engine, { profileId: "auto", measuredRecipe: recipe, manifestUrl });
  vi.setSystemTime(12000); controls.fragmentLoading(engine, { frag: { sn: 1, type: "main", level: 2, duration: 2 }, stats });
  for (const now of [13500, 15000, 16500]) { vi.setSystemTime(now); stats.loaded += 320000; controls.evaluate(true); }
  expect(engine.nextAutoLevel).toBe(1); expect(cuts).toBe(1);
  stats = { loaded: 64000, total: 2_000_000, aborted: false, loading: { start: 17000, first: 17100, end: 0 } };
  vi.setSystemTime(17500); controls.fragmentLoading(engine, { frag: { sn: 1, type: "main", level: 1, duration: 2 }, stats });
  for (let now = 18000; now <= 33000; now += 1500) {
    vi.setSystemTime(now); stats.loaded += 16000; controls.evaluate(true);
    if (now < 33000) { expect(cuts).toBe(1); expect(engine.nextAutoLevel).toBe(1); }
  }
  expect(cuts).toBe(2); expect(engine.nextAutoLevel).toBe(0);
  expect(controls.throughputKbps()).toBeNull(); expect(readNetworkHint()).toBe(10000);
});

it("does not reuse a pre-seek request that finishes after the new position's evidence epoch", async () => {
  saveNetworkHint(10000);
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  const { controls } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  const oldStats = { loaded: 1000000, loading: { start: 11000, first: 12000, end: 0 } };
  const old = { frag: { sn: 1, level: 0, cc: 0, duration: 2, type: "main", url: "https://media.example/pre-seek.ts" }, stats: oldStats };
  vi.setSystemTime(11000); controls.fragmentLoading(hls, old);
  vi.setSystemTime(20000); controls.interrupt();
  state.video = { ...state.video, currentTime: 100, buffered: { length: 1, start: () => 100, end: () => 100.5 } };
  vi.spyOn(performance, "getEntriesByName").mockImplementation(name => [{ name, entryType: "resource",
    startTime: String(name).includes("pre-seek") ? 11000 : 22500,
    responseStart: String(name).includes("pre-seek") ? 12000 : 23000,
    responseEnd: String(name).includes("pre-seek") ? 22000 : 28000,
    transferSize: 1000300, encodedBodySize: 1000000 }] as PerformanceResourceTiming[]);
  vi.setSystemTime(22000); oldStats.loading.end = 22000;
  controls.fragmentLoaded(hls, old); controls.fragmentBuffered(hls, old);
  expect(hls.nextAutoLevel).toBe(0);
  expect(controls.throughputKbps()).toBeNull(); expect(readNetworkHint()).toBe(10000);
  const stats = { loaded: 1000000, loading: { start: 22500, first: 23000, end: 0 } };
  const fresh = { frag: { ...old.frag, sn: 2, url: "https://media.example/post-seek.ts" }, stats };
  vi.setSystemTime(22500); controls.fragmentLoading(hls, fresh);
  vi.setSystemTime(28000); stats.loading.end = 28000; controls.fragmentLoaded(hls, fresh); controls.fragmentBuffered(hls, fresh);
  expect(hls.nextAutoLevel).toBe(1); expect(controls.throughputKbps()).toBe(1600); expect(readNetworkHint()).toBe(1600);
  expect(state.video.currentTime).toBe(100); expect(state.hls).toBe(hls);
});

it.each([true, false])("fences pre-ratechange completed payloads without blocking new-rate requests (event=%s)", async event => {
  saveNetworkHint(10000);
  const state = snapshot(), hls = measuredHls(), media = document.createElement("video");
  state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  const { controls, current } = await mount(state, media);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  const stats = { loaded: 1000000, loading: { start: 11000, first: 12000, end: 0 } };
  const old = { frag: { sn: 1, level: 0, duration: 2, type: "main", url: "https://media.example/pre-rate.ts" }, stats };
  vi.setSystemTime(11000); controls.fragmentLoading(hls, old);
  vi.setSystemTime(20000); state.video.playbackRate = 2;
  await act(async () => { if (event) media.dispatchEvent(new Event("ratechange")); controls.evaluate(); await Promise.resolve(); });
  vi.spyOn(performance, "getEntriesByName").mockImplementation(name => [{ name, entryType: "resource",
    startTime: String(name).includes("pre-rate") ? 11000 : 22500,
    responseStart: String(name).includes("pre-rate") ? 12000 : 23000,
    responseEnd: String(name).includes("pre-rate") ? 22000 : 28000,
    transferSize: 1000300, encodedBodySize: 1000000 }] as PerformanceResourceTiming[]);
  vi.setSystemTime(22000); stats.loading.end = 22000;
  await act(async () => { controls.fragmentLoaded(hls, old); controls.fragmentBuffered(hls, old); await Promise.resolve(); });
  expect(controls.throughputKbps()).toBeNull(); expect(readNetworkHint()).toBe(10000);
  expect(hls.nextAutoLevel).toBe(0); expect(current().networkLimited).toBe(false);
  const freshStats = { loaded: 1000000, loading: { start: 22500, first: 23000, end: 0 } };
  const fresh = { frag: { ...old.frag, sn: 2, url: "https://media.example/post-rate.ts" }, stats: freshStats };
  vi.setSystemTime(22500); controls.fragmentLoading(hls, fresh);
  vi.setSystemTime(28000); freshStats.loading.end = 28000;
  await act(async () => { controls.fragmentLoaded(hls, fresh); controls.fragmentBuffered(hls, fresh); await Promise.resolve(); });
  expect(controls.throughputKbps()).toBe(1600); expect(readNetworkHint()).toBe(1600);
  expect(hls.nextAutoLevel).toBe(1); expect(state.video.playbackRate).toBe(2);
});

it("retains asynchronous native emergency safety across a ratechange", async () => {
  saveNetworkHint(10000);
  const third = { id: "lowest", height: 720, measured_kbps: 600, quality: 32, playlist: "stream_lowest.m3u8" };
  const state = snapshot(), engine = inflightEngine(), media = document.createElement("video");
  engine.levels.unshift({ height: 720, uri: third.playlist, bitrate: 600_000 });
  state.hls = engine; state.profileId = "auto"; state.stalls = 0;
  const { controls, changed } = await mount(state, media);
  controls.configure(engine, { profileId: "auto", measuredRecipe: { ...measured, renditions: [third, ...measured.renditions] }, manifestUrl });
  const stats = { loaded: 50000, loading: { start: 10500, first: 11000, end: 0 } };
  const frag = { sn: 1, level: 2, type: "main", duration: 2, stats };
  vi.setSystemTime(12000); controls.fragmentLoading(engine, { frag, stats });
  engine.nextAutoLevel = 1; controls.fragmentEmergencyAborted(engine, { frag, stats });
  vi.setSystemTime(12050); state.video.playbackRate = 2;
  await act(async () => { media.dispatchEvent(new Event("ratechange")); await Promise.resolve(); });
  engine.nextAutoLevel = 0; // hls.js may lower again without a second emergency event.
  controls.evaluate(); expect(engine.nextAutoLevel).toBe(0);
  const replacement = { ...frag, level: 0, stats: { ...stats, loading: { start: 12100, first: 12110, end: 12200 } } };
  vi.setSystemTime(12210); controls.fragmentLoading(engine, { frag: replacement, stats: replacement.stats });
  engine.nextAutoLevel = 2;
  controls.fragmentLoaded(engine, { frag: replacement, stats: replacement.stats });
  controls.evaluate(); expect(engine.nextAutoLevel).toBe(0);
  expect(controls.throughputKbps()).toBeNull(); expect(readNetworkHint()).toBe(10000);
  expect(changed).toEqual([]); expect(engine.autoLevelEnabled).toBe(true);
});

it("offers an explicit minimum-budget warning without changing mode or rebuilding playback", async () => {
  saveNetworkHint(10000);
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  const { controls, current, changed } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  vi.setSystemTime(22000); realResourceProof(10000);
  await act(async () => { controls.fragmentLoaded(hls, networkProof(1, 10000)); await Promise.resolve(); });
  expect(current().networkLimited).toBe(true); expect(current().controls).toBe(controls);
  expect(state.mode).toBe("auto"); expect(state.hls).toBe(hls); expect(changed).toEqual([]);
});

it("keeps automatic mode on dismissal and re-arms the notice only after a real recovery", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  const { controls, current, changed } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  vi.setSystemTime(22000); realResourceProof(10000);
  await act(async () => { controls.fragmentLoaded(hls, networkProof(1, 10000)); await Promise.resolve(); });
  expect(current().networkLimited).toBe(true);
  await act(async () => { controls.dismissNetworkNotice(); controls.evaluate(); await Promise.resolve(); });
  expect(current().networkLimited).toBe(false); expect(state.mode).toBe("auto"); expect(changed).toEqual([]);
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 40 } };
  vi.setSystemTime(30000); realResourceProof(100);
  await act(async () => { controls.fragmentLoaded(hls, networkProof(2, 100)); await Promise.resolve(); });
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 10.5 } };
  vi.setSystemTime(50000); realResourceProof(10000);
  await act(async () => { controls.fragmentLoaded(hls, networkProof(3, 10000)); await Promise.resolve(); });
  expect(current().networkLimited).toBe(true); expect(current().controls).toBe(controls);
});

it.each(["user pause", "host pause", "manual", "original", "seek", "source", "rate", "polling", "terminal", "ended", "detach"])("clears the minimum-budget notice across %s", async (condition) => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  const { controls, current } = await mount(state);
  controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
  vi.setSystemTime(22000); realResourceProof(10000);
  await act(async () => { controls.fragmentLoaded(hls, networkProof(1, 10000)); await Promise.resolve(); });
  expect(current().networkLimited).toBe(true);
  vi.setSystemTime(23000);
  await act(async () => {
    if (condition === "user pause") state.intent = false;
    if (condition === "host pause") state.hostPaused = true;
    if (condition === "manual") state.mode = "manual";
    if (condition === "original") state.mode = "original";
    if (condition === "seek") controls.interrupt();
    if (condition === "source") state.video = { ...state.video, currentSrc: "media-B" };
    if (condition === "rate") state.video.playbackRate = 2;
    if (condition === "polling") state.polling = true;
    if (condition === "terminal") state.terminal = true;
    if (condition === "ended") state.video = { ...state.video, ended: true };
    if (condition === "detach") controls.detach(hls);
    controls.evaluate(); await Promise.resolve();
  });
  expect(current().networkLimited).toBe(false);
});

it("retains current observer payloads when getEntriesByName replays a saturated buffer's old request", async () => {
  let feed: (entries: PerformanceResourceTiming[]) => void = () => {};
  class Observer {
    constructor(callback: PerformanceObserverCallback) {
      feed = entries => callback({ getEntries: () => entries, getEntriesByName: name => entries.filter(entry => entry.name === name),
        getEntriesByType: type => entries.filter(entry => entry.entryType === type) }, this as unknown as PerformanceObserver);
    }
    observe() {} disconnect() {}
  }
  vi.stubGlobal("PerformanceObserver", Observer);
  try {
    const state = snapshot(), hls = measuredHls(); state.hls = hls; state.stalls = 0;
    const { controls, current } = await mount(state);
    controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl });
    vi.setSystemTime(22000);
    const proof = networkProof(1, 10000); proof.stats.loading.start = 12000;
    state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 12.023333 } };
    const url = proof.frag.url;
    vi.spyOn(performance, "getEntriesByName").mockReturnValue([{ name: url, entryType: "resource", startTime: 100,
      responseStart: 200, responseEnd: 300, transferSize: 1_000_300, encodedBodySize: 1_000_000 }] as PerformanceResourceTiming[]);
    feed([{ name: url, entryType: "resource", startTime: 12000, responseStart: 12000, responseEnd: 22000,
      transferSize: 1_000_300, encodedBodySize: 1_000_000 }] as PerformanceResourceTiming[]);
    await act(async () => { controls.fragmentLoaded(hls, proof); controls.fragmentBuffered(hls, proof); await Promise.resolve(); });
    expect(controls.throughputKbps()).toBe(800); expect(readNetworkHint()).toBe(800);
    expect(current().networkLimited).toBe(true); expect(current().controls).toBe(controls);
  } finally { vi.unstubAllGlobals(); }
});

function proofAt(level: number, sn: number, payloadMs = 1000) {
  if (Date.now() < 10000) vi.setSystemTime(10000);
  return { frag: { sn, level, cc: 0, duration: 2, type: "main", url: `https://media.example/${level}-${sn}.ts` },
    stats: { loaded: 1_000_000, loading: { start: 100, first: Date.now() - payloadMs, end: Date.now() } } };
}

it("keeps one decision while the target holds and measures from the first selection", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  (hls.config as { minAutoBitrate: number; maxBufferLength?: number }).maxBufferLength = 60;
  const summaries: MeasuredAbrSummary[] = [];
  let clock = 1000;
  vi.spyOn(performance, "now").mockImplementation(() => clock);
  const { controls } = await mount(state, null, summary => summaries.push(summary));
  await act(async () => { controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl }); await Promise.resolve(); });
  expect(summaries.at(-1)?.lastDecision?.decisionId).toBe(1);
  const proof = proofAt(1, 1);
  await act(async () => { controls.fragmentLoading(hls, proof); await Promise.resolve(); });
  clock = 2000;
  await act(async () => { controls.fragmentLoaded(hls, proof); await Promise.resolve(); });
  clock = 31000;
  await act(async () => { controls.fragmentChanged(hls, 1, { frag: { sn: 1 } }); await Promise.resolve(); });
  const final = summaries.at(-1)!;
  expect(final.decisions).toBe(1);
  expect(final.presented).toBe(1);
  expect(final.lastDecision?.decisionId).toBe(1);
  expect(final.decisionToPresentedMs).toBe(30000);
  expect(final.lastTick?.actualBufferSeconds).toBe(0.5);
  expect(final.lastTick?.maxBufferLength).toBe(30);
});

it("records a target change as superseded before presentation, never zero latency", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  state.video = { ...state.video, buffered: { length: 1, start: () => 0, end: () => 40 } };
  const summaries: MeasuredAbrSummary[] = [];
  vi.spyOn(performance, "now").mockImplementation(() => 1000);
  const { controls } = await mount(state, null, summary => summaries.push(summary));
  await act(async () => { controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl }); await Promise.resolve(); });
  realResourceProof();
  await act(async () => { controls.fragmentLoaded(hls, networkProof(1)); await Promise.resolve(); });
  vi.setSystemTime(16000);
  await act(async () => { controls.fragmentLoaded(hls, networkProof(2)); await Promise.resolve(); });
  const final = summaries.at(-1)!;
  expect(final.decisions).toBe(2);
  expect(final.superseded).toBe(1);
  expect(final.presented).toBe(0);
  expect(final.decisionToPresentedMs).toBeNull();
});

it("does not attribute a same-height decoder mismatch as the target presentation", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  state.video = { ...state.video, videoHeight: 720 };
  const summaries: MeasuredAbrSummary[] = [];
  vi.spyOn(performance, "now").mockImplementation(() => 1000);
  const { controls } = await mount(state, null, summary => summaries.push(summary));
  await act(async () => { controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl }); await Promise.resolve(); });
  const proof = proofAt(1, 1);
  await act(async () => { controls.fragmentLoading(hls, proof); await Promise.resolve(); });
  await act(async () => { controls.fragmentLoaded(hls, proof); await Promise.resolve(); });
  await act(async () => { controls.fragmentChanged(hls, 1); await Promise.resolve(); });
  expect(summaries.at(-1)?.presented).toBe(0);
  expect(summaries.at(-1)?.requested).toBe(1);
  state.video = { ...state.video, videoHeight: 1080 };
  await act(async () => { controls.fragmentChanged(hls, 1); await Promise.resolve(); });
  expect(summaries.at(-1)?.presented).toBe(1);
});

it("applies bounded automatic prefetch and raises it on weak evidence without same-round exit", async () => {
  const state = snapshot(), hls = measuredHls(); state.hls = hls; state.profileId = "auto"; state.stalls = 0;
  const summaries: MeasuredAbrSummary[] = [];
  const { controls } = await mount(state, null, summary => summaries.push(summary));
  await act(async () => { controls.configure(hls, { profileId: "auto", measuredRecipe: measured, manifestUrl }); controls.evaluate(); await Promise.resolve(); });
  const config = hls.config as { maxBufferLength?: number; maxMaxBufferLength?: number };
  expect(config.maxBufferLength).toBe(30);
  expect(config.maxMaxBufferLength).toBe(36);
  state.saveData = true;
  await act(async () => { controls.evaluate(); await Promise.resolve(); });
  expect(config.maxBufferLength).toBe(60);
  expect(config.maxMaxBufferLength).toBe(66);
  state.saveData = false;
  await act(async () => { controls.evaluate(); await Promise.resolve(); });
  expect(config.maxBufferLength).toBe(60);
  expect(summaries.at(-1)?.lastTick?.prefetchMode).toBe("protective");
});


it.each([[2160, 1080], [720, 480], [576, 576]])("keeps native ABR open for a source-height master %i/%i", async (sourceHeight, lowerHeight) => {
  const state = snapshot();
  const engine = new Hls();
  const levels = [{ height: lowerHeight, bitrate: 1_500_000 }, { height: sourceHeight, bitrate: 6_000_000 }];
  vi.spyOn(engine, "levels", "get").mockReturnValue(levels as Hls["levels"]);
  state.hls = engine;
  state.sourceHeight = sourceHeight;
  state.profileId = "auto";
  const { controls, changed } = await mount(state);
  await act(() => {
    controls.configure(engine, { profileId: "auto", sourceHeightAdaptive: sourceHeight });
    controls.evaluate();
    return Promise.resolve();
  });
  expect(engine.startLevel).toBe(0);
  expect(engine.autoLevelCapping).toBe(-1);
  expect(engine.autoLevelEnabled).toBe(true);
  expect(changed).toEqual([]);
  engine.destroy();
});

it.each([[12000, 1, 1], [12000, 2, 0], [5000, 1, 0]])(
  "uses a validated origin hint of %i kbps at %sx for native start level %i",
  async (hint, rate, startLevel) => {
    saveNetworkHint(hint);
    const state = snapshot(), engine = new Hls();
    state.hls = engine;
    state.profileId = "auto";
    state.video.playbackRate = rate;
    vi.spyOn(engine, "levels", "get").mockReturnValue([
      { height: 720, bitrate: 1_500_000, maxBitrate: 1_500_000 },
      { height: 1080, bitrate: 4_500_000, maxBitrate: 6_000_000 },
    ] as Hls["levels"]);
    const { controls, changed } = await mount(state);
    await act(() => {
      controls.configure(engine, { profileId: "auto", sourceHeightAdaptive: 1080 });
      return Promise.resolve();
    });
    expect(engine.startLevel).toBe(startLevel);
    expect(engine.autoLevelEnabled).toBe(true);
    expect(changed).toEqual([]);
    engine.destroy();
  },
);

it("keeps a versioned measured master with emergency SD and multiple HD bitrates in the same HLS session", async () => {
  const state = snapshot(), hls = ladderHls();
  const suffix = "?generation=" + "d2a4".repeat(8);
  hls.levels.unshift({ height: 360, uri: "stream_economy.m3u8", bitrate: 480_000 });
  hls.levels.forEach(level => { level.uri = new URL(level.uri + suffix, manifestUrl).href; });
  const recipe = { ...ladderMeasured, min_height: 360, ladder_version: 2, renditions: [
    { id: "economy", height: 360, measured_kbps: 450, quality: 24, playlist: "stream_economy.m3u8" },
    ...ladderMeasured.renditions] };
  state.hls = hls;
  state.stalls = 0;
  const reports: MeasuredAbrSummary[] = [];
  const { controls, changed } = await mount(state, null, report => reports.push(report));
  act(() => controls.configure(hls, { profileId: "auto", measuredRecipe: recipe, manifestUrl: manifestUrl + suffix }));
  expect(changed).toEqual([]);
  expect(hls.startLevel).toBe(2);
  expect(reports.at(-1)).toMatchObject({ recipeId: recipe.recipe_id, requestedLevel: 2 });
});
