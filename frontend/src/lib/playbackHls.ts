import type Hls from "hls.js";
import { observeHlsPresentation } from "./hlsPresentationStats";
import { createGuardedHlsLoader } from "./hlsRequestGate";
import { usesMuxedTranscodeRuntime } from "./hlsRuntime";
import { parseMeasuredRecipe } from "./qualityEnvelope";

export type PlaybackHlsOptions = {
  url: string;
  origin: string;
  startPosition: number;
  automatic: boolean;
  measuredRecipe?: unknown;
  rateLimited: () => void;
};

/** Automatic playback starts with a bounded forward buffer; the live ABR
 * prefetch policy may raise it after weak-network evidence. */
export const AUTO_MAX_BUFFER_LENGTH = 24;
export const AUTO_MAX_MAX_BUFFER_LENGTH = 30;

function supportsProgressiveFetch(): boolean {
  if (typeof self === "undefined" || !self.fetch || !self.AbortController || !self.ReadableStream || !self.Request) return false;
  try {
    new self.ReadableStream({});
    return true;
  } catch { return false; }
}

/** One owner for watch HLS transport policy; callers wire media/leases/events. */
export function createPlaybackHls(Runtime: typeof Hls, options: PlaybackHlsOptions): Hls {
  const hls = new Runtime({
    autoStartLoad: !(options.automatic && parseMeasuredRecipe(options.measuredRecipe)),
    progressive: usesMuxedTranscodeRuntime(options.url, options.origin) && supportsProgressiveFetch(),
    enableWorker: true,
    startFragPrefetch: true,
    maxBufferLength: options.automatic ? AUTO_MAX_BUFFER_LENGTH : 60,
    maxMaxBufferLength: options.automatic ? AUTO_MAX_MAX_BUFFER_LENGTH : 120,
    backBufferLength: 30,
    // 正在生成的清单显式 EVENT 语义，必须显式给起播点，
    // 避免播放器按 live edge 跳到转码前沿。
    startPosition: options.startPosition,
    // Set before hls.js handles MANIFEST_PARSED and begins its first load.
    startLevel: options.automatic ? 0 : -1,
    // hls.js 1.6 原生加载策略：区分首字节超时与整体预算，
    // 库内负责短重试；外层不再用固定 12 秒清单超时打断有效恢复。
    manifestLoadPolicy: {
      default: {
        maxTimeToFirstByteMs: 10_000,
        maxLoadTimeMs: 24_000,
        timeoutRetry: { maxNumRetry: 4, retryDelayMs: 0, maxRetryDelayMs: 0 },
        errorRetry: { maxNumRetry: 6, retryDelayMs: 1_000, maxRetryDelayMs: 8_000 },
      },
    },
    playlistLoadPolicy: {
      default: {
        maxTimeToFirstByteMs: 10_000,
        maxLoadTimeMs: 24_000,
        timeoutRetry: { maxNumRetry: 4, retryDelayMs: 0, maxRetryDelayMs: 0 },
        errorRetry: { maxNumRetry: 6, retryDelayMs: 1_000, maxRetryDelayMs: 8_000 },
      },
    },
    fragLoadPolicy: {
      default: {
        maxTimeToFirstByteMs: 12_000,
        maxLoadTimeMs: 96_000,
        timeoutRetry: { maxNumRetry: 6, retryDelayMs: 0, maxRetryDelayMs: 0 },
        errorRetry: { maxNumRetry: 8, retryDelayMs: 1_000, maxRetryDelayMs: 8_000 },
      },
    },
  });
  // hls.js selects its streaming Fetch loader inside the constructor and
  // disables progressive mode if a custom loader is supplied there. Wrap the
  // selected instance loader before callers attach media or load the source.
  hls.config.loader = createGuardedHlsLoader(hls.config.loader, 90_000, options.rateLimited);
  observeHlsPresentation(hls, Runtime.Events);
  return hls;
}
