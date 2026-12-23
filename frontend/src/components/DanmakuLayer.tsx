import { useEffect, useRef } from "react";
import type Danmaku from "danmaku";
import type { CSSProperties } from "react";
import type { DanmakuComment, DanmakuFontEntry, DanmakuSettings } from "../types";
import { danmakuFontFamily, ensureDanmakuFontFace } from "../lib/danmakuFont";
import { DEFAULT_DANMAKU_SETTINGS, normalizeDanmakuSettings } from "../lib/danmakuSettings";
import { loadDanmakuRuntime } from "../lib/danmakuRuntime";
import { playerMetrics } from "../lib/playerMetrics";

function isWhite(color: string): boolean {
  return ["#fff", "#ffffff", "white", "rgb(255,255,255)", "rgb(255, 255, 255)"].includes(
    String(color || "").trim().toLowerCase(),
  );
}

function applyDensity(comments: DanmakuComment[], density: DanmakuSettings["density"]): DanmakuComment[] {
  const limit = density === "sparse" ? 6 : density === "normal" ? 12 : density === "more" ? 22 : Number.POSITIVE_INFINITY;
  if (!Number.isFinite(limit)) return comments;
  const counts = new Map<number, number>();
  return comments.filter((comment) => {
    const bucket = Math.floor(comment.time);
    const count = counts.get(bucket) || 0;
    counts.set(bucket, count + 1);
    return count < limit;
  });
}

export function toEngineComments(
  comments: DanmakuComment[],
  sourceStartTime: number,
  settingsValue?: Partial<DanmakuSettings>,
  customFont?: DanmakuFontEntry,
) {
  const settings = normalizeDanmakuSettings(settingsValue || DEFAULT_DANMAKU_SETTINGS);
  const fontFamily = danmakuFontFamily(customFont);
  const filtered = applyDensity(comments.filter((comment) => {
    if (comment.mode === "rtl" && !settings.show_scrolling) return false;
    if ((comment.mode === "top" || comment.mode === "bottom") && !settings.show_fixed) return false;
    if (!settings.show_colored && !isWhite(comment.color)) return false;
    return true;
  }), settings.density);
  const minimumSize = Math.round(16 * settings.font_scale);
  const maximumSize = Math.round(28 * settings.font_scale);
  const fontSize = settings.scale_with_screen
    ? `clamp(${minimumSize}px, ${(2 * settings.font_scale).toFixed(2)}vw, ${maximumSize}px)`
    : `${Math.round(24 * settings.font_scale)}px`;
  return filtered
    .map((comment) => ({
      text: comment.text,
      mode: comment.mode,
      time: comment.time - sourceStartTime,
      style: {
        color: comment.color,
        fontSize,
        fontFamily,
        fontWeight: "700",
        lineHeight: "1.25",
        textShadow: "-1px -1px 1px rgba(0,0,0,.8),1px -1px 1px rgba(0,0,0,.8),-1px 1px 1px rgba(0,0,0,.8),1px 1px 1px rgba(0,0,0,.8),0 2px 5px rgba(0,0,0,.65)",
      },
    }))
    .filter((comment) => comment.time >= 0);
}

export default function DanmakuLayer({
  media,
  comments,
  enabled,
  sourceStartTime,
  font,
  settings,
}: {
  media: HTMLVideoElement | null;
  comments: DanmakuComment[];
  enabled: boolean;
  sourceStartTime: number;
  font?: DanmakuFontEntry;
  settings?: Partial<DanmakuSettings>;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const instanceRef = useRef<Danmaku | null>(null);
  const normalizedSettings = normalizeDanmakuSettings(settings);
  const {
    show_scrolling: showScrolling,
    show_fixed: showFixed,
    show_colored: showColored,
    scale_with_screen: scaleWithScreen,
    density,
    font_scale: fontScale,
    speed,
  } = normalizedSettings;

  useEffect(() => {
    ensureDanmakuFontFace(font);
  }, [font]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container || !media || !enabled || comments.length === 0) {
      if (container) container.dataset.engineState = "inactive";
      instanceRef.current?.destroy();
      instanceRef.current = null;
      return;
    }
    let disposed = false;
    container.dataset.engineState = "loading";
    let observer: ResizeObserver | null = null;
    let instance: Danmaku | null = null;
    const normalized = toEngineComments(comments, sourceStartTime, {
      show_scrolling: showScrolling,
      show_fixed: showFixed,
      show_colored: showColored,
      scale_with_screen: scaleWithScreen,
      density,
      font_scale: fontScale,
      speed,
    }, font);
    void loadDanmakuRuntime().then(({ default: DanmakuEngine }) => {
      if (disposed) return;
      instance = new DanmakuEngine({
        container,
        media,
        comments: normalized,
        engine: "dom",
        speed: 150 * speed,
      });
      instanceRef.current = instance;
      observer = new ResizeObserver(() => instance?.resize());
      observer.observe(container);
      container.dataset.engineState = "ready";
      playerMetrics().record("danmaku_engine_ready", comments.length);
    }).catch(() => {
      if (!disposed) {
        container.dataset.engineState = "error";
        playerMetrics().record("danmaku_engine_error");
      }
      // A failed optional overlay must not interrupt video or subtitle playback.
    });
    return () => {
      disposed = true;
      observer?.disconnect();
      instance?.destroy();
      if (instanceRef.current === instance) instanceRef.current = null;
    };
  }, [comments, density, enabled, font, fontScale, media, scaleWithScreen, showColored, showFixed, showScrolling, sourceStartTime, speed]);

  return (
    <div
      ref={containerRef}
      className={`danmaku-layer ${enabled ? "enabled" : ""}`}
      style={{
        "--danmaku-area": `${Math.round(normalizedSettings.display_area * 100)}%`,
        "--danmaku-opacity": normalizedSettings.opacity,
      } as CSSProperties}
      aria-hidden="true"
    />
  );
}
