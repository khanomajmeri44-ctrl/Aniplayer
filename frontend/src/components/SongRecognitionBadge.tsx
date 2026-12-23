import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent, type PointerEvent } from "react";
import { ExternalLink, Music2, X } from "lucide-react";
import type { MessageKey } from "../i18n";
import { useT } from "../i18n";
import type { AcousticSegment } from "../types";
import "./SongRecognitionBadge.css";

export const SONG_BADGE_DEFAULT_DURATION_SEC = 10;
export const SONG_BADGE_MIN_DURATION_SEC = 5;
export const SONG_BADGE_MAX_DURATION_SEC = 60;
export const SONG_BADGE_AUTO_DISMISS_MS = SONG_BADGE_DEFAULT_DURATION_SEC * 1_000;

/** 规范化右上角气泡持续时间(秒): 0=不自动消失, 5..60=指定秒数, 缺省默认 10 秒。 */
export function normalizeSongBadgeDurationSec(value: unknown): number {
  if (value === 0) return 0;
  if (typeof value === "number" && Number.isFinite(value) && value >= SONG_BADGE_MIN_DURATION_SEC) {
    return Math.min(SONG_BADGE_MAX_DURATION_SEC, Math.round(value));
  }
  return SONG_BADGE_DEFAULT_DURATION_SEC;
}

const KIND_LABEL_KEYS: Record<AcousticSegment["kind"], MessageKey> = {
  op: "set.songbadge.kind.op",
  ed: "set.songbadge.kind.ed",
  lyric: "set.songbadge.kind.lyric",
};

export function activeSongSegment(
  segments: readonly AcousticSegment[],
  currentTime: number,
): AcousticSegment | null {
  if (!Number.isFinite(currentTime) || segments.length === 0) return null;
  for (const seg of segments) {
    if (currentTime >= seg.start && currentTime <= seg.end && seg.song?.title) {
      return seg;
    }
  }
  return null;
}

export default function SongRecognitionBadge({
  segments,
  currentTime,
  enabled = true,
  compactTop = false,
  isPlaying = true,
  autoDismissSec,
}: {
  segments: readonly AcousticSegment[];
  currentTime: number;
  enabled?: boolean;
  compactTop?: boolean;
  isPlaying?: boolean;
  autoDismissSec?: number;
}) {
  const [dismissedKey, setDismissedKey] = useState("");
  const t = useT();
  const viewportRef = useRef<HTMLSpanElement>(null);
  const trackRef = useRef<HTMLSpanElement>(null);
  const [marqueeShiftPx, setMarqueeShiftPx] = useState(0);
  const dismissSec = normalizeSongBadgeDurationSec(autoDismissSec);

  const active = useMemo(
    () => (enabled ? activeSongSegment(segments, currentTime) : null),
    [currentTime, enabled, segments],
  );
  const segKey = active ? `${active.kind}:${active.song.song_id}:${Math.round(active.start)}` : "";
  const isVisible = Boolean(active) && dismissedKey !== segKey;

  useEffect(() => {
    if (!active && dismissedKey) {
      setDismissedKey("");
    }
  }, [active, dismissedKey]);

  // 仅在视频真实播放且未设为「不自动消失(0)」时计时自动关闭，避免暂停/缓冲期间悄悄耗尽提示窗口；切换新片段后重新计时。
  useEffect(() => {
    if (!segKey || dismissedKey === segKey || !isPlaying || dismissSec === 0) return;
    const timer = window.setTimeout(() => {
      setDismissedKey(segKey);
    }, dismissSec * 1_000);
    return () => window.clearTimeout(timer);
  }, [segKey, dismissedKey, isPlaying, dismissSec]);

  useLayoutEffect(() => {
    if (!isVisible) {
      setMarqueeShiftPx(0);
      return;
    }
    const viewport = viewportRef.current;
    const track = trackRef.current;
    if (!viewport || !track) return;
    const overflow = Math.ceil(track.scrollWidth - viewport.clientWidth);
    setMarqueeShiftPx(overflow > 2 ? overflow + 14 : 0);
  }, [isVisible, active?.song.title, active?.song.artists]);

  if (!active || !isVisible) return null;

  const stopBubble = (event: MouseEvent | PointerEvent) => {
    event.stopPropagation();
  };

  const fullLabel = active.song.artists
    ? `${active.song.title} · ${active.song.artists}`
    : active.song.title;
  const marqueeDurationSec = Math.max(4.5, Math.min(10, 3.6 + marqueeShiftPx / 28));
  const marqueeStyle = {
    "--song-marquee-shift": marqueeShiftPx > 0 ? `-${marqueeShiftPx}px` : "-18%",
    "--song-marquee-duration": `${marqueeDurationSec.toFixed(2)}s`,
  } as CSSProperties;

  return (
    <aside
      className={`song-liquid-badge${compactTop ? " top-compact" : ""}`}
      role="status"
      aria-label={t("set.songbadge.currentTrackAria", { title: active.song.title })}
      onClick={stopBubble}
      onDoubleClick={stopBubble}
      onPointerDown={stopBubble}
    >
      <span className={`song-liquid-kind ${active.kind}`}>
        <Music2 size={11} />
        {t(KIND_LABEL_KEYS[active.kind])}
      </span>
      <span
        ref={viewportRef}
        className={`song-liquid-meta${marqueeShiftPx > 0 ? " has-overflow" : ""}`}
        title={fullLabel}
      >
        <span
          ref={trackRef}
          className={`song-liquid-marquee-track${marqueeShiftPx > 0 ? " is-overflow" : " is-gentle"}`}
          style={marqueeStyle}
        >
          <span className="song-liquid-title">{active.song.title}</span>
          {active.song.artists && (
            <span className="song-liquid-artist">· {active.song.artists}</span>
          )}
        </span>
      </span>
      {active.song.netease_url && (
        <a
          className="song-liquid-link"
          href={active.song.netease_url}
          target="_blank"
          rel="noopener noreferrer"
          title={t("set.songbadge.viewOnNetease")}
          onClick={stopBubble}
        >
          <span>{t("set.songbadge.neteaseLabel")}</span>
          <ExternalLink size={11} />
        </a>
      )}
      <button
        type="button"
        className="song-liquid-close"
        aria-label={t("set.songbadge.closeAria")}
        onClick={(event) => {
          event.stopPropagation();
          setDismissedKey(segKey);
        }}
      >
        <X size={12} />
      </button>
    </aside>
  );
}
