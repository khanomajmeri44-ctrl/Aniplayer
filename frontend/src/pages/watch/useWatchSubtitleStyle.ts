import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  DEFAULT_SUBTITLE_STYLE,
  ensureSubtitleFontFace,
  loadLocalSubtitleOffset,
  loadLocalSubtitleStyle,
  normalizeSubtitleStyle,
  saveLocalSubtitleOffset,
  saveLocalSubtitleStyle,
  songSubtitleLayoutVersion,
  subtitleStyleCssVars,
  updateSubtitleStyleField,
} from "../../lib/subtitleStyle";
import type { DanmakuFontEntry, Preferences, SubtitleStyleSettings } from "../../types";

export function useWatchSubtitleStyle({
  preferences,
  onPreferences,
  fonts,
  onLoadFonts,
}: {
  preferences: Preferences;
  onPreferences: (patch: Partial<Preferences>) => void;
  fonts: DanmakuFontEntry[];
  onLoadFonts?: () => void;
}) {
  const [subtitleStyle, setSubtitleStyle] = useState<SubtitleStyleSettings>(() =>
    normalizeSubtitleStyle(preferences.subtitle_style ?? loadLocalSubtitleStyle() ?? DEFAULT_SUBTITLE_STYLE),
  );
  const [subtitleOffset, setSubtitleOffsetState] = useState<number>(() => loadLocalSubtitleOffset());
  const styleRef = useRef(subtitleStyle);
  useEffect(() => { styleRef.current = subtitleStyle; }, [subtitleStyle]);
  const saveTimerRef = useRef(0);

  useEffect(() => () => window.clearTimeout(saveTimerRef.current), []);

  useEffect(() => {
    if (subtitleStyle.font_id && fonts.length === 0) {
      onLoadFonts?.();
    }
  }, [subtitleStyle.font_id, fonts.length, onLoadFonts]);

  const syncFromPreferences = useCallback((incoming: SubtitleStyleSettings | undefined) => {
    if (!incoming) return;
    const normalized = normalizeSubtitleStyle(incoming);
    styleRef.current = normalized;
    setSubtitleStyle(normalized);
    saveLocalSubtitleStyle(normalized);
  }, []);

  useEffect(() => {
    if (preferences.subtitle_style) {
      syncFromPreferences(preferences.subtitle_style);
    }
  }, [preferences.subtitle_style, syncFromPreferences]);

  const persistStyle = useCallback((next: SubtitleStyleSettings) => {
    const normalized = normalizeSubtitleStyle(next);
    styleRef.current = normalized;
    setSubtitleStyle(normalized);
    saveLocalSubtitleStyle(normalized);
    window.clearTimeout(saveTimerRef.current);
    saveTimerRef.current = window.setTimeout(() => {
      onPreferences({ subtitle_style: normalized });
    }, 450);
  }, [onPreferences]);

  const setSubtitleLine = useCallback((line: number) => {
    persistStyle(updateSubtitleStyleField(styleRef.current, { line_percent: line }));
  }, [persistStyle]);

  const setSubtitleSize = useCallback((size: number) => {
    persistStyle(updateSubtitleStyleField(styleRef.current, { size_percent: size }));
  }, [persistStyle]);

  const setSubtitleOffset = useCallback((offset: number) => {
    const clamped = Math.min(5, Math.max(-5, Math.round(offset * 10) / 10));
    setSubtitleOffsetState(clamped);
    saveLocalSubtitleOffset(clamped);
  }, []);

  const resetSubtitleStyle = useCallback(() => {
    setSubtitleOffset(0);
    persistStyle({ ...DEFAULT_SUBTITLE_STYLE });
  }, [persistStyle, setSubtitleOffset]);

  const selectedFont = useMemo(
    () => fonts.find((item) => item.id === subtitleStyle.font_id),
    [fonts, subtitleStyle.font_id],
  );
  const customFontFamily = useMemo(
    () => ensureSubtitleFontFace(selectedFont),
    [selectedFont],
  );
  const subtitleStyleVars = useMemo(
    () => subtitleStyleCssVars(subtitleStyle, customFontFamily),
    [subtitleStyle, customFontFamily],
  );
  const subtitleStyleVersion = useMemo(
    () => songSubtitleLayoutVersion(subtitleStyle),
    [subtitleStyle],
  );

  return {
    subtitleStyle,
    subtitleOffset,
    subtitleLine: subtitleStyle.line_percent,
    subtitleSize: subtitleStyle.size_percent,
    customFontFamily,
    subtitleStyleVars,
    subtitleStyleVersion,
    setSubtitleOffset,
    setSubtitleLine,
    setSubtitleSize,
    updateSubtitleStyle: persistStyle,
    resetSubtitleStyle,
    syncSubtitleStyleFromPreferences: syncFromPreferences,
  };
}
