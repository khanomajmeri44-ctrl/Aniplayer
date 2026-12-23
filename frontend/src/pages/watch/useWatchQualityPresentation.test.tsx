// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useWatchQualityPresentation } from "./useWatchQualityPresentation";
import type { PlaybackMode } from "../../lib/playbackPolicy";

async function settle(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}

let root: Root, host: HTMLDivElement;
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => { await settle(() => root.unmount()); host.remove(); vi.unstubAllGlobals(); });

function video(height: number, ready = 4) {
  const element = document.createElement("video");
  Object.defineProperties(element, { videoHeight: { configurable: true, value: height }, readyState: { configurable: true, value: ready } });
  return element;
}

it("reports decoded output, exposes preparation and locks manual to that output", async () => {
  const media = video(720), changes: unknown[] = [];
  let controls: ReturnType<typeof useWatchQualityPresentation>;
  function Harness({ preparing = false, mode = "auto" }: { preparing?: boolean; mode?: PlaybackMode }) {
    controls = useWatchQualityPresentation(media, mode, preparing, {
      setQuality: height => changes.push(height), setMode: value => changes.push(value),
      readStream: () => ({ isHls: false, pending: false, hls: null, profileId: null }), fallbackHeight: 1080, requestManual: () => Promise.resolve(),
    });
    return <span>{controls.label}</span>;
  }
  await settle(() => root.render(<Harness />));
  expect(host.textContent).toBe("自动 · 720P");
  await act(async () => { await controls!.lockManual(); });
  expect(changes).toEqual([720, "manual"]);
  await settle(() => root.render(<Harness mode="manual" />));
  expect(controls!.alreadyPlaying(1080)).toBe(false);
  expect(controls!.alreadyPlaying(720)).toBe(true);
  await settle(() => root.render(<Harness mode="manual" preparing />));
  expect(host.textContent).toBe("720P · 准备中");
  expect(controls!.alreadyPlaying(720)).toBe(false);
});

it("does not relabel pending or old media as a newly requested resolution", async () => {
  let media = video(0, 0);
  function Harness() {
    const quality = useWatchQualityPresentation(media, "auto", false, { setQuality() {}, setMode() {}, readStream: () => ({ isHls: false, pending: false, hls: null, profileId: null }), fallbackHeight: null, requestManual: () => Promise.resolve() });
    return <span>{quality.label}</span>;
  }
  await settle(() => root.render(<Harness />));
  expect(host.textContent).toBe("自动 · 准备中");
  Object.defineProperties(media, { videoHeight: { value: 1080 }, readyState: { value: 4 } });
  await settle(() => media.dispatchEvent(new Event("loadeddata")));
  expect(host.textContent).toBe("自动 · 1080P");
  const old = media; media = video(480);
  await settle(() => root.render(<Harness />));
  expect(host.textContent).toBe("自动 · 480P");
  await settle(() => old.dispatchEvent(new Event("resize")));
  expect(host.textContent).toBe("自动 · 480P");
  Object.defineProperty(media, "readyState", { value: 0 });
  await settle(() => media.dispatchEvent(new Event("emptied")));
  expect(host.textContent).toBe("自动 · 准备中");
});
