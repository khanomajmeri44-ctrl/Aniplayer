// Our encoder emits muxed audio/video HLS; sidecar subtitles use native tracks.
// Other manifests retain the full engine (alternate audio, embedded subtitles, DRM).
export function usesMuxedTranscodeRuntime(url: string, origin: string): boolean {
  try {
    const parsed = new URL(url, origin);
    return parsed.origin === origin && /^\/api\/transcode\/hls\/[a-f0-9]{64}\/index\.m3u8$/.test(parsed.pathname);
  } catch { return false; }
}

export function preloadMuxedHlsRuntime() { return import("hls.js/light"); }

export function loadHlsRuntime(url: string, origin: string) {
  return usesMuxedTranscodeRuntime(url, origin) ? preloadMuxedHlsRuntime() : import("hls.js");
}
