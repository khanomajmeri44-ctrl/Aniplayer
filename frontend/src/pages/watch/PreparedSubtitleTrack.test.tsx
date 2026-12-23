// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { PreparedSubtitleTrack } from "./PreparedSubtitleTrack";

const vtt = "WEBVTT\n\n00:00.000 --> 00:10.000\n完整字幕\n";
let root: Root;
let video: HTMLVideoElement;
let blobs: Map<string, Blob>;
let serial: number;
const loading = vi.fn();
const errorText = vi.fn();
const failed = vi.fn();
let fetcher: ReturnType<typeof vi.fn>;
const body = (text = vtt, status = 200) => new Response(text, { status, headers: { "Content-Type": "text/vtt" } });
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
};
async function render(url: string | null, generation = 0, onFailed = failed) {
  await act(async () => { root.render(createElement(PreparedSubtitleTrack, {
    url, generation, video, onLoading: loading, onErrorText: errorText, onFailed,
  })); await Promise.resolve(); });
}
beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  blobs = new Map(); serial = 0;
  loading.mockReset(); errorText.mockReset(); failed.mockReset();
  vi.spyOn(URL, "createObjectURL").mockImplementation(blob => {
    const url = `blob:subtitle-${++serial}`; blobs.set(url, blob as Blob); return url;
  });
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(url => { blobs.delete(url); });
  fetcher = vi.fn(() => Promise.resolve(body()));
  vi.stubGlobal("fetch", fetcher);
  video = document.createElement("video"); document.body.append(video); root = createRoot(video);
});
afterEach(async () => {
  await act(async () => { root.unmount(); await Promise.resolve(); });
  video.remove(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals();
});

it("waits for the complete VTT body, then attaches exactly those bytes without touching playback", async () => {
  const chunks = deferred<string>();
  const response = body();
  vi.spyOn(response, "text").mockImplementation(() => chunks.promise);
  fetcher.mockResolvedValue(response);
  const pause = vi.spyOn(video, "pause");
  const load = vi.spyOn(video, "load");
  await render('/subtitle-a');
  expect(video.querySelector('track')).toBeNull();
  expect(loading).toHaveBeenLastCalledWith(true);
  await act(async () => { chunks.resolve(vtt); await Promise.resolve(); });
  const url = video.querySelector('track')!.getAttribute('src')!;
  expect(await blobs.get(url)!.text()).toBe(vtt);
  expect(pause).not.toHaveBeenCalled(); expect(load).not.toHaveBeenCalled();
  expect(fetcher.mock.calls[0][1]).toMatchObject({ credentials: 'same-origin' });
});

it("discards a stale response even if transport ignores cancellation", async () => {
  const first = deferred<Response>();
  fetcher.mockReturnValueOnce(first.promise);
  await render('/subtitle-a');
  const oldSignal = fetcher.mock.calls[0][1].signal;
  await render('/subtitle-b');
  expect(oldSignal.aborted).toBe(true);
  const url = video.querySelector('track')!.getAttribute('src');
  await act(async () => { first.resolve(body()); await Promise.resolve(); });
  expect(video.querySelector('track')!.getAttribute('src')).toBe(url);
  expect(blobs.size).toBe(1); expect(failed).not.toHaveBeenCalled();
});

it("retains prepared bytes across media reattachment and cancels the old native event target", async () => {
  await render('/subtitle-a');
  const old = video.querySelector('track')!;
  const url = old.getAttribute('src');
  const latestFailed = vi.fn();
  await render('/subtitle-a', 1, latestFailed);
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(video.querySelector('track')).not.toBe(old);
  expect(video.querySelector('track')!.getAttribute('src')).toBe(url);
  expect(blobs.size).toBe(1);
  await act(async () => { old.dispatchEvent(new Event('error')); await Promise.resolve(); });
  expect(latestFailed).not.toHaveBeenCalled();
  await act(async () => { video.querySelector('track')!.dispatchEvent(new Event('error')); await Promise.resolve(); });
  expect(latestFailed).toHaveBeenCalledTimes(1);
});

it("removes and revokes prepared content when subtitles are turned off", async () => {
  await render('/subtitle-a');
  expect(blobs.size).toBe(1);
  await render(null);
  expect(video.querySelector('track')).toBeNull(); expect(blobs.size).toBe(0);
  expect(loading).toHaveBeenLastCalledWith(false); expect(failed).not.toHaveBeenCalled();
});

it("does not attach a failed or non-VTT response", async () => {
  fetcher.mockResolvedValueOnce(body('<html>upstream error</html>'));
  await render('/subtitle-a');
  expect(video.querySelector('track')).toBeNull(); expect(blobs.size).toBe(0);
  expect(failed).toHaveBeenCalledTimes(1); expect(loading).toHaveBeenLastCalledWith(false);
});

it("keeps permission errors in the existing failure path without mounting an error document", async () => {
  fetcher.mockResolvedValueOnce(body('denied', 403));
  await render('/subtitle-a');
  expect(video.querySelector('track')).toBeNull(); expect(blobs.size).toBe(0);
  expect(failed).toHaveBeenCalledTimes(1);
});

it("aborts an abandoned request and ignores its late error", async () => {
  let signal!: AbortSignal;
  fetcher.mockImplementation((_url, init) => new Promise((_resolve, reject) => {
    signal = init.signal;
    signal.addEventListener('abort', () => reject(new DOMException('cancelled', 'AbortError')));
  }));
  await render('/subtitle-a'); await render(null);
  expect(signal.aborted).toBe(true); expect(failed).not.toHaveBeenCalled();
});

it("bounds a hung request and releases playback-independent loading state", async () => {
  let signal!: AbortSignal;
  fetcher.mockImplementation((_url, init) => new Promise((_resolve, reject) => {
    signal = init.signal;
    signal.addEventListener('abort', () => reject(new DOMException('deadline', 'AbortError')));
  }));
  await render('/subtitle-a');
  await act(async () => { await vi.advanceTimersByTimeAsync(185_000); });
  expect(signal.aborted).toBe(true); expect(loading).toHaveBeenLastCalledWith(false);
  expect(failed).toHaveBeenCalledTimes(1); expect(video.querySelector('track')).toBeNull();
});

it("does not resurrect a revoked Blob when the same subtitle is enabled again", async () => {
  await render('/subtitle-a');
  const old = video.querySelector('track')!.getAttribute('src');
  await render(null);
  expect(blobs.has(old!)).toBe(false);
  const second = deferred<Response>(); fetcher.mockReturnValueOnce(second.promise);
  await render('/subtitle-a');
  expect(video.querySelector('track')).toBeNull();
  await act(async () => { second.resolve(body()); await Promise.resolve(); });
  expect(video.querySelector('track')!.getAttribute('src')).not.toBe(old);
  expect(blobs.size).toBe(1); expect(failed).not.toHaveBeenCalled();
});
