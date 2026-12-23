import { useEffect, useRef, useState } from "react";
import { Check, CloudDownload, SlidersHorizontal, Sparkles, Upload, ScanText } from "lucide-react";
import { useT } from "../../i18n";
import { api } from "../../lib/api";
import { normalizeSubtitleRenderMode, type PlayerSubtitleRenderMode } from "../../lib/subtitleMode";
import type { SubtitleItem } from "./subtitleTypes";

export function SubtitleMenu({
  bangumiId,
  episode,
  file,
  kind = "tv",
  selected,
  items,
  loading,
  catalogError,
  canUpload,
  canSearch,
  canAi,
  onAiGenerate,
  canHardsub,
  onHardsubTranslate,
  onSelect,
  onRefresh,
}: {
  bangumiId: number;
  episode: number;
  file: number;
  kind?: "tv" | "sp";
  selected: string | null;
  items: SubtitleItem[];
  loading: boolean;
  catalogError: string;
  canUpload: boolean;
  canSearch: boolean;
  canAi: boolean;
  onAiGenerate: () => void;
  canHardsub: boolean;
  onHardsubTranslate: () => void;
  onSelect: (id: string | null, renderMode: PlayerSubtitleRenderMode) => void;
  onRefresh: () => Promise<void>;
}) {
  const t = useT();
  const [actionError, setActionError] = useState("");
  const [uploading, setUploading] = useState(false);
  const selectedItem = items.find((item) => item.id === selected);
  const selectedAiGenerated = Boolean(
    selectedItem?.ai_generated || selectedItem?.name?.startsWith("[aniplayer生成]"),
  );
  const selectedHighFidelity = !selectedAiGenerated
    && (selectedItem?.render_mode === "burn" || selectedItem?.high_fidelity === true);

  const ownerRef = useRef({ disposed: false, upload: null as XMLHttpRequest | null, search: null as AbortController | null });
  useEffect(() => {
    const owner = { disposed: false, upload: null as XMLHttpRequest | null, search: null as AbortController | null };
    ownerRef.current = owner;
    setUploading(false); setActionError('');
    return () => {
      owner.disposed = true;
      const upload = owner.upload;
      owner.upload = null;
      if (upload) { upload.onload = null; upload.onerror = null; upload.ontimeout = null; upload.abort(); }
      owner.search?.abort(); owner.search = null;
    };
  }, [bangumiId, episode, file]);

  const uploadSubtitle = (fileValue: File | null) => {
    const owner = ownerRef.current;
    if (!canUpload || !fileValue || owner.disposed || owner.upload) return;
    setUploading(true); setActionError("");
    const xhr = new XMLHttpRequest();
    owner.upload = xhr;
    const current = () => !owner.disposed && owner.upload === xhr;
    const fail = (message: string) => {
      if (!current()) return;
      owner.upload = null; setUploading(false); setActionError(message);
    };
    try {
      xhr.open("POST", `/api/subtitles/upload?bangumi_id=${bangumiId}&episode=${episode}&file=${file}${kind === "sp" ? "&kind=sp" : ""}&filename=${encodeURIComponent(fileValue.name)}`);
      xhr.timeout = 60_000;
      xhr.onload = () => {
        if (!current()) return;
        owner.upload = null; setUploading(false);
        if (xhr.status >= 200 && xhr.status < 300) void onRefresh();
        else setActionError(xhr.responseText || t("watch.submenu.uploadFailed", { status: xhr.status }));
      };
      xhr.onerror = () => fail(t("watch.submenu.uploadInterrupted"));
      xhr.ontimeout = () => fail(t("watch.submenu.uploadTimeout"));
      xhr.send(fileValue);
    } catch (reason) { fail(reason instanceof Error ? reason.message : String(reason)); }
  };

  const fetchChineseSubtitle = async () => {
    const owner = ownerRef.current;
    if (!canSearch || owner.disposed || owner.search) return;
    const controller = new AbortController();
    owner.search = controller;
    setActionError("");
    try {
      await api("/api/subtitles/opensubtitles", { method: "POST", signal: controller.signal, body: JSON.stringify({ bangumi_id: bangumiId, episode, file, episode_kind: kind }) });
      if (!owner.disposed && !controller.signal.aborted) await onRefresh();
    } catch (reason) {
      if (!owner.disposed && !controller.signal.aborted) setActionError(reason instanceof Error ? reason.message : String(reason));
    } finally { if (owner.search === controller) owner.search = null; }
  };

  return (
    <div className="subtitle-menu-content">
      <div className="menu-title">{t("watch.submenu.title")}</div>
      {loading && <div className="menu-note">{t("watch.submenu.reading")}</div>}
      {(catalogError || actionError) && <div className="menu-error">{catalogError || actionError}<button type="button" onClick={() => void onRefresh()}>{t("watch.common.retry")}</button></div>}
      {!loading && !catalogError && items.length === 0 && <div className="menu-note">{t("watch.submenu.empty")}</div>}
      <button type="button" className={selected === null ? "selected" : ""} onClick={() => onSelect(null, "track")}><span>{t("watch.submenu.disable")}</span>{selected === null && <Check size={16} />}</button>
      {items.map((item) => {
        const isAi = Boolean(item.ai_generated || item.name?.startsWith("[aniplayer生成]"));
        return (
          <button key={item.id} type="button" className={selected === item.id ? "selected" : ""} onClick={() => onSelect(item.id, isAi ? "track" : normalizeSubtitleRenderMode(item.render_mode))}>
            <span className="subtitle-option">
              <b>{item.language || t("watch.submenu.localTrack")}</b>
              <small>{item.name || item.id}</small>
              {isAi
                ? <em>{t("watch.submenu.aiStyle")}</em>
                : item.render_mode === "burn" && <em>{t("watch.submenu.hifi")}{item.embedded_font_count ? t("watch.submenu.hifiFonts", { count: item.embedded_font_count }) : ""}</em>}
            </span>
            {selected === item.id && <Check size={16} />}
          </button>
        );
      })}
      {selectedAiGenerated && (
        <div className="subtitle-fidelity-note">
          <Sparkles size={15} />
          <span><b>{t("watch.submenu.aiNote")}</b><small>{t("watch.submenu.aiNoteDesc")}</small></span>
        </div>
      )}
      {selectedHighFidelity && (
        <div className="subtitle-fidelity-note">
          <SlidersHorizontal size={15} />
          <span><b>{t("watch.submenu.hifiNote")}</b><small>{t("watch.submenu.hifiNoteDesc")}</small></span>
        </div>
      )}
      {canUpload && <label className="subtitle-manage-link"><Upload size={16} /><span>{uploading ? t("watch.submenu.uploading") : t("watch.submenu.upload")}</span><input hidden type="file" accept=".ass,.dfxp,.lrc,.mpl2,.sami,.sbv,.smi,.srt,.ssa,.sub,.ttml,.vtt" onChange={(event) => uploadSubtitle(event.target.files?.[0] || null)} /></label>}
      {canSearch && <button className="subtitle-manage-link" type="button" disabled={loading} onClick={fetchChineseSubtitle}><CloudDownload size={16} /><span>{t("watch.submenu.searchChinese")}</span></button>}
      {canAi && <button className="subtitle-manage-link ai-entry" type="button" onClick={onAiGenerate}><Sparkles size={16} /><span>{t("watch.submenu.aiGenerate")}</span></button>}
      {canHardsub && <button className="subtitle-manage-link ai-entry" type="button" onClick={onHardsubTranslate}><ScanText size={16} /><span>{t("watch.submenu.hardsubTranslate")}</span></button>}
    </div>
  );
}
