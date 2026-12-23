import { describe, expect, it } from "vitest";
import { usesMuxedTranscodeRuntime } from "./hlsRuntime";

describe("HLS runtime selection", () => {
  const origin = "https://player.example";
  const path = `/api/transcode/hls/${"a".repeat(64)}/index.m3u8?client_id=browser`;
  it("uses the smaller engine only for the owned muxed encoder protocol", () => {
    expect(usesMuxedTranscodeRuntime(path, origin)).toBe(true);
    expect(usesMuxedTranscodeRuntime(origin + path, origin)).toBe(true);
    expect(usesMuxedTranscodeRuntime("https://elsewhere.example" + path, origin)).toBe(false);
    expect(usesMuxedTranscodeRuntime("/uploads/movie.m3u8", origin)).toBe(false);
    expect(usesMuxedTranscodeRuntime(path.replace("index.m3u8", "audio.m3u8"), origin)).toBe(false);
  });
});
