import { useEffect, useState, type RefObject } from "react";
import type Hls from "hls.js";
import type { LoaderStats } from "hls.js";
import { tNow, type TranslateFn } from "../../i18n";

type MediaLoads = Pick<Hls, "inFlightFragments"> & { bandwidthEstimate?: number };

/** 历史哨兵值：仅用于跨文件判定回退；展示文案经 localRoomBufferNotice() 取当前语言。 */
export const LOCAL_ROOM_BUFFER_NOTICE = "本机缓冲中，正在追上房主…";

/** 「本机缓冲中」提示的当前语言文案（调用时取值，供设置点使用）。 */
export function localRoomBufferNotice(): string {
  return tNow("watch.bufferSpeed.localRoomBuffer");
}

/** 结构化判定：roomWaiting 是否为「本机缓冲中」提示（当前语言文案或历史哨兵）。
 * 替代跨文件对 HUD 文本做 === 匹配，非中文语言下判定不失效。 */
export function isLocalRoomBufferNotice(text: string, translate: TranslateFn = tNow): boolean {
  return text === translate("watch.bufferSpeed.localRoomBuffer") || text === LOCAL_ROOM_BUFFER_NOTICE;
}

const MEDIA_RESOURCE_PATTERN = /(?:\/api\/(?:v1\/)?(?:stream|video|transcode)|\/transcode\/|\.(?:ts|m4s|mp4|mkv|webm)(?:$|\?))/i;
const RESOURCE_WINDOW_MS = 4000;

export function formatDownloadRate(bytesPerSecond: number): string {
  const safe = Number.isFinite(bytesPerSecond) ? Math.max(0, bytesPerSecond) : 0;
  return safe >= 1_000_000
    ? `${(safe / 1_000_000).toFixed(1)} MB/s`
    : `${Math.round(safe / 1000)} KB/s`;
}

export function bufferedRangeAt(video: HTMLVideoElement): { start: number; end: number } | null {
  const ranges = video.buffered;
  if (!ranges || ranges.length === 0) return null;
  const now = Number.isFinite(video.currentTime) ? video.currentTime : 0;
  for (let i = 0; i < ranges.length; i += 1) {
    const start = ranges.start(i);
    const end = ranges.end(i);
    if (start <= now + 0.5 && end >= now - 0.5) return { start, end };
  }
  for (let i = 0; i < ranges.length; i += 1) {
    const start = ranges.start(i);
    const end = ranges.end(i);
    if (start >= now - 0.5) return { start, end };
  }
  return null;
}

function matchesMediaResource(entryName: string, activeSrc: string): boolean {
  if (!entryName) return false;
  if (activeSrc && !activeSrc.startsWith("blob:")) {
    const cleanActive = activeSrc.split("#")[0];
    if (entryName === cleanActive || entryName.startsWith(cleanActive)) return true;
  }
  return MEDIA_RESOURCE_PATTERN.test(entryName);
}

export function measureRecentMediaResourceRate(
  activeSrc: string,
  sinceMs: number,
  nowMs: number,
): { bytesPerSecond: number; latestEnd: number } | null {
  if (typeof performance === "undefined" || typeof performance.getEntriesByType !== "function") {
    return null;
  }
  const entries = performance.getEntriesByType("resource") as PerformanceResourceTiming[];
  if (!Array.isArray(entries) || entries.length === 0) return null;
  const windowStart = Math.max(sinceMs, nowMs - RESOURCE_WINDOW_MS);
  let totalBytes = 0;
  let totalDownloadMs = 0;
  let latestEnd = sinceMs;
  for (const entry of entries) {
    if (!entry || !Number.isFinite(entry.responseEnd)) continue;
    if (entry.responseEnd <= windowStart || entry.responseEnd > nowMs + 50) continue;
    if (!matchesMediaResource(entry.name || "", activeSrc)) continue;
    const transfer = Number(entry.transferSize || 0);
    if (!Number.isFinite(transfer) || transfer <= 0) continue;
    const start = entry.responseStart > 0 ? entry.responseStart : entry.startTime;
    const dlMs = Math.max(20, entry.responseEnd - start);
    totalBytes += transfer;
    totalDownloadMs += dlMs;
    if (entry.responseEnd > latestEnd) latestEnd = entry.responseEnd;
  }
  if (totalBytes <= 0 || totalDownloadMs <= 0) return null;
  return { bytesPerSecond: (totalBytes * 1000) / totalDownloadMs, latestEnd };
}

export interface WatchBufferDownloadSpeedProps {
  hlsRef: RefObject<MediaLoads | null>;
  videoRef?: RefObject<HTMLVideoElement | null>;
  fileSizeBytes?: number | null;
  durationSeconds?: number | null;
}

/** Only mounted while the player is waiting for media bytes. */
export function WatchBufferDownloadSpeed({
  hlsRef,
  videoRef,
  fileSizeBytes,
  durationSeconds,
}: WatchBufferDownloadSpeedProps) {
  const [label, setLabel] = useState("");
  useEffect(() => {
    let owner: MediaLoads | null = null;
    let ownerVideoSrc = "";
    let at = performance.now();
    let previous = new Map<LoaderStats, number>();
    let prevBuffered: { start: number; end: number } | null = null;
    let lastResourceEnd = Math.max(0, at - RESOURCE_WINDOW_MS);
    let stalledTicks = 0;
    const tick = () => {
      const hls = hlsRef.current;
      const video = videoRef?.current ?? null;
      const videoSrc = video ? (video.currentSrc || video.src || "") : "";
      const now = performance.now();
      const flights = hls?.inFlightFragments;
      const current = new Map<LoaderStats, number>();
      for (const flight of [flights?.main, flights?.audio]) {
        const stats = flight?.frag?.loader?.stats;
        if (stats && !stats.aborted && stats.loading.end === 0 && Number.isFinite(stats.loaded)) {
          current.set(stats, stats.loaded);
        }
      }
      let bytes = 0;
      if (hls && hls === owner) {
        for (const [stats, loaded] of previous) {
          if (!stats.aborted && stats.loading.end > 0 && stats.loading.end >= at && stats.loading.end <= now) {
            bytes += Math.max(0, stats.loaded - loaded);
          }
        }
        for (const [stats, loaded] of current) {
          const baseline = previous.get(stats) ?? (stats.loading.start >= at ? 0 : loaded);
          bytes += Math.max(0, loaded - baseline);
        }
      }

      const curBuffered = video ? bufferedRangeAt(video) : null;
      let nextLabel = "";

      if (hls) {
        const measured = hls === owner && now > at && (bytes > 0 || current.size > 0);
        if (measured) {
          const bytesPerSecond = (bytes * 1000) / (now - at);
          nextLabel = tNow("watch.bufferSpeed.download", { rate: formatDownloadRate(bytesPerSecond) });
        } else if (hls === owner && now > at) {
          const resourceRate = measureRecentMediaResourceRate(videoSrc, lastResourceEnd, now);
          if (resourceRate) {
            lastResourceEnd = resourceRate.latestEnd;
            nextLabel = tNow("watch.bufferSpeed.download", { rate: formatDownloadRate(resourceRate.bytesPerSecond) });
          } else if (typeof hls.bandwidthEstimate === "number" && Number.isFinite(hls.bandwidthEstimate) && hls.bandwidthEstimate > 0) {
            nextLabel = tNow("watch.bufferSpeed.download", { rate: formatDownloadRate(hls.bandwidthEstimate / 8) });
          } else {
            nextLabel = tNow("watch.bufferSpeed.waitingData");
          }
        } else {
          nextLabel = tNow("watch.bufferSpeed.waitingData");
        }
        stalledTicks = 0;
      } else {
        // 直连 <video src> / 原生 HLS / 客户端转码：依次尝试 ResourceTiming 真实字节速率
        // 与 <video>.buffered 增长 × 码率估算，不再误报「实时速度不可用」。
        const resourceRate = measureRecentMediaResourceRate(videoSrc, lastResourceEnd, now);
        if (resourceRate) {
          lastResourceEnd = resourceRate.latestEnd;
          stalledTicks = 0;
          nextLabel = tNow("watch.bufferSpeed.download", { rate: formatDownloadRate(resourceRate.bytesPerSecond) });
        } else if (video) {
          const sameSource = videoSrc === ownerVideoSrc && now > at;
          const effDuration = durationSeconds && durationSeconds > 0
            ? durationSeconds
            : (Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0);
          const effSize = fileSizeBytes && fileSizeBytes > 0 ? fileSizeBytes : 0;
          const deltaBuffered = sameSource && prevBuffered && curBuffered
            && Math.abs(curBuffered.start - prevBuffered.start) <= 2.0
            ? curBuffered.end - prevBuffered.end
            : 0;
          if (deltaBuffered > 0.05 && effSize > 0 && effDuration > 0) {
            stalledTicks = 0;
            const bytesPerSecond = (deltaBuffered * (effSize / effDuration) * 1000) / (now - at);
            nextLabel = tNow("watch.bufferSpeed.download", { rate: formatDownloadRate(bytesPerSecond) });
          } else if (sameSource && video.networkState === 2) {
            stalledTicks += 1;
            nextLabel = stalledTicks >= 2 ? tNow("watch.bufferSpeed.download", { rate: "0 KB/s" }) : tNow("watch.bufferSpeed.waitingData");
          } else if (videoSrc || video.networkState === 2) {
            stalledTicks = 0;
            nextLabel = tNow("watch.bufferSpeed.waitingData");
          }
        }
      }

      setLabel(nextLabel);
      owner = hls;
      ownerVideoSrc = videoSrc;
      at = now;
      previous = current;
      prevBuffered = curBuffered;
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [hlsRef, videoRef, fileSizeBytes, durationSeconds]);
  return label ? <span> · {label}</span> : null;
}
