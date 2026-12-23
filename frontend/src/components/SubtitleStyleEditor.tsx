import { SettingsHint } from "./SettingsHint";
import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Captions, ChevronDown, ChevronUp, Music, RotateCcw, SlidersHorizontal, Sparkles, Sun, Moon } from "lucide-react";
import type { MessageKey } from "../i18n";
import { useT } from "../i18n";
import { endpoints } from "../lib/api";
import type { AiSubtitleCue } from "../lib/aiSubtitleVtt";
import { AiSubtitleStage } from "./AiSubtitleStage";
import { rangeCommitHandlers } from "../lib/playerRuntime";
import {
  applySubtitlePreset,
  DEFAULT_SUBTITLE_STYLE,
  ensureSubtitleFontFace,
  loadLocalSubtitleStyle,
  normalizeHexColor,
  normalizeSubtitleStyle,
  resetSongStyle,
  resolveSongStyle,
  saveLocalSubtitleStyle,
  SONG_POSITION_OPTIONS,
  SONG_STYLE_PRESETS,
  songStyleCssVars,
  SUBTITLE_BG_COLOR_SWATCHES,
  SUBTITLE_EDGE_COLOR_SWATCHES,
  SUBTITLE_EDGE_OPTIONS,
  SUBTITLE_FONT_PRESETS,
  SUBTITLE_STYLE_PRESETS,
  SUBTITLE_TEXT_COLOR_SWATCHES,
  SUBTITLE_WEIGHT_OPTIONS,
  subtitleStyleCssVars,
  updateSongStyleField,
  updateSubtitleStyleField,
} from "../lib/subtitleStyle";
import type {
  DanmakuFontEntry,
  Preferences,
  SongSubtitleStyleSettings,
  SongSubtitleTrackKey,
  SubtitleStyleSettings,
} from "../types";
import "./SubtitleStyleEditor.css";

type SectionTab = "layout" | "text" | "box";
type TargetTrack = "dialogue" | SongSubtitleTrackKey;
type PreviewScene = "dialogue" | "multi" | "op" | "ed" | "lyric";
type BackdropMode = "dark" | "bright" | "neon";

const TRACK_LABELS: ReadonlyArray<{ id: TargetTrack; labelKey: MessageKey; preview: PreviewScene }> = [
  { id: "dialogue", labelKey: "set.substyle.trackDialogue", preview: "dialogue" },
  { id: "op_style", labelKey: "set.substyle.trackOp", preview: "op" },
  { id: "ed_style", labelKey: "set.substyle.trackEd", preview: "ed" },
  { id: "lyric_style", labelKey: "set.substyle.trackLyric", preview: "lyric" },
];

const SONG_PREVIEW_SAMPLES: Record<SongSubtitleTrackKey, { badgeKey: MessageKey; cnKey: MessageKey; srcKey: MessageKey; time: string }> = {
  op_style: {
    badgeKey: "set.substyle.trackOp",
    cnKey: "set.substyle.sampleOpCn",
    srcKey: "set.substyle.sampleOpSrc",
    time: "01:18 / 23:40",
  },
  ed_style: {
    badgeKey: "set.substyle.trackEd",
    cnKey: "set.substyle.sampleEdCn",
    srcKey: "set.substyle.sampleEdSrc",
    time: "22:08 / 23:40",
  },
  lyric_style: {
    badgeKey: "set.substyle.trackLyric",
    cnKey: "set.substyle.sampleLyricCn",
    srcKey: "set.substyle.sampleLyricSrc",
    time: "16:45 / 23:40",
  },
};

function ColorPickerRow({
  label,
  value,
  swatches,
  onChange,
}: {
  label: string;
  value: string;
  swatches: ReadonlyArray<{ hex: string; label: MessageKey }>;
  onChange: (hex: string) => void;
}) {
  const [hexDraft, setHexDraft] = useState(value);
  const t = useT();
  useEffect(() => { setHexDraft(value); }, [value]);

  const commitHex = (input: string) => {
    const normalized = normalizeHexColor(input, value);
    setHexDraft(normalized);
    if (normalized !== value) onChange(normalized);
  };

  return (
    <div className="sub-style-section">
      <div className="sub-style-field-label">
        <span>{label}</span>
        <span>{value}</span>
      </div>
      <div className="sub-style-swatches">
        {swatches.map((swatch) => (
          <button
            key={swatch.hex}
            type="button"
            className={`sub-style-swatch${value.toUpperCase() === swatch.hex.toUpperCase() ? " active" : ""}`}
            style={{ backgroundColor: swatch.hex }}
            title={`${t(swatch.label)} (${swatch.hex})`}
            aria-label={t("set.substyle.swatchAria", { label, swatch: t(swatch.label) })}
            onClick={() => onChange(swatch.hex)}
          />
        ))}
        <label className="sub-style-color-input" title={t("set.substyle.freePick")}>
          <input
            type="color"
            value={value}
            aria-label={t("set.substyle.freePickAria", { label })}
            onChange={(event) => onChange(event.target.value.toUpperCase())}
          />
          <input
            type="text"
            className="sub-style-color-hex"
            value={hexDraft}
            maxLength={7}
            aria-label={t("set.substyle.hexAria", { label })}
            onChange={(event) => setHexDraft(event.target.value)}
            onBlur={(event) => commitHex(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") commitHex((event.target as HTMLInputElement).value);
            }}
          />
        </label>
      </div>
    </div>
  );
}

export function SubtitleStyleEditor({
  style,
  onChange,
  onReset,
  variant = "compact",
  fonts = [],
  onRequestFonts,
  offset,
  onOffset,
  onCommitLine,
  onCommitSize,
}: {
  style: SubtitleStyleSettings;
  onChange: (next: SubtitleStyleSettings) => void;
  onReset: () => void;
  variant?: "compact" | "card";
  fonts?: DanmakuFontEntry[];
  onRequestFonts?: () => void;
  offset?: number;
  onOffset?: (value: number) => void;
  onCommitLine?: (value: number) => void;
  onCommitSize?: (value: number) => void;
}) {
  const [backdrop, setBackdrop] = useState<BackdropMode>("dark");
  const t = useT();
  const [targetTrack, setTargetTrack] = useState<TargetTrack>("dialogue");
  const [previewScene, setPreviewScene] = useState<PreviewScene>("dialogue");
  const [tab, setTab] = useState<SectionTab>("text");
  const [expanded, setExpanded] = useState(variant === "card");
  const [draftOffset, setDraftOffset] = useState(offset ?? 0);
  const [draftLine, setDraftLine] = useState(style.line_percent);
  const [draftOffsetX, setDraftOffsetX] = useState(style.offset_x);
  const [draftSize, setDraftSize] = useState(style.size_percent);

  useEffect(() => { setDraftOffset(offset ?? 0); }, [offset]);
  useEffect(() => { setDraftLine(style.line_percent); }, [style.line_percent]);
  useEffect(() => { setDraftOffsetX(style.offset_x); }, [style.offset_x]);
  useEffect(() => { setDraftSize(style.size_percent); }, [style.size_percent]);
  useEffect(() => {
    if (expanded && onRequestFonts) onRequestFonts();
  }, [expanded, onRequestFonts]);

  const selectedServerFont = useMemo(
    () => fonts.find((item) => item.id === style.font_id),
    [fonts, style.font_id],
  );
  const customFamily = useMemo(
    () => ensureSubtitleFontFace(selectedServerFont),
    [selectedServerFont],
  );
  const previewStyle = useMemo(
    () => normalizeSubtitleStyle({ ...style, line_percent: draftLine, offset_x: draftOffsetX, size_percent: draftSize }),
    [style, draftLine, draftOffsetX, draftSize],
  );
  const previewVars = useMemo(
    () => subtitleStyleCssVars(previewStyle, customFamily),
    [previewStyle, customFamily],
  );
  const activeSongKey: SongSubtitleTrackKey = previewScene === "op"
    ? "op_style"
    : previewScene === "ed"
      ? "ed_style"
      : "lyric_style";
  const previewSongStyle = useMemo(
    () => resolveSongStyle(previewStyle, activeSongKey),
    [previewStyle, activeSongKey],
  );
  const previewSongVars = useMemo(
    () => songStyleCssVars(previewSongStyle, previewStyle, customFamily),
    [previewSongStyle, previewStyle, customFamily],
  );

  const songPositionMeta = SONG_POSITION_OPTIONS.find((item) => item.id === previewSongStyle.position) || SONG_POSITION_OPTIONS[0];
  const previewCues = useMemo<AiSubtitleCue[]>(() => {
    const out: AiSubtitleCue[] = [];
    if (previewScene === "op" || previewScene === "ed" || previewScene === "lyric") {
      const sample = SONG_PREVIEW_SAMPLES[activeSongKey];
      out.push({
        id: `preview-song-${previewScene}`,
        start: 0,
        end: 10,
        track: previewScene,
        speaker: "primary",
        zh: t(sample.cnKey),
        src: t(sample.srcKey),
      });
    }
    if (previewScene === "multi") {
      out.push(
        {
          id: "preview-multi-1",
          start: 0,
          end: 10,
          track: "dialogue",
          speaker: "primary",
          zh: t("set.substyle.sampleMulti1Zh"),
          src: t("set.substyle.sampleMulti1Src"),
        },
        {
          id: "preview-multi-2",
          start: 0,
          end: 10,
          track: "dialogue",
          speaker: "alt",
          zh: t("set.substyle.sampleMulti2Zh"),
          src: t("set.substyle.sampleMulti2Src"),
        },
      );
    } else if (
      previewScene === "dialogue"
      || ((previewScene === "op" || previewScene === "lyric") && previewSongStyle.position !== "bottom")
    ) {
      out.push({
        id: "preview-dialogue-1",
        start: 0,
        end: 10,
        track: "dialogue",
        speaker: "primary",
        zh: t("set.substyle.sampleDialogueZh"),
        src: t("set.substyle.sampleDialogueSrc"),
      });
    }
    return out;
  }, [t, activeSongKey, previewScene, previewSongStyle.position]);
  const formatOffsetX = (value: number) => (Math.abs(value) < 0.5 ? t("set.substyle.centered") : `${value > 0 ? "+" : ""}${Math.round(value)}%`);

  const patch = (partial: Partial<SubtitleStyleSettings>) => {
    onChange(updateSubtitleStyleField(style, partial));
  };

  const selectTrack = (nextTrack: TargetTrack) => {
    setTargetTrack(nextTrack);
    const meta = TRACK_LABELS.find((item) => item.id === nextTrack);
    if (meta) setPreviewScene(meta.preview);
  };

  const editingSongKey: SongSubtitleTrackKey | null = targetTrack === "dialogue" ? null : targetTrack;
  const editingSong: SongSubtitleStyleSettings | null = editingSongKey ? resolveSongStyle(style, editingSongKey) : null;

  const patchSong = (partial: Partial<SongSubtitleStyleSettings>) => {
    if (!editingSongKey) return;
    onChange(updateSongStyleField(style, editingSongKey, partial));
  };

  const edgeOption = SUBTITLE_EDGE_OPTIONS.find((item) => item.id === previewStyle.edge_style);
  const edgeLabel = edgeOption ? t(edgeOption.label) : t("set.substyle.edge3d");
  const songOffsetBadge = Math.abs(previewSongStyle.offset_x) >= 0.5 ? t("set.substyle.offsetBadge", { value: formatOffsetX(previewSongStyle.offset_x) }) : "";
  const dialogueOffsetBadge = Math.abs(draftOffsetX) >= 0.5 ? t("set.substyle.offsetBadge", { value: formatOffsetX(draftOffsetX) }) : "";
  const summaryText = previewScene === "op" || previewScene === "ed" || previewScene === "lyric"
    ? t("set.substyle.summarySong", { badge: t(SONG_PREVIEW_SAMPLES[activeSongKey].badgeKey), position: t(songPositionMeta.shortLabel), offset: songOffsetBadge, percent: Math.round(previewSongStyle.size_scale * 100) })
    : t("set.substyle.summaryDialogue", { size: draftSize, line: draftLine, offset: dialogueOffsetBadge, edge: edgeLabel, bg: previewStyle.bg_opacity > 0.01 ? t("set.substyle.bgSuffix", { percent: Math.round(previewStyle.bg_opacity * 100) }) : "" });
  const timeText = previewScene === "op" || previewScene === "ed" || previewScene === "lyric"
    ? SONG_PREVIEW_SAMPLES[activeSongKey].time
    : "14:22 / 23:40";

  const layoutControls = (
    <div className="sub-style-section">
      {typeof offset === "number" && onOffset && (
        <label className="sub-style-slider">
          <span>{t("set.substyle.timeOffset")}</span>
          <input
            type="range"
            min={-5}
            max={5}
            step={0.1}
            value={draftOffset}
            onChange={(event) => setDraftOffset(Number(event.target.value))}
            {...rangeCommitHandlers(() => draftOffset, (value) => { if (value !== offset) onOffset(value); })}
          />
          <b>{draftOffset >= 0 ? `+${draftOffset.toFixed(1)}` : draftOffset.toFixed(1)}s</b>
        </label>
      )}
      <label className="sub-style-slider">
        <span>{t("set.substyle.verticalPosition")}</span>
        <input
          type="range"
          min={10}
          max={95}
          step={1}
          value={draftLine}
          onChange={(event) => setDraftLine(Number(event.target.value))}
          {...rangeCommitHandlers(() => draftLine, (value) => {
            if (value !== style.line_percent) {
              patch({ line_percent: value });
              onCommitLine?.(value);
            }
          })}
        />
        <b>{draftLine}%</b>
      </label>
      <label className="sub-style-slider">
        <span>{t("set.substyle.horizontalOffset")}</span>
        <input
          type="range"
          min={-40}
          max={40}
          step={1}
          value={draftOffsetX}
          aria-label={t("set.substyle.subtitleOffsetAria")}
          onChange={(event) => setDraftOffsetX(Number(event.target.value))}
          {...rangeCommitHandlers(() => draftOffsetX, (value) => {
            if (value !== style.offset_x) {
              patch({ offset_x: value });
            }
          })}
        />
        <b>{formatOffsetX(draftOffsetX)}</b>
      </label>
      <label className="sub-style-slider">
        <span>{t("set.substyle.sizeRatio")}</span>
        <input
          type="range"
          min={55}
          max={200}
          step={5}
          value={draftSize}
          onChange={(event) => setDraftSize(Number(event.target.value))}
          {...rangeCommitHandlers(() => draftSize, (value) => {
            if (value !== style.size_percent) {
              patch({ size_percent: value });
              onCommitSize?.(value);
            }
          })}
        />
        <b>{draftSize}%</b>
      </label>
      <div className="sub-style-field-label"><span>{t("set.substyle.fontLabel")}</span></div>
      <select
        className="sub-style-select"
        aria-label={t("set.substyle.fontLabel")}
        value={style.font_id ? `server:${style.font_id}` : `preset:${style.font_preset}`}
        onChange={(event) => {
          const val = event.target.value;
          if (val.startsWith("server:")) {
            patch({ font_id: val.slice("server:".length) });
          } else {
            patch({ font_id: "", font_preset: val.slice("preset:".length) as SubtitleStyleSettings["font_preset"] });
          }
        }}
      >
        <optgroup label={t("set.substyle.builtinFonts")}>
          {SUBTITLE_FONT_PRESETS.map((item) => (
            <option key={item.id} value={`preset:${item.id}`}>{t(item.label)}</option>
          ))}
        </optgroup>
        {fonts.length > 0 && (
          <optgroup label={t("set.substyle.serverFonts")}>
            {fonts.map((font) => (
              <option key={font.id} value={`server:${font.id}`}>{font.family || font.name}</option>
            ))}
          </optgroup>
        )}
      </select>
      <div className="sub-style-field-label"><span>{t("set.substyle.weightLabel")}</span></div>
      <div className="sub-style-presets">
        {SUBTITLE_WEIGHT_OPTIONS.map((opt) => (
          <button
            key={opt.id}
            type="button"
            className={`sub-style-chip${style.font_weight === opt.id ? " active" : ""}`}
            onClick={() => patch({ font_weight: opt.id })}
          >
            {t(opt.label)}
          </button>
        ))}
        <button
          type="button"
          className={`sub-style-chip${style.italic ? " active" : ""}`}
          aria-pressed={style.italic}
          onClick={() => patch({ italic: !style.italic })}
        >
          {t("set.substyle.italicToggle", { state: style.italic ? t("set.substyle.on") : t("set.substyle.off") })}
        </button>
      </div>
      <label className="sub-style-slider">
        <span>{t("set.substyle.letterSpacing")}</span>
        <input
          type="range"
          min={-0.05}
          max={0.25}
          step={0.01}
          value={style.letter_spacing}
          onChange={(event) => patch({ letter_spacing: Number(event.target.value) })}
        />
        <b>{style.letter_spacing.toFixed(2)}em</b>
      </label>
      <label className="sub-style-slider">
        <span>{t("set.substyle.lineHeight")}</span>
        <input
          type="range"
          min={1.1}
          max={1.8}
          step={0.05}
          value={style.line_height}
          onChange={(event) => patch({ line_height: Number(event.target.value) })}
        />
        <b>{style.line_height.toFixed(2)}</b>
      </label>
    </div>
  );

  const textAndEdgeControls = (
    <div className="sub-style-section">
      <ColorPickerRow
        label={t("set.substyle.textColor")}
        value={style.text_color}
        swatches={SUBTITLE_TEXT_COLOR_SWATCHES}
        onChange={(hex) => patch({ text_color: hex })}
      />
      <label className="sub-style-slider">
        <span>{t("set.substyle.textOpacity")}</span>
        <input
          type="range"
          min={0.35}
          max={1}
          step={0.05}
          value={style.text_opacity}
          onChange={(event) => patch({ text_opacity: Number(event.target.value) })}
        />
        <b>{Math.round(style.text_opacity * 100)}%</b>
      </label>
      <div className="sub-style-field-label"><span>{t("set.substyle.edgeSection")}</span></div>
      <div className="sub-style-presets">
        {SUBTITLE_EDGE_OPTIONS.map((opt) => (
          <button
            key={opt.id}
            type="button"
            className={`sub-style-chip${style.edge_style === opt.id ? " active" : ""}`}
            onClick={() => patch({ edge_style: opt.id })}
          >
            {t(opt.label)}
          </button>
        ))}
      </div>
      {style.edge_style !== "none" && (
        <>
          <ColorPickerRow
            label={t("set.substyle.edgeColor")}
            value={style.edge_color}
            swatches={SUBTITLE_EDGE_COLOR_SWATCHES}
            onChange={(hex) => patch({ edge_color: hex })}
          />
          <label className="sub-style-slider">
            <span>{t("set.substyle.edgeWidth")}</span>
            <input
              type="range"
              min={0.5}
              max={4}
              step={0.1}
              value={style.edge_width}
              onChange={(event) => patch({ edge_width: Number(event.target.value) })}
            />
            <b>{style.edge_width.toFixed(1)}px</b>
          </label>
          <label className="sub-style-slider">
            <span>{t("set.substyle.edgeStrength")}</span>
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={style.edge_opacity}
              onChange={(event) => patch({ edge_opacity: Number(event.target.value) })}
            />
            <b>{Math.round(style.edge_opacity * 100)}%</b>
          </label>
        </>
      )}
    </div>
  );

  const backgroundControls = (
    <div className="sub-style-section">
      <ColorPickerRow
        label={t("set.substyle.bgColor")}
        value={style.bg_color}
        swatches={SUBTITLE_BG_COLOR_SWATCHES}
        onChange={(hex) => patch({ bg_color: hex, bg_opacity: style.bg_opacity === 0 ? 0.55 : style.bg_opacity })}
      />
      <label className="sub-style-slider">
        <span>{t("set.substyle.bgOpacity")}</span>
        <input
          type="range"
          min={0}
          max={0.9}
          step={0.05}
          value={style.bg_opacity}
          onChange={(event) => patch({ bg_opacity: Number(event.target.value) })}
        />
        <b>{Math.round(style.bg_opacity * 100)}%</b>
      </label>
    </div>
  );

  const songEditorContent = editingSong && editingSongKey && (
    <div className={variant === "card" ? "sub-style-grid" : "sub-style-section"}>
      <div className={variant === "card" ? "sub-style-card-group" : "sub-style-section"}>
        <div className="sub-style-field-label">
          <span>{t("set.substyle.quickColors", { badge: t(SONG_PREVIEW_SAMPLES[editingSongKey].badgeKey) })}</span>
          <button
            type="button"
            className="sub-style-reset-btn"
            onClick={() => onChange(resetSongStyle(style, editingSongKey))}
          >
            <RotateCcw size={11} />{t("set.substyle.resetTrack")}
          </button>
        </div>
        <div className="sub-style-presets">
          {SONG_STYLE_PRESETS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              className={`sub-style-chip${editingSong.edge_color.toUpperCase() === preset.edge_color && editingSong.text_color.toUpperCase() === preset.text_color ? " active" : ""}`}
              onClick={() => patchSong({
                text_color: preset.text_color,
                edge_color: preset.edge_color,
                bg_color: preset.bg_color,
                bg_opacity: preset.bg_opacity,
              })}
            >
              {t(preset.label)}
            </button>
          ))}
        </div>
        <div className="sub-style-field-label"><span>{t("set.substyle.positionLabel")}</span></div>
        <div className="sub-style-presets" role="group" aria-label={t("set.substyle.positionLabel")}>
          {SONG_POSITION_OPTIONS.map((opt) => (
            <button
              key={opt.id}
              type="button"
              className={`sub-style-chip${editingSong.position === opt.id ? " active" : ""}`}
              onClick={() => patchSong({ position: opt.id })}
            >
              {t(opt.label)}
            </button>
          ))}
        </div>
        <label className="sub-style-slider">
          <span>{t("set.substyle.lyricSize")}</span>
          <input
            type="range"
            min={0.6}
            max={1.5}
            step={0.05}
            value={editingSong.size_scale}
            onChange={(event) => patchSong({ size_scale: Number(event.target.value) })}
          />
          <b>{Math.round(editingSong.size_scale * 100)}%</b>
        </label>
        <label className="sub-style-slider">
          <span>{t("set.substyle.lyricLineSpacing")}</span>
          <input
            type="range"
            min={0.9}
            max={2.2}
            step={0.05}
            value={editingSong.line_spacing}
            aria-label={t("set.substyle.lyricLineSpacing")}
            onChange={(event) => patchSong({ line_spacing: Number(event.target.value) })}
          />
          <b>{editingSong.line_spacing.toFixed(2)}</b>
        </label>
        <label className="sub-style-slider">
          <span>{t("set.substyle.horizontalOffset")}</span>
          <input
            type="range"
            min={-40}
            max={40}
            step={1}
            value={editingSong.offset_x}
            aria-label={t("set.substyle.lyricOffsetAria")}
            onChange={(event) => patchSong({ offset_x: Number(event.target.value) })}
          />
          <b>{formatOffsetX(editingSong.offset_x)}</b>
        </label>
        <div className="sub-style-field-label"><span>{t("set.substyle.motionLabel")}{variant === "card" && <SettingsHint label={t("set.substyle.motionLabel")}>{t("set.help.lyric")}</SettingsHint>}</span></div>
        <div className="sub-style-toggle-row">
          <button
            type="button"
            className={`sub-style-chip${editingSong.italic ? " active" : ""}`}
            aria-pressed={editingSong.italic}
            onClick={() => patchSong({ italic: !editingSong.italic })}
          >
            {t("set.substyle.srcItalic", { state: editingSong.italic ? t("set.substyle.on") : t("set.substyle.off") })}
          </button>
          <button
            type="button"
            className={`sub-style-chip${editingSong.italic_translation ? " active" : ""}`}
            aria-pressed={editingSong.italic_translation}
            onClick={() => patchSong({ italic_translation: !editingSong.italic_translation })}
          >
            {t("set.substyle.transItalic", { state: editingSong.italic_translation ? t("set.substyle.on") : t("set.substyle.off") })}
          </button>
          <button
            type="button"
            className={`sub-style-chip${editingSong.fade ? " active" : ""}`}
            aria-pressed={editingSong.fade}
            onClick={() => patchSong({ fade: !editingSong.fade })}
          >
            {t("set.substyle.fadeToggle", { state: editingSong.fade ? t("set.substyle.on") : t("set.substyle.off") })}
          </button>
        </div>
      </div>

      <div className={variant === "card" ? "sub-style-card-group" : "sub-style-section"}>
        <ColorPickerRow
          label={t("set.substyle.lyricTextColor")}
          value={editingSong.text_color}
          swatches={SUBTITLE_TEXT_COLOR_SWATCHES}
          onChange={(hex) => patchSong({ text_color: hex })}
        />
        <ColorPickerRow
          label={t("set.substyle.lyricEdgeColor")}
          value={editingSong.edge_color}
          swatches={SUBTITLE_EDGE_COLOR_SWATCHES}
          onChange={(hex) => patchSong({ edge_color: hex })}
        />
        <label className="sub-style-slider">
          <span>{t("set.substyle.edgeWidth")}</span>
          <input
            type="range"
            min={0.5}
            max={4}
            step={0.1}
            value={editingSong.edge_width}
            onChange={(event) => patchSong({ edge_width: Number(event.target.value) })}
          />
          <b>{editingSong.edge_width.toFixed(1)}px</b>
        </label>
      </div>

      <div className={variant === "card" ? "sub-style-card-group" : "sub-style-section"}>
        <ColorPickerRow
          label={t("set.substyle.lyricBgColor")}
          value={editingSong.bg_color}
          swatches={SUBTITLE_BG_COLOR_SWATCHES}
          onChange={(hex) => patchSong({ bg_color: hex, bg_opacity: editingSong.bg_opacity === 0 ? 0.45 : editingSong.bg_opacity })}
        />
        <label className="sub-style-slider">
          <span>{t("set.substyle.bgOpacity")}</span>
          <input
            type="range"
            min={0}
            max={0.85}
            step={0.05}
            value={editingSong.bg_opacity}
            onChange={(event) => patchSong({ bg_opacity: Number(event.target.value) })}
          />
          <b>{Math.round(editingSong.bg_opacity * 100)}%</b>
        </label>
        {variant === "compact" && <small style={{ fontSize: 10.5, color: "var(--accent-text)", lineHeight: 1.45 }}>
          {t("set.substyle.songStyleNote")}
        </small>}
      </div>
    </div>
  );

  return (
    <div className={`sub-style-editor ${variant}`}>
      {variant === "compact" && (
        <div className="sub-style-header">
          <span className="sub-style-header-title"><SlidersHorizontal size={14} />{t("set.substyle.editorTitle")}</span>
          <button type="button" className="sub-style-reset-btn" onClick={onReset} title={t("set.substyle.resetTitle")}>
            <RotateCcw size={11} />{t("set.substyle.reset")}
          </button>
        </div>
      )}

      {/* 16:9 影院级多场景模拟动画预览 */}
      <div
        className={`sub-style-preview-stage${backdrop === "bright" ? " bright" : backdrop === "neon" ? " neon" : ""}`}
        style={{ ...previewVars, ...previewSongVars }}
        aria-label={t("set.substyle.previewAria")}
      >
        <div className="sub-style-preview-topbar">
          <div className="sub-style-preview-pills" role="group" aria-label={t("set.substyle.sceneAria")}>
            {([
              ["dialogue", t("set.substyle.sceneDialogue")],
              ["multi", t("set.substyle.sceneMulti")],
              ["op", t("set.substyle.trackOp")],
              ["ed", t("set.substyle.trackEd")],
              ["lyric", t("set.substyle.trackLyric")],
            ] as const).map(([sceneId, sceneLabel]) => (
              <button
                key={sceneId}
                type="button"
                className={`sub-style-preview-pill${previewScene === sceneId ? " active" : ""}`}
                onClick={() => setPreviewScene(sceneId)}
              >
                {sceneLabel}
              </button>
            ))}
          </div>
          <div className="sub-style-preview-pills" role="group" aria-label={t("set.substyle.backdropAria")}>
            <button
              type="button"
              className={`sub-style-preview-pill${backdrop === "dark" ? " active" : ""}`}
              onClick={() => setBackdrop("dark")}
              title={t("set.substyle.backdropDarkTitle")}
            >
              <Moon size={10} />{t("set.substyle.backdropDark")}
            </button>
            <button
              type="button"
              className={`sub-style-preview-pill${backdrop === "bright" ? " active" : ""}`}
              onClick={() => setBackdrop("bright")}
              title={t("set.substyle.backdropBrightTitle")}
            >
              <Sun size={10} />{t("set.substyle.backdropBright")}
            </button>
            <button
              type="button"
              className={`sub-style-preview-pill${backdrop === "neon" ? " active" : ""}`}
              onClick={() => setBackdrop("neon")}
              title={t("set.substyle.backdropNeonTitle")}
            >
              <Sparkles size={10} />{t("set.substyle.backdropNeon")}
            </button>
          </div>
        </div>

        <AiSubtitleStage
          cues={previewCues}
          style={previewStyle}
          customFontFamily={customFamily}
        />

        <div className="sub-style-preview-chrome">
          <span>{timeText}</span>
          <span className="sub-style-preview-bar"><i /></span>
          <span>{summaryText}</span>
        </div>
      </div>

      {/* 独立轨道切换：主对白 / OP / ED / 插入曲 */}
      <div className="sub-style-track-bar" role="tablist" aria-label={t("set.substyle.trackBarAria")}>
        {TRACK_LABELS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={targetTrack === item.id}
            className={`sub-style-track-btn${targetTrack === item.id ? " active" : ""}`}
            onClick={() => selectTrack(item.id)}
          >
            {item.id !== "dialogue" && <Music size={11} />}
            <span>{t(item.labelKey)}</span>
          </button>
        ))}
      </div>

      {targetTrack !== "dialogue" ? (
        songEditorContent
      ) : (
        <>
          <div className="sub-style-presets" role="group" aria-label={t("set.substyle.presetsAria")}>
            {SUBTITLE_STYLE_PRESETS.map((preset) => (
              <button
                key={preset.id}
                type="button"
                className={`sub-style-chip${style.preset === preset.id ? " active" : ""}`}
                title={t(preset.description)}
                onClick={() => onChange(applySubtitlePreset(style, preset.id))}
              >
                {t(preset.label)}
              </button>
            ))}
            {style.preset === "custom" && (
              <span className="sub-style-chip active" aria-label={t("set.substyle.customAria")}>{t("set.substyle.custom")}</span>
            )}
          </div>

          {variant === "compact" ? (
            <>
              {layoutControls}
              <button
                type="button"
                className="sub-style-expand-btn"
                aria-expanded={expanded}
                onClick={() => setExpanded((prev) => !prev)}
              >
                <span>{t("set.substyle.moreCustom")}</span>
                {expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
              </button>
              {expanded && (
                <>
                  <div className="sub-style-tabs" role="tablist">
                    <button type="button" role="tab" aria-selected={tab === "text"} className={`sub-style-tab${tab === "text" ? " active" : ""}`} onClick={() => setTab("text")}>{t("set.substyle.tabText")}</button>
                    <button type="button" role="tab" aria-selected={tab === "box"} className={`sub-style-tab${tab === "box" ? " active" : ""}`} onClick={() => setTab("box")}>{t("set.substyle.tabBox")}</button>
                    <button type="button" role="tab" aria-selected={tab === "layout"} className={`sub-style-tab${tab === "layout" ? " active" : ""}`} onClick={() => setTab("layout")}>{t("set.substyle.tabLayout")}</button>
                  </div>
                  {tab === "text" && textAndEdgeControls}
                  {tab === "box" && backgroundControls}
                  {tab === "layout" && (
                    <div className="sub-style-section">
                      <div className="sub-style-field-label"><span>{t("set.substyle.currentPreset")}</span><span>{style.preset === "custom" ? t("set.substyle.custom") : (() => { const found = SUBTITLE_STYLE_PRESETS.find((p) => p.id === style.preset); return found ? t(found.label) : style.preset; })()}</span></div>
                      <small style={{ fontSize: 10, color: "var(--accent-text)" }}>{t("set.substyle.dialogueNote")}</small>
                    </div>
                  )}
                </>
              )}
            </>
          ) : (
            <div className="sub-style-grid">
              <div className="sub-style-card-group">
                <div className="sub-style-group-title">{t("set.substyle.groupLayout")}<SettingsHint label={t("set.substyle.groupLayout")}>{t("set.help.styleLayout")}</SettingsHint></div>
                {layoutControls}
              </div>
              <div className="sub-style-card-group">
                <div className="sub-style-group-title">{t("set.substyle.tabText")}<SettingsHint label={t("set.substyle.tabText")}>{t("set.help.styleEdge")}</SettingsHint></div>
                {textAndEdgeControls}
              </div>
              <div className="sub-style-card-group">
                <div className="sub-style-group-title">{t("set.substyle.tabBox")}<SettingsHint label={t("set.substyle.tabBox")}>{t("set.help.styleBox")}</SettingsHint></div>
                {backgroundControls}
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}

/** 个人设置页（/account?tab=personal）内嵌字幕个性化卡片：与播放器内双向同步。 */
export function SubtitleStylePersonalCard({
  preferences,
  onPreferences,
}: {
  preferences?: Preferences;
  onPreferences?: (patch: Partial<Preferences>) => void;
}) {
  const fontsQuery = useQuery({ queryKey: ["danmaku-fonts"], queryFn: endpoints.danmakuFonts, staleTime: 60_000 });
  const t = useT();
  const initialStyle = useMemo(
    () => normalizeSubtitleStyle(preferences?.subtitle_style ?? loadLocalSubtitleStyle() ?? DEFAULT_SUBTITLE_STYLE),
    [preferences?.subtitle_style],
  );
  const [style, setStyle] = useState<SubtitleStyleSettings>(initialStyle);
  const timerRef = useRef(0);

  useEffect(() => {
    if (preferences?.subtitle_style) {
      const normalized = normalizeSubtitleStyle(preferences.subtitle_style);
      setStyle(normalized);
      saveLocalSubtitleStyle(normalized);
    }
  }, [preferences?.subtitle_style]);

  useEffect(() => () => window.clearTimeout(timerRef.current), []);

  const commit = (next: SubtitleStyleSettings) => {
    const normalized = normalizeSubtitleStyle(next);
    setStyle(normalized);
    saveLocalSubtitleStyle(normalized);
    window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => {
      onPreferences?.({ subtitle_style: normalized });
    }, 400);
  };

  const reset = () => {
    commit({ ...DEFAULT_SUBTITLE_STYLE });
  };

  return (
    <section id="personal-subtitle-style" className="sub-style-personal-card settings-anchor-block">
      <div className="sub-style-personal-head">
        <div>
          <h3 style={{ display: "inline-flex", alignItems: "center", gap: 7 }}>
            <Captions size={18} />{t("set.nav.style")}<SettingsHint label={t("set.nav.style")}>{t("set.substyle.personalDesc")}</SettingsHint>
          </h3>
        </div>
        <button type="button" className="sub-style-reset-btn" onClick={reset}>
          <RotateCcw size={12} />{t("set.songcard.reset")}
        </button>
      </div>
      <SubtitleStyleEditor
        variant="card"
        style={style}
        onChange={commit}
        onReset={reset}
        fonts={fontsQuery.data?.fonts || []}
      />
    </section>
  );
}
