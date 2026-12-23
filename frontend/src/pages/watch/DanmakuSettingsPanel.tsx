import { useEffect, useMemo, useState } from "react";
import { Check, ChevronLeft, ChevronRight, Palette, Pin, RotateCcw, Rows3, Type } from "lucide-react";
import { useT } from "../../i18n";
import {
  danmakuFontFamily,
  ensureDanmakuFontFace,
  resolveDanmakuFontChoices,
  type DanmakuFontChoice,
} from "../../lib/danmakuFont";
import { rangeCommitHandlers } from "../../lib/playerRuntime";
import type { DanmakuFontEntry, DanmakuSettings } from "../../types";

export default function DanmakuSettingsPanel({
  loading,
  count,
  settings,
  fonts,
  fontsLoading,
  fontsError,
  onRequestFonts,
  canManage,
  refreshing,
  onChange,
  onCommit,
  onReset,
  onRefresh,
}: {
  loading: boolean;
  count: number;
  settings: DanmakuSettings;
  fonts: DanmakuFontEntry[];
  fontsLoading: boolean;
  fontsError: string;
  onRequestFonts?: () => void;
  canManage: boolean;
  refreshing: boolean;
  onChange: (patch: Partial<DanmakuSettings>) => void;
  onCommit: () => void;
  onReset: () => void;
  onRefresh: () => void;
}) {
  const t = useT();
  const [fontPickerOpen, setFontPickerOpen] = useState(false);
  const [fontSearch, setFontSearch] = useState("");
  const [hoveredFontId, setHoveredFontId] = useState<string | null>(null);
  const [draftArea, setDraftArea] = useState(settings.display_area);
  const [draftOpacity, setDraftOpacity] = useState(settings.opacity);
  const [draftFontScale, setDraftFontScale] = useState(settings.font_scale);
  const [draftSpeed, setDraftSpeed] = useState(settings.speed);
  useEffect(() => {
    setDraftArea(settings.display_area);
    setDraftOpacity(settings.opacity);
    setDraftFontScale(settings.font_scale);
    setDraftSpeed(settings.speed);
  }, [settings.display_area, settings.font_scale, settings.opacity, settings.speed]);

  const modeOptions = [
    ["show_scrolling", "watch.danmu.modeScrolling", <Rows3 key="scrolling" />],
    ["show_fixed", "watch.danmu.modeFixed", <Pin key="fixed" />],
    ["show_colored", "watch.danmu.modeColored", <Palette key="colored" />],
  ] as const;

  const fontChoices = useMemo(() => resolveDanmakuFontChoices(fonts), [fonts]);
  const selectedFont = useMemo(
    () => fontChoices.find((choice) => choice.id === settings.font_id),
    [fontChoices, settings.font_id],
  );
  const previewChoice = useMemo(() => {
    if (hoveredFontId === "") return undefined;
    if (hoveredFontId) return fontChoices.find((choice) => choice.id === hoveredFontId) || selectedFont;
    return selectedFont;
  }, [fontChoices, hoveredFontId, selectedFont]);

  useEffect(() => {
    if (!fontPickerOpen) return;
    onRequestFonts?.();
  }, [fontPickerOpen, onRequestFonts]);

  // 已导入字体通常数量精简，打开选择器时即预加载真实字形；系统字体改为悬停/聚焦按需加载。
  useEffect(() => {
    if (!fontPickerOpen) return;
    for (const choice of fontChoices) {
      if (choice.source === "uploaded" || choice.id === settings.font_id) {
        ensureDanmakuFontFace(choice.font);
      }
    }
  }, [fontChoices, fontPickerOpen, settings.font_id]);

  const needle = fontSearch.trim().toLowerCase();
  const visibleFonts = useMemo(
    () => (needle ? fontChoices.filter((choice) => choice.searchText.includes(needle)) : fontChoices),
    [fontChoices, needle],
  );
  const uploadedFonts = useMemo(
    () => visibleFonts.filter((choice) => choice.source === "uploaded"),
    [visibleFonts],
  );
  const systemFonts = useMemo(
    () => visibleFonts.filter((choice) => choice.source === "system"),
    [visibleFonts],
  );

  const selectFont = (fontId: string) => {
    onChange({ font_id: fontId });
    window.setTimeout(onCommit, 0);
    setHoveredFontId(null);
    setFontPickerOpen(false);
  };

  const renderFontRow = (choice: DanmakuFontChoice<DanmakuFontEntry>) => (
    <button
      key={choice.id}
      type="button"
      className={settings.font_id === choice.id ? "selected" : ""}
      onMouseEnter={() => {
        ensureDanmakuFontFace(choice.font);
        setHoveredFontId(choice.id);
      }}
      onFocus={() => {
        ensureDanmakuFontFace(choice.font);
        setHoveredFontId(choice.id);
      }}
      onClick={() => selectFont(choice.id)}
    >
      <span style={{ fontFamily: danmakuFontFamily(choice.font) }}>
        <b>{choice.label}</b>
        <small>
          {choice.source === "uploaded" ? t("watch.danmu.sourceUploaded") : t("watch.danmu.systemFonts")}
          {choice.format ? ` · ${choice.format}` : ""}
        </small>
      </span>
      {settings.font_id === choice.id && <Check />}
    </button>
  );

  if (fontPickerOpen) {
    return (
      <div className="danmaku-font-picker">
        <header>
          <button
            type="button"
            className="danmaku-font-back"
            onClick={() => {
              setHoveredFontId(null);
              setFontPickerOpen(false);
            }}
          >
            <ChevronLeft />{t("watch.common.back")}
          </button>
          <strong>{t("watch.danmu.pickerTitle")}</strong>
          <span>{t("watch.danmu.fontCount", { count: fontChoices.length + 1 })}</span>
        </header>
        <div className="danmaku-font-preview-stage" aria-hidden="true">
          <span
            className="danmaku-font-preview-sample"
            style={{
              fontFamily: danmakuFontFamily(previewChoice?.font),
              opacity: draftOpacity,
            }}
          >
            {t("watch.danmu.previewSample")}
          </span>
          <small className="danmaku-font-preview-badge">
            {previewChoice ? previewChoice.label : t("watch.danmu.defaultFont")}
          </small>
        </div>
        <input
          className="danmaku-font-search"
          value={fontSearch}
          onChange={(event) => setFontSearch(event.target.value)}
          placeholder={t("watch.danmu.searchPlaceholder")}
          autoComplete="off"
        />
        <div
          className="danmaku-font-list"
          onMouseLeave={() => setHoveredFontId(null)}
        >
          <button
            type="button"
            className={!settings.font_id ? "selected" : ""}
            onMouseEnter={() => setHoveredFontId("")}
            onFocus={() => setHoveredFontId("")}
            onClick={() => selectFont("")}
          >
            <span><b>{t("watch.danmu.defaultFont")}</b><small>{t("watch.danmu.defaultFontDesc")}</small></span>
            {!settings.font_id && <Check />}
          </button>
          {uploadedFonts.length > 0 && (
            <>
              <div className="danmaku-font-group-label">{t("watch.danmu.uploadedGroup")}</div>
              {uploadedFonts.map(renderFontRow)}
            </>
          )}
          {systemFonts.length > 0 && (
            <>
              <div className="danmaku-font-group-label">{t("watch.danmu.systemFonts")}</div>
              {systemFonts.map(renderFontRow)}
            </>
          )}
          {fontsLoading && <div className="danmaku-font-state"><i />{t("watch.danmu.loadingFonts")}</div>}
          {!fontsLoading && fontsError && <div className="danmaku-font-state error">{fontsError}</div>}
          {!fontsLoading && !fontsError && visibleFonts.length === 0 && (
            <div className="danmaku-font-state">
              {needle ? t("watch.danmu.noMatchFonts") : t("watch.danmu.noExtraFonts")}
            </div>
          )}
          {!fontsLoading && !fontsError && uploadedFonts.length === 0 && !needle && (
            <p className="danmaku-font-tip">
              {t("watch.danmu.fontTip")}
            </p>
          )}
        </div>
      </div>
    );
  }
  return (
    <div className="danmaku-settings-panel">
      <header>
        <div><strong>{t("watch.danmu.title")}</strong><span>{loading ? t("watch.danmu.loading") : t("watch.danmu.count", { count })}</span></div>
      </header>
      <section>
        <label>{t("watch.danmu.filterByType")}</label>
        <div className="danmaku-mode-grid">
          {modeOptions.map(([key, label, icon]) => (
            <button
              key={key}
              type="button"
              className={settings[key] ? "selected" : ""}
              aria-pressed={settings[key]}
              onClick={() => {
                onChange({ [key]: !settings[key] });
                onCommit();
              }}
            >
              {icon}<span>{t(label)}</span>
            </button>
          ))}
        </div>
        <label className="danmaku-check">
          <input
            type="checkbox"
            checked={settings.scale_with_screen}
            onChange={(event) => {
              onChange({ scale_with_screen: event.target.checked });
              window.setTimeout(onCommit, 0);
            }}
          />
          {t("watch.danmu.scaleWithScreen")}
        </label>
        {canManage && (
          <button type="button" className="danmaku-refresh" disabled={refreshing || loading} onClick={onRefresh}>
            <RotateCcw className={refreshing ? "spin" : ""} />
            <span>{refreshing ? t("watch.danmu.refreshing") : t("watch.danmu.refresh")}</span>
          </button>
        )}
      </section>
      <section className="danmaku-sliders">
        <label><span>{t("watch.danmu.displayArea")}</span><input type="range" min={0.25} max={1} step={0.05} value={draftArea} onChange={(event) => setDraftArea(Number(event.target.value))} {...rangeCommitHandlers(() => draftArea, (value) => { if (value !== settings.display_area) { onChange({ display_area: value }); onCommit(); } })} /><b>{Math.round(draftArea * 100)}%</b></label>
        <div className="danmaku-density"><span>{t("watch.danmu.density")}</span><div>{(["sparse", "normal", "more", "dense"] as const).map((value) => <button key={value} type="button" className={settings.density === value ? "selected" : ""} onClick={() => { onChange({ density: value }); window.setTimeout(onCommit, 0); }}>{value === "sparse" ? t("watch.danmu.densitySparse") : value === "normal" ? t("watch.danmu.densityNormal") : value === "more" ? t("watch.danmu.densityMore") : t("watch.danmu.densityDense")}</button>)}</div></div>
        <label><span>{t("watch.danmu.opacity")}</span><input type="range" min={0.2} max={1} step={0.05} value={draftOpacity} onChange={(event) => setDraftOpacity(Number(event.target.value))} {...rangeCommitHandlers(() => draftOpacity, (value) => { if (value !== settings.opacity) { onChange({ opacity: value }); onCommit(); } })} /><b>{Math.round(draftOpacity * 100)}%</b></label>
        <label><span>{t("watch.danmu.fontSize")}</span><input type="range" min={0.6} max={1.6} step={0.05} value={draftFontScale} onChange={(event) => setDraftFontScale(Number(event.target.value))} {...rangeCommitHandlers(() => draftFontScale, (value) => { if (value !== settings.font_scale) { onChange({ font_scale: value }); onCommit(); } })} /><b>{Math.round(draftFontScale * 100)}%</b></label>
        <label><span>{t("watch.danmu.speed")}</span><input type="range" min={0.5} max={2} step={0.1} value={draftSpeed} onChange={(event) => setDraftSpeed(Number(event.target.value))} {...rangeCommitHandlers(() => draftSpeed, (value) => { if (value !== settings.speed) { onChange({ speed: value }); onCommit(); } })} /><b>{draftSpeed < 0.9 ? t("watch.danmu.speedSlow") : draftSpeed > 1.1 ? t("watch.danmu.speedFast") : t("watch.danmu.speedNormal")}</b></label>
        <button
          type="button"
          className="danmaku-font-entry"
          onClick={() => {
            onRequestFonts?.();
            setFontPickerOpen(true);
          }}
        >
          <span><Type /><b>{t("watch.danmu.fontEntry")}</b></span>
          <span>{selectedFont?.label || (settings.font_id ? t("watch.danmu.fontSelected") : t("watch.danmu.defaultFont"))}<ChevronRight /></span>
        </button>
      </section>
      <button type="button" className="danmaku-reset" onClick={onReset}><RotateCcw />{t("watch.danmu.resetDefaults")}</button>
    </div>
  );
}
