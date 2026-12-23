import { useEffect, useEffectEvent, useMemo, useRef, useState } from "react";
import type Hls from "hls.js";
import { GlassButton, Modal } from "../../components/Ui";
import { tNow, useT } from "../../i18n";
import type { WatchMessageKey } from "../../i18n/messages/zh-Hans/watch";
import type { PlaybackMode } from "../../lib/playbackPolicy";
import { readHlsPresentation } from "../../lib/hlsPresentationStats";
import { copyText } from "../../lib/clipboard";

/** 统计快照: 只包含真实可得的字段; 原生直连播放没有分片统计, 以
 * nativeSource=true 注明并由 UI 显示诚实子集(禁止假数据)。 */
export interface VideoStatsSnapshot {
  nativeSource: boolean;
  playerType: string;
  resolution: string;
  fps: string;
  mime: string;
  currentBitrate: string;
  bitrateBasis: string;
  /** 当前码率数值(kbps), 供码率曲线绘制; 无数据为 null。 */
  currentBitrateKbps: number | null;
  /** 原始码率: 源文件平均码率 (size×8÷duration); 元数据缺失时 "—"。 */
  sourceBitrate: string;
  audioDataRate: string;
  segments: string;
  droppedFrames: string;
  videoHost: string;
  audioHost: string;
  networkActivity: string;
}

/** hls.js bandwidthEstimate 单位是 bit/s; 转人类可读(修正此前当 kbps 直显
 * 的千倍虚高, 2026-11-04 用户报障「62115666 kbps 估计」)。 */
export function formatBandwidth(bps: number | null | undefined): string {
  if (!bps || !Number.isFinite(bps) || bps <= 0) return "—";
  const kbpsValue = bps / 1000;
  if (kbpsValue >= 1000) return tNow("watch.stats.bwEstimateMbps", { value: (kbpsValue / 1000).toFixed(1) });
  return tNow("watch.stats.bwEstimateKbps", { value: Math.round(kbpsValue) });
}

/** 码率人类可读(输入 kbps): ≥1Mbps 显示 Mbps, 否则整数 kbps。 */
export function formatBitrate(kbps: number | null | undefined): string {
  if (!kbps || !Number.isFinite(kbps) || kbps <= 0) return "—";
  if (kbps >= 1000) return `${(kbps / 1000).toFixed(1)} Mbps`;
  return `${Math.round(kbps)} kbps`;
}

/** 源文件平均码率(kbps) = size 字节 × 8 ÷ duration 秒 ÷ 1000。 */
export function sourceBitrateKbps(source: { size?: number; duration?: number } | null | undefined): number | null {
  const size = Number(source?.size || 0);
  const duration = Number(source?.duration || 0);
  if (!Number.isFinite(size) || size <= 0 || !Number.isFinite(duration) || duration <= 0) return null;
  const value = (size * 8) / duration / 1000;
  return Number.isFinite(value) && value > 0 ? value : null;
}

/** The active fragment, manifest and source file report different rates. */
export function buildSnapshot(
  video: HTMLVideoElement,
  hls: Hls | null,
  sample: { fpsValue: number | null },
  source?: StatsSource | null,
): VideoStatsSnapshot {
  const quality = video.getVideoPlaybackQuality?.();
  const level = hls && hls.currentLevel >= 0 ? hls.levels?.[hls.currentLevel] ?? null : null;
  const hostOf = (url: string | null | undefined): string => {
    if (!url) return "—";
    try { return new URL(url, window.location.href).host; } catch { return "—"; }
  };
  const sourceKbps = sourceBitrateKbps(source);
  const presentation = hls ? readHlsPresentation(hls) : null;
  const fragmentKbps = presentation?.bitrate ? presentation.bitrate / 1000 : null;
  const levelKbps = level && Number.isFinite(level.bitrate) && level.bitrate > 0 ? level.bitrate / 1000 : null;
  const nativeHls = !hls && /\.m3u8(?:[?#]|$)/i.test(video.currentSrc);
  const direct = !hls && !nativeHls;
  const currentKbps = fragmentKbps ?? levelKbps ?? (direct ? sourceKbps : null);
  const bitrateBasis = fragmentKbps ? tNow("watch.stats.basisFragment") : levelKbps ? tNow("watch.stats.basisManifest") : direct && sourceKbps ? tNow("watch.stats.basisSource") : "";
  const audioTrack = hls?.audioTracks?.[hls.audioTrack];
  const singleLevel = hls?.levels.length === 1;
  const videoCodec = level?.videoCodec || (singleLevel ? presentation?.videoCodec : "") || "";
  const audioCodec = (audioTrack ? presentation?.audioCodec : level?.audioCodec)
    || (singleLevel ? presentation?.audioCodec : "") || (direct ? source?.audioCodec : "") || "";
  // /api/video 直连地址没有扩展名: 旧实现会把 "/api/video" 当扩展名直显。
  const nativeMime = (): string => {
    try {
      const pathname = new URL(video.currentSrc || "", window.location.href).pathname;
      const extension = pathname.split(".").pop() || "";
      return /^[a-z0-9]{1,5}$/i.test(extension) ? extension.toUpperCase() : "—";
    } catch { return "—"; }
  };
  return {
    nativeSource: direct,
    playerType: hls ? tNow("watch.stats.playerHlsJs") : nativeHls ? tNow("watch.stats.playerNativeHls") : tNow("watch.stats.playerDirect"),
    resolution: video.videoWidth && video.videoHeight ? `${video.videoWidth} × ${video.videoHeight}` : "—",
    fps: sample.fpsValue != null && sample.fpsValue >= 0
      ? tNow("watch.stats.fpsWithRate", { fps: Math.round(sample.fpsValue), frames: quality?.totalVideoFrames ?? 0 })
      : tNow("watch.stats.fpsFrames", { frames: quality?.totalVideoFrames ?? 0 }),
    mime: hls
      ? `application/vnd.apple.mpegurl${videoCodec ? `; codecs="${videoCodec}${audioCodec ? `,${audioCodec}` : ""}"` : ""}`
      : nativeHls ? "application/vnd.apple.mpegurl" : nativeMime(),
    currentBitrate: formatBitrate(currentKbps),
    bitrateBasis,
    currentBitrateKbps: currentKbps != null && Number.isFinite(currentKbps) ? Math.round(currentKbps) : null,
    sourceBitrate: formatBitrate(sourceKbps),
    // 无可靠的每流音频码率字段: 诚实显示编码名或 "—", 不硬编码凑数。
    audioDataRate: audioCodec || "—",
    segments: hls
      ? (hls.currentLevel >= 0
        ? tNow("watch.stats.segmentsPlaying", { count: hls.levels.length, level: hls.currentLevel })
        : tNow("watch.stats.segmentsWaiting", { count: hls.levels.length }))
      : "—",
    droppedFrames: quality ? `${quality.droppedVideoFrames} / ${quality.totalVideoFrames}` : "—",
    videoHost: hls ? hostOf(level?.uri || hls.url) : hostOf(video.currentSrc),
    audioHost: audioTrack?.url ? hostOf(audioTrack.url) : audioCodec ? hostOf(level?.uri || hls?.url || video.currentSrc) : "—",
    networkActivity: hls ? formatBandwidth(hls.bandwidthEstimate) : "—",
  };
}

type StatsSource = { size?: number; duration?: number; audioCodec?: string };
const BITRATE_WINDOW = 60;
const MODE_LABELS: Record<PlaybackMode, WatchMessageKey> = {
  auto: "watch.stats.modeAuto", manual: "watch.stats.modeManual", original: "watch.stats.modeOriginal", "data-saver": "watch.stats.modeDataSaver",
};

/** 视频统计信息弹窗: 1Hz 采样 + 当前码率曲线(canvas) + 日志 Copy/Download。
 * 2026-11-06: 删除 Speed 实时速率项(与 Network Activity 语义重复, 且跨 hls
 * 实例重建时字节差分会污染), 改为「当前码率/原始码率」对照。 */
export function VideoStatsPanel({ getVideo, getHls, source, mode, onClose }: {
  getVideo: () => HTMLVideoElement | null;
  getHls: () => Hls | null;
  source?: StatsSource | null;
  mode?: PlaybackMode;
  onClose: () => void;
}) {
  const t = useT();
  const [snapshot, setSnapshot] = useState<VideoStatsSnapshot | null>(null);
  const [logLines, setLogLines] = useState<string[]>([]);
  const bitrateHistoryRef = useRef<number[]>([]);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const previousRef = useRef<{ at: number; frames: number | null; video: HTMLVideoElement; hls: Hls | null; url: string } | null>(null);

  const tick = useEffectEvent(() => {
    const video = getVideo();
    if (!video) return;
    const hls = getHls();
    const now = Date.now(); // 1Hz 采样, Date 精度足够且受测试假时钟控制
    const old = previousRef.current;
    const previous = old?.video === video && old.hls === hls && old.url === video.currentSrc ? old : null;
    if (!previous) bitrateHistoryRef.current = [];
    const msDelta = previous ? now - previous.at : 0;
    const frames = video.getVideoPlaybackQuality?.().totalVideoFrames ?? null;
    const fpsValue = previous && frames != null && previous.frames != null && frames >= previous.frames && msDelta > 0
      ? ((frames - previous.frames) * 1000) / msDelta
      : null;
    previousRef.current = { at: now, frames, video, hls, url: video.currentSrc };
    const next = buildSnapshot(video, hls, { fpsValue: fpsValue != null && Number.isFinite(fpsValue) ? fpsValue : null }, source);
    setSnapshot(next);
    const history = bitrateHistoryRef.current;
    if (next.currentBitrateKbps != null) history.push(next.currentBitrateKbps);
    if (history.length > BITRATE_WINDOW) history.shift();
    setLogLines((lines) => [...lines.slice(-199),
      tNow("watch.stats.logLine", { time: new Date().toLocaleTimeString(), resolution: next.resolution, bitrate: next.currentBitrate, frames: next.droppedFrames })]);
    const canvas = canvasRef.current;
    const context = canvas?.getContext("2d");
    if (canvas && context) {
      const { width, height } = canvas;
      context.clearRect(0, 0, width, height);
      const peak = Math.max(1, ...history);
      context.strokeStyle = getComputedStyle(canvas).getPropertyValue("--accent").trim() || "#7aa2f7";
      context.lineWidth = 1.5;
      context.beginPath();
      history.forEach((value, index) => {
        const x = (index / Math.max(1, BITRATE_WINDOW - 1)) * width;
        const y = height - (value / peak) * (height - 6) - 3;
        if (index === 0) { context.moveTo(x, y); context.lineTo(x + 1, y); } else context.lineTo(x, y);
      });
      context.stroke();
    }
  });
  useEffect(() => {
    tick();
    const timer = window.setInterval(() => tick(), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const diagnostics = useMemo(() => {
    if (!snapshot) return "";
    const lines = [
      `Player Type: ${snapshot.playerType}`,
      `${tNow("watch.stats.labelMode")}: ${mode ? tNow(MODE_LABELS[mode]) : "—"}`,
      `Resolution: ${snapshot.resolution}`,
      `Mime: ${snapshot.mime}`,
      `${tNow("watch.stats.labelCurrentBitrate")}: ${snapshot.currentBitrate}${snapshot.bitrateBasis ? `（${snapshot.bitrateBasis}）` : ""}`,
      `${tNow("watch.stats.labelSourceBitrate")}: ${snapshot.sourceBitrate}`,
      `Audio: ${snapshot.audioDataRate}`,
      `Segments: ${snapshot.segments}`,
      `Dropped Frames: ${snapshot.droppedFrames}`,
      `FPS: ${snapshot.fps}`,
      `Video Host: ${snapshot.videoHost}`,
      `Audio Host: ${snapshot.audioHost}`,
      `Network Activity: ${snapshot.networkActivity}`,
      "",
      "Log:",
      ...logLines,
    ];
    return lines.join("\n");
  }, [snapshot, logLines, mode]);

  const downloadLog = () => {
    const blob = new Blob([diagnostics], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `player-stats-${Date.now()}.txt`;
    anchor.click();
    URL.revokeObjectURL(url);
  };

  return <Modal title={t("watch.stats.title")} onClose={onClose} wide>
    <div className="fx-panel">
      {snapshot?.nativeSource && <p className="fx-note">{t("watch.stats.nativeNote")}</p>}
      <div className="stats-grid">
        {[["Mime Type", snapshot?.mime], ["Player Type", snapshot?.playerType], ["Resolution", snapshot?.resolution],
          ["FPS", snapshot?.fps], [t("watch.stats.labelMode"), mode ? t(MODE_LABELS[mode]) : "—"],
          [t("watch.stats.labelCurrentBitrate"), snapshot?.bitrateBasis ? `${snapshot.currentBitrate}（${snapshot.bitrateBasis}）` : snapshot?.currentBitrate],
          [t("watch.stats.labelSourceBitrate"), snapshot?.sourceBitrate],
          [t("watch.stats.labelAudioCodec"), snapshot?.audioDataRate], [t("watch.stats.labelVariants"), snapshot?.segments], ["Dropped Frames", snapshot?.droppedFrames],
          ["Video Host", snapshot?.videoHost], ["Audio Host", snapshot?.audioHost],
          [t("watch.stats.labelBandwidth"), snapshot?.networkActivity]].map(([label, value]) => (
          <div className="stats-row" key={String(label)}><span>{label}</span><span>{value ?? "—"}</span></div>
        ))}
      </div>
      {snapshot && snapshot.currentBitrateKbps == null && <p className="fx-note">{t("watch.stats.noBitrateSamples")}</p>}
      <canvas ref={canvasRef} className="stats-canvas" aria-label={t("watch.stats.bitrateCurveAria")} />
      <div className="stats-log" data-testid="stats-log">{logLines.slice(-8).join("\n") || t("watch.stats.sampling")}</div>
      <div className="sheet-actions">
        <GlassButton onClick={async () => { await copyText(diagnostics); }}>{t("watch.stats.copyLog")}</GlassButton>
        <GlassButton onClick={downloadLog}>{t("watch.stats.downloadLog")}</GlassButton>
        <GlassButton className="primary" onClick={onClose}>{t("watch.common.close")}</GlassButton>
      </div>
    </div>
  </Modal>;
}
