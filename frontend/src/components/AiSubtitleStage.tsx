import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import type { SongSubtitleStyleSettings, SubtitleStyleSettings } from "../types";
import type { AiSubtitleCue } from "../lib/aiSubtitleVtt";
import {
  SUBTITLE_WEIGHT_OPTIONS,
  hexToRgba,
  normalizeSubtitleStyle,
  resolveSongStyle,
  subtitleFontStack,
} from "../lib/subtitleStyle";
import "./AiSubtitleStage.css";

/**
 * Scaled text-shadow matching 1080p reference coordinates so preview and
 * fullscreen/windowed playback render with 1:1 identical stroke/shadow weight.
 */
export function scaledSubtitleTextShadow(
  edgeStyle: SubtitleStyleSettings["edge_style"],
  edgeColor: string,
  edgeOpacity: number,
  edgeWidth: number,
  stageHeight: number,
): string {
  if (edgeStyle === "none" || edgeOpacity <= 0.01 || edgeWidth <= 0) return "none";
  const scale = Math.max(0.22, stageHeight / 1080);
  const w = Math.max(0.5, Math.round(edgeWidth * scale * 100) / 100);
  const diag = Math.round(w * 0.72 * 100) / 100;
  const edge = hexToRgba(edgeColor, edgeOpacity);
  if (edgeStyle === "shadow") {
    const blur = Math.round(w * 2.2 * 100) / 100;
    const drop = Math.round(w * 0.9 * 100) / 100;
    return `0 ${drop}px ${blur}px ${edge}, 0 ${Math.max(0.6, Math.round(scale * 100) / 100)}px ${Math.max(1, Math.round(w * 1.4 * 100) / 100)}px ${edge}`;
  }
  if (edgeStyle === "raised") {
    const hi = `rgba(255, 255, 255, ${Math.min(0.45, Math.round(edgeOpacity * 0.45 * 100) / 100)})`;
    const bevel = Math.max(0.6, Math.round(1.2 * scale * 100) / 100);
    return `-${bevel}px -${bevel}px 0 ${hi}, ${w}px ${w}px ${Math.round(w * 1.4 * 100) / 100}px ${edge}`;
  }
  if (edgeStyle === "depressed") {
    const hi = `rgba(255, 255, 255, ${Math.min(0.4, Math.round(edgeOpacity * 0.4 * 100) / 100)})`;
    const bevel = Math.max(0.6, Math.round(1.2 * scale * 100) / 100);
    return `-${w}px -${w}px ${Math.round(w * 1.2 * 100) / 100}px ${edge}, ${bevel}px ${bevel}px 0 ${hi}`;
  }
  const softDrop = hexToRgba(edgeColor, Math.min(1, edgeOpacity * 0.7));
  return [
    `${w}px 0 0 ${edge}`,
    `-${w}px 0 0 ${edge}`,
    `0 ${w}px 0 ${edge}`,
    `0 -${w}px 0 ${edge}`,
    `${diag}px ${diag}px 0 ${edge}`,
    `-${diag}px ${diag}px 0 ${edge}`,
    `${diag}px -${diag}px 0 ${edge}`,
    `-${diag}px -${diag}px 0 ${edge}`,
    `0 ${Math.round((w + 0.8 * scale) * 100) / 100}px ${Math.round(w * 2 * 100) / 100}px ${softDrop}`,
  ].join(", ");
}

function songPositionStyle(song: SongSubtitleStyleSettings): CSSProperties {
  const offsetX = song.offset_x;
  switch (song.position) {
    case "bottom":
      return { left: `${50 + offsetX}%`, bottom: "6%", transform: "translateX(-50%)", textAlign: "center" };
    case "top-left":
      return { left: `${Math.max(2, 4 + offsetX)}%`, top: "6%", textAlign: "left" };
    case "top-right":
      return { right: `${Math.max(2, 4 - offsetX)}%`, top: "6%", textAlign: "right" };
    case "left-vertical":
      return { left: `${Math.max(1.5, 3.2 + offsetX)}%`, top: "50%", transform: "translateY(-50%)" };
    case "right-vertical":
      return { right: `${Math.max(1.5, 3.2 - offsetX)}%`, top: "50%", transform: "translateY(-50%)" };
    case "top":
    default:
      return { left: `${50 + offsetX}%`, top: "6%", transform: "translateX(-50%)", textAlign: "center" };
  }
}

export function AiSubtitleStage({
  cues,
  style,
  customFontFamily,
  className = "",
  stageHeightOverride,
}: {
  cues: readonly AiSubtitleCue[];
  style: SubtitleStyleSettings;
  customFontFamily?: string;
  className?: string;
  stageHeightOverride?: number;
}) {
  const normalized = useMemo(() => normalizeSubtitleStyle(style), [style]);
  const rootRef = useRef<HTMLDivElement>(null);
  const [measuredHeight, setMeasuredHeight] = useState(stageHeightOverride ?? 360);

  useEffect(() => {
    if (typeof stageHeightOverride === "number" && stageHeightOverride > 0) {
      setMeasuredHeight(stageHeightOverride);
      return;
    }
    const el = rootRef.current;
    if (!el) return;
    const update = () => {
      const h = el.getBoundingClientRect().height;
      if (h > 10) setMeasuredHeight(h);
    };
    update();
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(update);
      observer.observe(el);
      return () => observer.disconnect();
    }
    window.addEventListener("resize", update);
    return () => window.removeEventListener("resize", update);
  }, [stageHeightOverride]);

  const stageHeight = stageHeightOverride && stageHeightOverride > 0 ? stageHeightOverride : measuredHeight;
  const fontFamily = useMemo(() => subtitleFontStack(normalized, customFontFamily), [normalized, customFontFamily]);
  const fontWeight = SUBTITLE_WEIGHT_OPTIONS.find((w) => w.id === normalized.font_weight)?.css || "500";

  // 1080p reference: 100% size_percent = 5.2% of video height (~56px at 1080p, ~14px at 270px preview)
  const dialogueFontPx = Math.max(8, Math.round(stageHeight * 0.052 * (normalized.size_percent / 100) * 100) / 100);
  const dialogueShadow = useMemo(
    () => scaledSubtitleTextShadow(
      normalized.edge_style,
      normalized.edge_color,
      normalized.edge_opacity,
      normalized.edge_width,
      stageHeight,
    ),
    [normalized.edge_style, normalized.edge_color, normalized.edge_opacity, normalized.edge_width, stageHeight],
  );
  const dialogueBg = normalized.bg_opacity <= 0.005 ? "transparent" : hexToRgba(normalized.bg_color, normalized.bg_opacity);
  const dialogueColor = hexToRgba(normalized.text_color, normalized.text_opacity);
  const altColor = hexToRgba("#d8f3ff", normalized.text_opacity);
  const alt2Color = hexToRgba("#ffe9c7", normalized.text_opacity);

  const dialogueCues = useMemo(
    () => cues.filter((c) => c.track === "dialogue" || c.track === "ambient"),
    [cues],
  );
  const songCues = useMemo(
    () => cues.filter((c) => c.track === "op" || c.track === "ed" || c.track === "lyric"),
    [cues],
  );

  const clampedLine = Math.max(8, Math.min(96, normalized.line_percent));
  const dialogueBoxStyle: CSSProperties = {
    left: `${50 + normalized.offset_x}%`,
    top: `${clampedLine}%`,
    fontSize: `${dialogueFontPx}px`,
    fontFamily,
    fontWeight,
    color: dialogueColor,
    backgroundColor: dialogueBg,
    textShadow: dialogueShadow,
    letterSpacing: `${normalized.letter_spacing}em`,
    lineHeight: normalized.line_height,
  };

  return (
    <div ref={rootRef} className={`ani-ai-sub-stage ${className}`.trim()} aria-live="off">
      {songCues.map((cue) => {
        const songKey = cue.track === "ed" ? "ed_style" : cue.track === "lyric" ? "lyric_style" : "op_style";
        const song = resolveSongStyle(normalized, songKey);
        const isVertical = song.position === "left-vertical" || song.position === "right-vertical";
        const songFontPx = Math.max(
          7.5,
          Math.round(stageHeight * 0.044 * (normalized.size_percent / 100) * song.size_scale * 100) / 100,
        );
        const songShadow = scaledSubtitleTextShadow("outline", song.edge_color, 0.96, song.edge_width, stageHeight);
        const songBg = song.bg_opacity <= 0.005 ? "transparent" : hexToRgba(song.bg_color, song.bg_opacity);
        const songStyle: CSSProperties = {
          ...songPositionStyle(song),
          fontSize: `${songFontPx}px`,
          fontFamily,
          fontWeight: "600",
          color: hexToRgba(song.text_color, 1),
          backgroundColor: songBg,
          textShadow: songShadow,
          lineHeight: song.line_spacing,
          letterSpacing: "0.06em",
        };
        return (
          <div
            key={cue.id}
            className={`ani-ai-sub-song ${isVertical ? `is-vertical is-${song.position}` : "is-horizontal"}`}
            data-track={cue.track}
            style={songStyle}
          >
            {cue.src && (
              <span className={`ani-ai-sub-song-src ${song.italic ? "is-italic" : ""}`}>
                {cue.src}
              </span>
            )}
            <span className={`ani-ai-sub-song-zh ${song.italic_translation ? "is-italic" : ""}`}>
              {cue.zh}
            </span>
          </div>
        );
      })}

      {dialogueCues.length > 0 && (
        <div
          className={`ani-ai-sub-dialogue-anchor ${dialogueCues.length > 1 ? "is-multi" : ""}`}
          style={{
            left: dialogueBoxStyle.left,
            top: dialogueBoxStyle.top,
          }}
        >
          {dialogueCues.map((cue) => {
            const cueColor = cue.speaker === "alt"
              ? altColor
              : cue.speaker === "alt2"
                ? alt2Color
                : dialogueColor;
            const cueScale = cue.track === "ambient" ? 0.88 : 1;
            return (
              <div
                key={cue.id}
                className={`ani-ai-sub-dialogue-box ${normalized.italic ? "is-italic" : ""}`}
                data-speaker={cue.speaker}
                style={{
                  fontSize: `${Math.round(dialogueFontPx * cueScale * 100) / 100}px`,
                  fontFamily,
                  fontWeight,
                  color: cueColor,
                  backgroundColor: dialogueBg,
                  textShadow: dialogueShadow,
                  letterSpacing: `${normalized.letter_spacing}em`,
                  lineHeight: normalized.line_height,
                }}
              >
                <span className="ani-ai-sub-line-zh">{cue.zh}</span>
                {cue.src && <span className="ani-ai-sub-line-src">{cue.src}</span>}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
