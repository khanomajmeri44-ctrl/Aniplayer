import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, Download, FileText, Rss, Search } from "lucide-react";
import { endpoints } from "../lib/api";
import type { ManualRssPreferences, ManualRssRequest, ManualRssResult } from "../types";
import { GlassButton, Modal } from "./Ui";
import { useT } from "../i18n";
import { SettingsField, SettingsToggle } from "./SettingsControls";
import ManualRssFilterEditor from "./ManualRssFilterEditor";
import ManualRssManageList from "./ManualRssManageList";

const DEFAULT_REQUIREMENTS = "1080p 及以上；有简体中文字幕，繁体中文字幕可接受；避免生肉、低清 720p/480p、合集或总集篇资源。";
const DEFAULT_FILTERS = ["720p", "繁体", "\\d+-\\d+"];
const errorText = (reason: unknown) => reason instanceof Error ? reason.message : String(reason);

/** 发现页手动 RSS 入口：先检测并预览，再按账户习惯创建订阅；同一弹窗管理已添加订阅。 */
export default function ManualRssDialog({ saved, onClose }: {
  saved?: ManualRssPreferences;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const t = useT();
  const [mode, setMode] = useState<"add" | "manage">("add");
  const [url, setUrl] = useState("");
  const [title, setTitle] = useState("");
  const [groupName, setGroupName] = useState("");
  const [season, setSeason] = useState(0);
  const [requirements, setRequirements] = useState(saved ? saved.requirements : DEFAULT_REQUIREMENTS);
  const [filters, setFilters] = useState<string[]>(saved ? saved.filters : DEFAULT_FILTERS);
  const [filterInput, setFilterInput] = useState("");
  const [downloadExisting, setDownloadExisting] = useState(saved ? saved.download_existing : true);
  const [preview, setPreview] = useState<ManualRssResult | null>(null);
  const [detectedUrl, setDetectedUrl] = useState("");
  const [success, setSuccess] = useState<ManualRssResult | null>(null);
  const [error, setError] = useState("");
  const subscriptions = useQuery({ queryKey: ["manual-rss-list"], queryFn: endpoints.manualRssList, staleTime: 0 });
  const trimmedUrl = url.trim();
  const configStale = Boolean(detectedUrl) && detectedUrl !== trimmedUrl;
  const count = subscriptions.data?.count ?? subscriptions.data?.items.length ?? 0;

  const payload = (dryRun: boolean): ManualRssRequest => ({
    url: trimmedUrl,
    title: title.trim(),
    group_name: groupName.trim(),
    season: Math.min(99, Math.max(0, Number(season) || 0)),
    requirements,
    filters,
    download_existing: downloadExisting,
    dry_run: dryRun,
  });

  const syncPreferences = (result: ManualRssResult) => {
    if (result.preferences) {
      queryClient.setQueryData(["preferences"], { ok: true, preferences: result.preferences });
    }
  };

  const detect = useMutation({
    mutationFn: () => endpoints.manualRss(payload(true)),
    onSuccess: (result) => {
      setPreview(result);
      setDetectedUrl(trimmedUrl);
      setTitle(result.title || "");
      setGroupName(result.group_name || "");
      setSeason(Number(result.season) || 0);
      setSuccess(null);
      setError("");
      syncPreferences(result);
    },
    onError: (reason) => {
      setError(errorText(reason));
      setPreview(null);
      setDetectedUrl("");
    },
  });

  const subscribe = useMutation({
    mutationFn: () => endpoints.manualRss(payload(false)),
    onSuccess: (result) => {
      setPreview(result);
      setSuccess(result);
      setError("");
      syncPreferences(result);
      void queryClient.invalidateQueries({ queryKey: ["manual-rss-list"] });
      void queryClient.invalidateQueries({ queryKey: ["catalog"] });
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    },
    onError: (reason) => setError(errorText(reason)),
  });

  const updateUrl = (value: string) => {
    setUrl(value);
    setError("");
    setSuccess(null);
    if (detectedUrl && value.trim() !== detectedUrl) {
      setPreview(null);
      setTitle("");
      setGroupName("");
      setSeason(0);
    }
  };

  const busy = detect.isPending || subscribe.isPending;

  const openManage = () => {
    setMode("manage");
    void subscriptions.refetch();
  };

  return <Modal title={t("detail.rss.title")} onClose={onClose} closeDisabled={busy} className="manual-rss-modal">
    <div className="manual-rss-dialog">
      <div className="manual-rss-tabs" role="tablist" aria-label={t("detail.rss.tabsAria")}>
        <button type="button" role="tab" aria-selected={mode === "add"} onClick={() => setMode("add")}>{t("detail.rss.tabAdd")}</button>
        <button type="button" role="tab" aria-selected={mode === "manage"} onClick={openManage}>{t("detail.rss.tabManage")}{subscriptions.data ? ` ${count}` : ""}</button>
      </div>

      {mode === "manage" ? <ManualRssManageList onClose={onClose} /> : <>
        <div className="manual-rss-intro">
          <span className="manual-rss-intro-icon"><Rss size={20} /></span>
          <div><b>{t("detail.rss.introTitle")}</b><small>{t("detail.rss.introBody")}</small></div>
        </div>

        <SettingsField label={t("detail.rss.urlLabel")}>
          <div className="manual-rss-url-row">
            <input
              autoFocus
              value={url}
              spellCheck={false}
              placeholder="https://example.com/feed.xml"
              onChange={(event) => updateUrl(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && trimmedUrl && !busy) {
                  event.preventDefault();
                  detect.mutate();
                }
              }}
            />
            <GlassButton disabled={!trimmedUrl || busy} onClick={() => detect.mutate()}>
              <Search size={16} />{detect.isPending ? t("detail.rss.detecting") : detectedUrl === trimmedUrl && preview ? t("detail.rss.redetect") : t("detail.rss.detect")}
            </GlassButton>
          </div>
        </SettingsField>
        {configStale && <p className="settings-help">{t("detail.rss.urlChanged")}</p>}

        {preview && !success && <div className={`manual-rss-preview${preview.already_subscribed ? " existing" : ""}`}>
          <div className="manual-rss-preview-head">
            <span className={`manual-rss-preview-icon${preview.cover && !preview.already_subscribed ? " has-cover" : ""}`}>
              {preview.already_subscribed ? <Check size={18} /> : <FileText size={18} />}
              {preview.cover && !preview.already_subscribed && <img src={preview.cover} alt="" loading="lazy" onError={(event) => event.currentTarget.remove()} />}
            </span>
            <div><b>{preview.title}</b><small>{preview.already_subscribed ? t("detail.rss.alreadySubscribed") : t("detail.rss.previewMeta", { group: preview.group_name || t("detail.rss.fallbackGroup"), season: preview.season, count: preview.item_count })}</small></div>
            {!preview.already_subscribed && <span className={`manual-rss-confidence${preview.analysis.confidence >= 0.6 ? " ok" : " warn"}`}>{t("detail.rss.confidence", { n: Math.round(preview.analysis.confidence * 100) })}</span>}
          </div>
          {preview.samples.length > 0 && <ul className="manual-rss-samples">{preview.samples.slice(0, 3).map((sample) => <li key={sample}>{sample}</li>)}</ul>}
          {!preview.already_subscribed && <div className="manual-rss-meta">
            {preview.analysis.dpi && <span>{preview.analysis.dpi}</span>}
            {preview.analysis.source && <span>{preview.analysis.source}</span>}
            {preview.analysis.subtitle && <span>{preview.analysis.subtitle}</span>}
            <span><Download size={12} />{downloadExisting ? t("detail.rss.canBackfill", { count: preview.initial_download_plan.length }) : t("detail.rss.noBackfill")}</span>
          </div>}
          {preview.analysis.warnings.length > 0 && <div className="manual-rss-warnings"><AlertTriangle size={15} /><span>{t("detail.rss.checkTitleSeason", { warnings: preview.analysis.warnings.join("；") })}</span></div>}
          <p className="manual-rss-message">{preview.message}</p>
        </div>}

        {success ? <div className="manual-rss-success" role="status">
          <span><Check size={20} /></span>
          <div><b>{success.message}</b><small>{t("detail.rss.successNote")}</small></div>
        </div> : !preview?.already_subscribed && <div className="manual-rss-config">
          <div className="manual-rss-config-head"><div><b>{t("detail.rss.configTitle")}</b><small>{t("detail.rss.configHint")}</small></div></div>
          <div className="settings-field-grid">
            <SettingsField label={t("detail.rss.titleLabel")}><input value={title} placeholder={t("detail.rss.titlePlaceholder")} onChange={(event) => setTitle(event.target.value)} /></SettingsField>
            <SettingsField label={t("detail.rss.groupLabel")}><input value={groupName} placeholder={t("detail.rss.groupPlaceholder")} onChange={(event) => setGroupName(event.target.value)} /></SettingsField>
            <SettingsField label={t("detail.rss.seasonLabel")}><input type="number" min="0" max="99" value={season} onChange={(event) => setSeason(Number(event.target.value) || 0)} /></SettingsField>
          </div>
          <ManualRssFilterEditor filters={filters} onChange={setFilters} input={filterInput} onInputChange={setFilterInput} />
          <label className="settings-field"><span>{t("detail.rss.requirementsLabel")}</span><textarea rows={3} value={requirements} onChange={(event) => setRequirements(event.target.value)} /></label>
          <SettingsToggle label={t("detail.rss.downloadExistingLabel")} description={t("detail.rss.downloadExistingDesc")} checked={downloadExisting} onChange={setDownloadExisting} />
        </div>}

        {error && <div className="form-error" role="alert">{error}</div>}

        <div className="manual-rss-actions">
          {success ? <GlassButton className="primary" onClick={onClose}>{t("detail.rss.done")}</GlassButton> : <>
            <GlassButton disabled={busy} onClick={onClose}>{t("detail.rss.cancel")}</GlassButton>
            <GlassButton
              className="primary"
              disabled={!preview || preview.already_subscribed || configStale || busy}
              onClick={() => subscribe.mutate()}
            >
              {subscribe.isPending ? t("detail.rss.adding") : t("detail.rss.add")}
            </GlassButton>
          </>}
        </div>
      </>}
    </div>
  </Modal>;
}
