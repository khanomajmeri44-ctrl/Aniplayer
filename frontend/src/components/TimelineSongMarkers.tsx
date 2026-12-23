import { useLayoutEffect, useMemo, useRef } from "react";
import { tNow } from "../i18n";
import { playbackTimeLabel } from "../lib/playerTimeline";
import type { AcousticTimelineSegment } from "../types";
import "./TimelineSongMarkers.css";

export const TIMELINE_KIND_LABELS: Record<AcousticTimelineSegment["kind"], string> = {
  op: "OP",
  ed: "ED",
  lyric: "剧中曲",
};

/** 渲染期按当前语言解析时间线段落标签（OP/ED 语言中立，剧中曲走目录键）。 */
export function timelineKindLabel(kind: AcousticTimelineSegment["kind"]): string {
  return kind === "lyric" ? tNow("watch.timeline.songMarker") : TIMELINE_KIND_LABELS[kind];
}

export interface PositionedTimelineMarker {
  key: string;
  segment: AcousticTimelineSegment;
  leftPct: number;
  widthPct: number;
  playedPct: number;
}

/**
 * Compute clamped percentage geometry and played/unplayed split for timeline song segments.
 */
export function layoutTimelineSongMarkers(
  segments: readonly AcousticTimelineSegment[],
  duration: number,
  position = 0,
): PositionedTimelineMarker[] {
  if (!Number.isFinite(duration) || duration <= 0 || segments.length === 0) return [];
  const valid = segments
    .filter((seg) => Number.isFinite(seg.start) && Number.isFinite(seg.end) && seg.end > seg.start)
    .slice()
    .sort((a, b) => a.start - b.start);

  const safePos = Number.isFinite(position) ? Math.max(0, position) : 0;
  const placed: PositionedTimelineMarker[] = [];

  for (let i = 0; i < valid.length; i += 1) {
    const seg = valid[i];
    const clampedStart = Math.max(0, Math.min(duration, seg.start));
    const clampedEnd = Math.max(clampedStart, Math.min(duration, seg.end));
    const span = clampedEnd - clampedStart;
    if (span <= 0) continue;
    const leftPct = (clampedStart / duration) * 100;
    const rawWidthPct = (span / duration) * 100;
    const widthPct = Math.min(100 - leftPct, Math.max(0.75, rawWidthPct));
    const playedRatio = Math.max(0, Math.min(1, (safePos - clampedStart) / span));
    placed.push({
      key: `${seg.kind}:${Math.round(seg.start)}:${Math.round(seg.end)}:${i}`,
      segment: seg,
      leftPct,
      widthPct,
      playedPct: playedRatio * 100,
    });
  }
  return placed;
}

export function findTimelineSegmentAt(
  segments: readonly AcousticTimelineSegment[],
  timeSec: number,
): AcousticTimelineSegment | null {
  if (!Number.isFinite(timeSec) || segments.length === 0) return null;
  for (const seg of segments) {
    if (timeSec >= seg.start && timeSec <= seg.end) {
      return seg;
    }
  }
  return null;
}

/**
 * Compute horizontal pixel offset (`left`) for the hover tooltip inside `.seek-track-wrap`
 * so it stays centered over the cursor in the middle of the track and clamps flush against
 * both the left (`0`) and right (`trackWidth - tooltipWidth`) edges without overflowing.
 */
export function computeClampedTooltipLeftPx(
  hoverPct: number,
  trackWidth: number,
  tooltipWidth: number,
  edgeInset = 0,
): number {
  if (!Number.isFinite(trackWidth) || trackWidth <= 0) return 0;
  const safePct = Number.isFinite(hoverPct) ? Math.max(0, Math.min(100, hoverPct)) : 0;
  const safeInset = Number.isFinite(edgeInset) ? Math.max(0, edgeInset) : 0;
  const safeTip = Number.isFinite(tooltipWidth) ? Math.max(0, tooltipWidth) : 0;
  if (safeTip >= trackWidth - 2 * safeInset) {
    return Math.max(0, (trackWidth - safeTip) / 2);
  }
  const maxLeft = Math.max(safeInset, trackWidth - safeInset - safeTip);
  const idealLeft = (safePct / 100) * trackWidth - safeTip / 2;
  return Math.max(safeInset, Math.min(maxLeft, idealLeft));
}

export default function TimelineSongMarkers({
  segments,
  duration,
  position,
  hoverTime,
}: {
  segments: readonly AcousticTimelineSegment[];
  duration: number;
  position: number;
  hoverTime: number | null;
}) {
  const markers = useMemo(
    () => layoutTimelineSongMarkers(segments, duration, position),
    [segments, duration, position],
  );
  const hoveredSeg = useMemo(
    () => (hoverTime !== null ? findTimelineSegmentAt(segments, hoverTime) : null),
    [segments, hoverTime],
  );
  const tooltipRef = useRef<HTMLDivElement | null>(null);

  const hoverPct = hoverTime !== null && duration > 0
    ? Math.max(0, Math.min(100, (hoverTime / duration) * 100))
    : null;

  useLayoutEffect(() => {
    const tip = tooltipRef.current;
    if (!tip || hoverPct === null) return;
    const parent = (tip.offsetParent as HTMLElement | null) ?? tip.parentElement;
    const trackWidth = parent?.clientWidth ?? 0;
    const tipWidth = tip.offsetWidth || tip.getBoundingClientRect().width;
    if (trackWidth <= 0 || tipWidth <= 0) {
      tip.style.left = `${hoverPct.toFixed(2)}%`;
      tip.style.transform = `translateX(-${hoverPct.toFixed(2)}%)`;
      return;
    }
    const leftPx = computeClampedTooltipLeftPx(hoverPct, trackWidth, tipWidth);
    tip.style.left = `${Number(leftPx.toFixed(1))}px`;
    tip.style.transform = "translateX(0)";
  }, [hoverPct, hoveredSeg?.kind, hoveredSeg?.song?.title, hoveredSeg?.song?.artists, hoverTime]);

  if (markers.length === 0 && hoverTime === null) return null;

  return (
    <>
      {markers.length > 0 && (
        <div className="seek-song-markers" aria-hidden="true">
          {markers.map((m) => {
            const isPlayingHere = position >= m.segment.start && position <= m.segment.end;
            const isHoveredHere = hoveredSeg === m.segment;
            const stateClass = m.playedPct >= 99.9
              ? " is-played"
              : m.playedPct <= 0.1
                ? " is-unplayed"
                : " is-partial";
            return (
              <div
                key={m.key}
                className={`seek-song-bar ${m.segment.kind}${stateClass}${isPlayingHere || isHoveredHere ? " is-active" : ""}${isHoveredHere ? " is-hovered" : ""}`}
                style={{ left: `${m.leftPct.toFixed(3)}%`, width: `${m.widthPct.toFixed(3)}%` }}
                data-kind={m.segment.kind}
                data-played-pct={Math.round(m.playedPct)}
              >
                {m.playedPct > 0.1 && (
                  <span
                    className={`seek-song-bar-played ${m.segment.kind}`}
                    style={{ width: `${m.playedPct.toFixed(2)}%` }}
                  />
                )}
              </div>
            );
          })}
        </div>
      )}

      {hoverTime !== null && hoverPct !== null && (
        <div
          ref={tooltipRef}
          className={`seek-hover-tooltip${hoveredSeg ? ` has-song ${hoveredSeg.kind}` : ""}`}
          style={{
            left: `${hoverPct.toFixed(2)}%`,
            transform: `translateX(-${hoverPct.toFixed(2)}%)`,
          }}
          role="tooltip"
        >
          {hoveredSeg && (
            <span className={`seek-hover-kind ${hoveredSeg.kind}`}>
              {timelineKindLabel(hoveredSeg.kind)}
            </span>
          )}
          {hoveredSeg?.song?.title && (
            <span className="seek-hover-song">
              {hoveredSeg.song.title}
              {hoveredSeg.song.artists ? ` · ${hoveredSeg.song.artists}` : ""}
            </span>
          )}
          <span className="seek-hover-time">{playbackTimeLabel(hoverTime)}</span>
        </div>
      )}
    </>
  );
}
