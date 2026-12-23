// @vitest-environment happy-dom
import Hls from "hls.js";
import { expect, it } from "vitest";
import { applyAutoHdFloor } from "./hlsAbr";

it("makes the legacy master's720 tier the actual native ABR minimum without forcing manual mode", () => {
  const hls = new Hls({ autoStartLoad: false });
  Object.defineProperty(hls, "levels", { get: () => [
    { height: 360, bitrate: 500000, maxBitrate: 500000 },
    { height: 720, bitrate: 1600000, maxBitrate: 1600000 },
    { height: 1080, bitrate: 3200000, maxBitrate: 3200000 },
  ] });
  try {
    expect(applyAutoHdFloor(hls, 1080)).toBe(true);
    expect(hls.minAutoLevel).toBe(1);
    expect(hls.autoLevelEnabled).toBe(true);
    expect(hls.currentLevel).toBe(-1);
    applyAutoHdFloor(hls, 480);
    expect(hls.minAutoLevel).toBe(0);
  } finally { hls.destroy(); }
});
