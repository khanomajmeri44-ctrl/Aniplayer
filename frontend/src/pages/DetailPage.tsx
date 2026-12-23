import { progressRows } from "../lib/watchProgress";
import { EpisodeExtras } from "./EpisodeExtras";
import { coverOf, nextImageFallback } from "../lib/coverImage";
import { episodeDisplayNumber, episodeDisplayNumberOf, episodeRange, isOutsideSeason } from "../lib/episodeNumber";
import { watchPlaybackHref } from "../lib/watchPlaybackHref";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CloudDownload, Copy, ExternalLink, FolderUp, Heart, Layers3, PenLine, Play, RefreshCw, ScanSearch, Upload, Users, X, Zap } from "lucide-react";
import "./detail/DetailMetadata.css";
import "./watch/WatchRoomDialog.css";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { libraryHref, resolveLibraryItem } from "../lib/libraryNavigation";
import { api, endpoints } from "../lib/api";
import { copyText } from "../lib/clipboard";
import { followedByCurrentUser, isMediaLibraryItem } from "../lib/catalog";
import { episodeName, episodeStatusText, episodeTooltipText, retryUnavailableReason, seriesEntryLabels, stageText } from "../lib/catalogText";
import { useT, tNow } from "../i18n";
import { localUploadTarget, bulkTargetIntent } from "../lib/uploadTarget";
import { MediaUploadError, formatEta as formatUploadEta, formatRate, runMediaUpload, useMediaUpload } from "../lib/mediaUpload";
import { jobsQueryKey } from "../lib/jobsQuery";
import { invalidateEpisodeMedia, markEpisodesReplacing, pollCatalogUntilFresh, useCatalogQuery, useWatchProgressQuery } from "../lib/catalogQuery";
import type { BangumiItem, DownloadProgress, EpisodeMedia, EpisodeStatus, FansubDownloadCard, Preferences, User, WatchProgress } from "../types";
import { EmptyState, GlassButton, Modal, ProgressBar, Skeleton } from "../components/Ui";
import { preloadMuxedHlsRuntime } from "../lib/hlsRuntime";
import { autoRefreshDownloadEnabled } from "../lib/autoRefreshDownload";
import { EpisodeDownloadSources, episodeSourceBadge } from "./detail/EpisodeDownloadSources";
import { EpisodeContextMenu, type EpisodeContextMenuAction } from "./detail/EpisodeContextMenu";
import { episodeCanPlay, episodeDownloadKey, episodeDownloadStage, episodeWithDownload, formatEpisodeDownloadPercent, needsEpisodeDownloadStatus } from "../lib/episodeDownloadDisplay";
import { preferenceChoices, TorrentFileChoice, type TorrentChoice, type TorrentManifest } from "./TorrentFileChoice";

// 上传状态单例 store 已迁至 lib/mediaUpload (分片直传客户端); 详情页只消费
// useMediaUpload 订阅与格式化助手。

// 作品封面解析与失败回退梯子已迁至 lib/coverImage; 这里保持既有导出兼容。
export { nextImageFallback };

function magnetOf(episode: EpisodeStatus): string {
  const link = episode.torrent_links?.find((item) => item.magnet)?.magnet;
  if (link) return link;
  // Agent/qB downloads have no subscription source row; synthesize a magnet
  // from the qB info hash so the button still works for them.
  const task = episode.qb_tasks?.find((row) => row.hash);
  const hash = episode.primary_qb_hash || task?.hash;
  if (!hash) return "";
  const name = (episode.qb_tasks?.find((row) => row.name)?.name) || "";
  return `magnet:?xt=urn:btih:${hash}${name ? `&dn=${encodeURIComponent(name)}` : ""}`;
}

function progressOf(episode: EpisodeStatus): number {
  if (typeof episode.progress === "number") return episode.progress;
  const value = episode.progress as unknown as { percent?: number; ratio?: number } | undefined;
  const raw = value?.ratio ?? (value?.percent != null ? value.percent / 100 : 0);
  return Math.max(0, Math.min(1, Number(raw || 0)));
}

function progressDetails(episode: EpisodeStatus): DownloadProgress {
  if (episode.progress && typeof episode.progress === "object") return episode.progress;
  const ratio = progressOf(episode);
  const task = (episode.qb_tasks || []).find((row) => Number(row.size || 0) > 0) || episode.qb_tasks?.[0];
  const total = Number(task?.size || 0);
  const completed = Math.max(Number(task?.completed || 0), Math.round(total * ratio));
  const speed = Number(task?.dlspeed || 0);
  return { ratio, percent: ratio * 100, total_size: total, completed_size: completed, download_speed: speed, eta_seconds: speed > 0 && total > completed ? Math.floor((total - completed) / speed) : null };
}

function formatBytes(value: number, speed = false): string {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let amount = Math.max(0, Number(value) || 0);
  let unit = 0;
  while (amount >= 1024 && unit < units.length - 1) { amount /= 1024; unit += 1; }
  const digits = unit === 0 || amount >= 10 ? 0 : 1;
  return `${amount.toFixed(digits)} ${units[unit]}${speed ? "/s" : ""}`;
}

function formatEta(seconds?: number | null): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return tNow("detail.eta.waitingSpeed");
  if (seconds < 60) return tNow("detail.eta.underOneMinute");
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 60) return tNow("detail.eta.minutes", { n: minutes });
  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  return remainder ? tNow("detail.eta.hoursMinutes", { hours, minutes: remainder }) : tNow("detail.eta.hours", { hours });
}

interface ReplacementGroup {
  id: number;
  name: string;
  updated_text?: string;
  current?: boolean;
  already_subscribed?: boolean;
}

interface ReplacementOptions {
  ok: boolean;
  groups: ReplacementGroup[];
  default_filters?: string[];
  stale_error?: string | null;
}

interface ReplacementPreview {
  ok: boolean;
  submitted?: Array<{ episode: number; group_name?: string; title?: string }>;
  missing?: number[];
  torrent_files?: TorrentManifest[];
  message?: string;
  debug?: {
    rss_count?: number;
    skipped_by_filter?: Array<{ episode: number; name?: string; filter?: string }>;
    rss_stale?: boolean;
    rss_error?: string | null;
    rss_host?: string | null;
  };
}

export function CloudReplacementDialog({ itemId, title, episodes, episodeKind = "tv", displayOf, canAppend, appendOnly, onClose, onDone }: { itemId: number; title: string; episodes: number[]; episodeKind?: "tv" | "sp"; displayOf?: (episode: number) => number; canAppend?: boolean; appendOnly?: boolean; onClose: () => void; onDone: (episodes: number[]) => void }) {
  const queryClient = useQueryClient();
  const t = useT();
  const episodeKey = episodes.join(",");
  const showEpisode = displayOf || ((episode: number) => episode);
  const [groupId, setGroupId] = useState<number | null>(null);
  const [filters, setFilters] = useState<string[]>([]);
  const filtersInitKeyRef = useRef<string>("");
  const [filterInput, setFilterInput] = useState("");
  const [forceRefreshOptions, setForceRefreshOptions] = useState(false);
  const [forceRefreshPreview, setForceRefreshPreview] = useState(0);
  const [pendingChoice, setPendingChoice] = useState<{ append: boolean; manifests: TorrentManifest[] } | null>(null);
  const [chosenFiles, setChosenFiles] = useState<Record<number, string>>({});
  const options = useQuery({
    queryKey: ["replacement-options", itemId, episodeKey, forceRefreshOptions],
    queryFn: () => api<ReplacementOptions>(`/api/replacement/options?bangumi_id=${itemId}&scope=${episodes.length > 1 ? "selected" : "single"}&episodes=${episodeKey}${forceRefreshOptions ? "&force_refresh=1" : ""}`),
    staleTime: 2 * 60_000,
  });
  useEffect(() => {
    if (!options.data) return;
    const first = options.data.groups.find((group) => !group.current) || options.data.groups[0];
    setGroupId((current) => (current && options.data?.groups.some((g) => Number(g.id) === Number(current)) ? current : first?.id || null));
    const initKey = `${itemId}:${episodeKind}:${episodeKey}`;
    if (filtersInitKeyRef.current !== initKey) {
      filtersInitKeyRef.current = initKey;
      setFilters(options.data.default_filters || []);
    }
  }, [options.data, itemId, episodeKind, episodeKey]);
  const fetchPreview = useCallback((targetGroupId: number, signal?: AbortSignal, forceRefresh = false) => api<ReplacementPreview>("/api/replacement/download", {
    method: "POST",
    body: JSON.stringify({ bangumi_id: itemId, subgroup_id: targetGroupId, episodes, episode_kind: episodeKind, scope: episodes.length > 1 ? "selected" : "single", filters, dry_run: true, ...(forceRefresh ? { force_refresh: true } : {}) }),
    signal,
  }), [episodeKind, episodes, filters, itemId]);
  const preview = useQuery({
    queryKey: ["replacement-preview", itemId, episodeKind, episodeKey, groupId, filters, forceRefreshPreview],
    queryFn: ({ signal }) => fetchPreview(groupId as number, signal, forceRefreshPreview > 0),
    enabled: !!groupId,
    staleTime: 2 * 60_000,
  });
  // 打开换源弹窗后在后台以低并发(2)预加载其余字幕组的预览，切换字幕组时可直接命中缓存无需重新等待。
  useEffect(() => {
    const groups = options.data?.groups;
    if (!groups?.length || !groupId) return;
    const rest = groups.map((group) => group.id).filter((id) => Number(id) !== Number(groupId));
    if (!rest.length) return;
    const controller = new AbortController();
    let cursor = 0;
    const worker = async () => {
      while (!controller.signal.aborted && cursor < rest.length) {
        const targetId = rest[cursor++];
        try {
          await queryClient.prefetchQuery({
            queryKey: ["replacement-preview", itemId, episodeKind, episodeKey, targetId, filters, 0],
            queryFn: ({ signal }) => fetchPreview(targetId, signal ?? controller.signal, false),
            staleTime: 2 * 60_000,
          });
        } catch {
          /* 后台预取失败不阻断当前预览，用户切到该字幕组时由主查询重试展示错误 */
        }
      }
    };
    const concurrency = Math.min(2, rest.length);
    for (let i = 0; i < concurrency; i += 1) void worker();
    return () => controller.abort();
  }, [options.data, groupId, itemId, episodeKind, episodeKey, filters, fetchPreview, queryClient]);
  const submit = useMutation({
    mutationFn: ({ append, choices }: { append: boolean; choices: TorrentChoice[] }) => api<ReplacementPreview>("/api/replacement/download", {
      method: "POST",
      body: JSON.stringify({ bangumi_id: itemId, subgroup_id: groupId, episodes, episode_kind: episodeKind, scope: episodes.length > 1 ? "selected" : "single", filters, dry_run: false, append, fast_return: true, torrent_choices: choices }),
    }),
    onSuccess: (response) => { onDone(response.submitted?.map((source) => source.episode) || episodes); onClose(); },
  });
  const inspect = useMutation({
    mutationFn: async (append: boolean) => {
      const value = await api<ReplacementPreview>("/api/replacement/download", {
        method: "POST",
        body: JSON.stringify({ bangumi_id: itemId, subgroup_id: groupId, episodes, episode_kind: episodeKind, scope: episodes.length > 1 ? "selected" : "single", filters, dry_run: true, inspect_files: true }),
      });
      if (!value.torrent_files?.length) throw new Error(t("detail.replace.noTorrentFiles"));
      return { append, manifests: value.torrent_files };
    },
    onSuccess: ({ append, manifests }) => {
      setChosenFiles({});
      if (manifests.some((manifest) => manifest.unavailable || manifest.files.length > 1)) {
        setPendingChoice({ append, manifests });
      } else {
        submit.mutate({ append, choices: preferenceChoices(manifests, {}) });
      }
    },
  });
  const addFilter = () => {
    const value = filterInput.trim();
    if (value && !filters.includes(value)) setFilters((current) => [...current, value]);
    setFilterInput("");
  };
  const submitting = inspect.isPending || submit.isPending;
  const submitReady = !groupId || preview.isFetching || !(preview.data?.submitted || []).length || submitting;
  const skippedByFilter = preview.data?.debug?.skipped_by_filter || [];
  const skippedFilterTerms = [...new Set(skippedByFilter.map((entry) => entry.filter).filter(Boolean))];
  const rssStale = Boolean(preview.data?.debug?.rss_stale);
  const rssError = preview.data?.debug?.rss_error || "";
  const singleLabel = episodeKind === "sp" ? `SP ${episodes[0]}` : t("detail.replace.episodeN", { n: showEpisode(episodes[0]) });
  const actionLabel = inspect.isPending ? t("detail.replace.readingFiles") : submit.isPending ? t("detail.replace.submitting") : "";
  const actionError = inspect.error || submit.error;
  if (pendingChoice) {
    const selected = preferenceChoices(pendingChoice.manifests, chosenFiles);
    const complete = pendingChoice.manifests.every((entry, index) => entry.files.length < 2 || !!selected[index].path);
    return <Modal title={t("detail.replace.pickFile")} onClose={onClose} closeDisabled={submitting} wide>
      <TorrentFileChoice manifests={pendingChoice.manifests} selected={selected}
        showEpisode={(episode) => episodeKind === "sp" ? `SP ${episode}` : t("detail.replace.episodeN", { n: showEpisode(episode) })}
        choose={(episode, path) => setChosenFiles((current) => ({ ...current, [episode]: path }))} />
      {submit.error && <div className="form-error">{submit.error instanceof Error ? submit.error.message : String(submit.error)}</div>}
      <div className="sheet-actions">
        <GlassButton disabled={submitting} onClick={() => { submit.reset(); setPendingChoice(null); }}>{t("detail.replace.back")}</GlassButton>
        <GlassButton className="primary" disabled={!complete || submitting} onClick={() => submit.mutate({ append: pendingChoice.append, choices: selected })}>{actionLabel || t("detail.replace.confirmDownload")}</GlassButton>
      </div>
    </Modal>;
  }
  return (
    <Modal title={appendOnly ? (episodes.length > 1 ? t("detail.replace.titleAppendBatch", { count: episodes.length }) : t("detail.replace.titleAppendSingle", { target: singleLabel })) : episodes.length > 1 ? t("detail.replace.titleCloudBatch", { count: episodes.length }) : t("detail.replace.titleCloudSingle", { target: singleLabel })} onClose={onClose} closeDisabled={submitting} wide>
      <div className="replacement-modern">
        <header><b>{title}</b><span>{appendOnly ? t("detail.replace.appendIntro") : t("detail.replace.cloudIntro")}</span></header>
        {options.isLoading && <Skeleton lines={6} />}
        {options.error && <div className="replacement-error"><p>{options.error instanceof Error ? options.error.message : String(options.error)}</p><GlassButton onClick={() => { setForceRefreshOptions(true); void options.refetch(); }}>{t("detail.replace.reload")}</GlassButton></div>}
        {options.data?.stale_error && <div className="replacement-error"><p>{t("detail.replace.staleCache", { reason: options.data.stale_error || "" })}</p><GlassButton onClick={() => { setForceRefreshOptions(true); void options.refetch(); }}>{t("detail.replace.refreshList")}</GlassButton></div>}
        {options.data && <div className="replacement-columns">
          <section>
            <h3>{t("detail.replace.groups")}</h3>
            <div className="replacement-groups">{options.data.groups.map((group) => <button key={group.id} disabled={submitting} className={Number(groupId) === Number(group.id) ? "active" : ""} onClick={() => { setForceRefreshPreview(0); setGroupId(group.id); }}><span><b>{group.name}</b><small>{group.updated_text || ""}</small></span><em>{group.current ? t("detail.replace.groupCurrent") : group.already_subscribed ? t("detail.replace.groupSubscribed") : t("detail.replace.groupAvailable")}</em></button>)}</div>
          </section>
          <section>
            <h3>{t("detail.replace.filtersPreview")}</h3>
            <div className="replacement-filter-list">{filters.map((filter) => <button key={filter} disabled={submitting} onClick={() => setFilters((current) => current.filter((value) => value !== filter))}>{filter}<X size={13} /></button>)}</div>
            <div className="replacement-filter-input"><input value={filterInput} disabled={submitting} onChange={(event) => setFilterInput(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); addFilter(); } }} placeholder={t("detail.replace.filterPlaceholder")} /><GlassButton disabled={submitting} onClick={addFilter}>{t("detail.replace.addFilter")}</GlassButton></div>
            <div className="replacement-preview-modern">
              {preview.isFetching && <span>{t("detail.replace.loadingRss")}</span>}
              {preview.error && <span className="form-error">{preview.error instanceof Error ? preview.error.message : String(preview.error)}</span>}
              {preview.data && (preview.data.submitted || []).map((source) => <div key={`${source.episode}-${source.title}`}><b>#{source.episode}</b><span>{source.group_name} · {source.title}</span></div>)}
              {preview.data && !(preview.data.submitted || []).length && (skippedByFilter.length > 0
                ? <span>{t("detail.replace.filteredOut", { count: skippedByFilter.length, terms: skippedFilterTerms.length ? `（${skippedFilterTerms.join("、")}）` : "" })}</span>
                : rssStale
                  ? <div className="replacement-error"><p>{t("detail.replace.rssStale", { reason: rssError ? `（${rssError}）` : "" })}</p><GlassButton onClick={() => setForceRefreshPreview((n) => n + 1)}>{t("detail.replace.retryRefresh")}</GlassButton></div>
                  : <span>{t("detail.replace.noResource")}</span>)}
            </div>
          </section>
        </div>}
        {actionError && <div className="form-error">{actionError instanceof Error ? actionError.message : String(actionError)}</div>}
        <footer><GlassButton disabled={submitting} onClick={onClose}>{t("detail.replace.cancel")}</GlassButton>{appendOnly ? <GlassButton className="primary" disabled={submitReady} title={t("detail.replace.appendHint")} onClick={() => inspect.mutate(true)}>{actionLabel || t("detail.replace.appendAction")}</GlassButton> : <>{canAppend && <GlassButton disabled={submitReady} title={t("detail.replace.appendHint")} onClick={() => inspect.mutate(true)}>{actionLabel || t("detail.replace.appendAction")}</GlassButton>}<GlassButton className="primary" disabled={submitReady} onClick={() => inspect.mutate(false)}>{actionLabel || t("detail.replace.submitReplace")}</GlassButton></>}</footer>
      </div>
    </Modal>
  );
}

interface PreflightWarning {
  type: string;
  severity?: string;
  message?: string;
  detected_episode?: number | null;
  target_episode?: number | null;
}

interface PreflightPayload {
  target_version: string;
  size_mismatch?: boolean;
  target_exists?: boolean;
  target?: string;
  expected_size?: number;
  warnings?: PreflightWarning[];
}

async function checkReplacement(file: File, intent: Record<string, unknown>) {
  const checked = await api<PreflightPayload>("/api/upload-preflight", {
    method: "POST",
    body: JSON.stringify({ ...intent, filename: file.name, content_length: file.size }),
  });
  if (!checked.target_version) throw new Error(tNow("detail.check.noTargetVersion"));
  if (checked.target_exists && !window.confirm(tNow("detail.check.confirmReplace", { target: checked.target || "", size: checked.expected_size ?? tNow("detail.check.unknownSize"), name: file.name }))) {
    throw new Error(tNow("detail.check.cancelled"));
  }
  return checked.target_version;
}

function LocalReplacementDialog({ itemId, title, episode, onClose, onDone }: { itemId: number; title: string; episode: EpisodeStatus; onClose: () => void; onDone: (episodes: number[]) => void }) {
  const t = useT();
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState("");
  const [needsSizeConfirm, setNeedsSizeConfirm] = useState(false);
  const [preflight, setPreflight] = useState<PreflightPayload | null>(null);
  const [mismatch, setMismatch] = useState<{ detected: number | null; target: number; reasons: string[] } | null>(null);
  const [targetEpisode, setTargetEpisode] = useState<number>(Number(episode.episode));
  const uploadKey = `episode:${itemId}:${episode.episode_kind || "tv"}:${targetEpisode}`;
  const activeUpload = useMediaUpload(uploadKey);
  const uploading = activeUpload !== null;

  /** 确定性文件名解析 + AI 文件名审核合并判断: 传错集/错番时主动询问
   * 「是否传错了, 要不要改传到识别出的那一集」(2026-11-03)。 */
  const detectMismatch = async (checked: PreflightPayload, filename: string): Promise<{ detected: number | null; target: number; reasons: string[] } | null> => {
    const reasons: string[] = [];
    let detected: number | null = null;
    for (const warning of checked.warnings || []) {
      if (warning.type === "episode_mismatch") {
        detected = warning.detected_episode ?? null;
        if (warning.message) reasons.push(warning.message);
      }
    }
    try {
      const ai = await Promise.race([
        api<{ available?: boolean; warn?: boolean; judgement?: string; reason?: string; detected_episode?: number | null }>("/api/upload-filename-check", {
          method: "POST",
          body: JSON.stringify({
            filename,
            title,
            episode: Number(episode.episode),
            mode: "episode",
            target_hint: episode.upload_target_hint || "",
          }),
        }),
        new Promise<null>((resolve) => setTimeout(() => resolve(null), 8000)),
      ]);
      if (ai?.available && ai.warn && ai.judgement === "wrong_file") {
        if (ai.reason) reasons.push(ai.reason);
        if (detected == null && typeof ai.detected_episode === "number") detected = ai.detected_episode;
      }
    } catch { /* AI 审核失败不阻断上传, 确定性警告仍生效 */ }
    return reasons.length ? { detected, target: Number(episode.episode), reasons } : null;
  };

  const runUpload = async (intent: Record<string, unknown>, key: string, doneEpisodes: number[]) => {
    try {
      await runMediaUpload({
        file: file as File,
        uploadKey: key,
        buildIntent: () => intent,
      });
      onDone(doneEpisodes);
      onClose();
    } catch (reason) {
      if (reason instanceof MediaUploadError && reason.kind === "size_mismatch") {
        setNeedsSizeConfirm(true);
        setError(t("detail.local.sizeMismatch"));
        return;
      }
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  const upload = async (confirmed = false) => {
    if (!file || uploading) return;
    setError(""); setNeedsSizeConfirm(false); setMismatch(null);
    const target = localUploadTarget(itemId, episode, file.name, file.size);
    let checked = preflight;
    if (!confirmed || !checked) {
      try {
        checked = await api<PreflightPayload>("/api/upload-preflight", {
          method: "POST",
          body: JSON.stringify(target.preflight),
        });
        setPreflight(checked);
      } catch (reason) {
        setError(t("detail.local.preflightFailed", { reason: reason instanceof Error ? reason.message : String(reason) }));
        return;
      }
      if (checked?.warnings?.some((warning) => warning.type === "episode_mismatch") || target.mode !== "hash") {
        const found = await detectMismatch(checked, file.name);
        if (found) { setMismatch(found); return; }
      }
      if (checked?.size_mismatch) {
        setNeedsSizeConfirm(true);
        setError(t("detail.local.sizeMismatchLarge"));
        return;
      }
    }
    const intent = { ...target.intent, target_version: checked.target_version, confirm_size_mismatch: Boolean(checked?.size_mismatch) };
    await runUpload(intent, uploadKey, [Number(episode.episode)]);
  };

  const uploadRetarget = async (detected: number) => {
    if (!file || uploading) return;
    setError(""); setNeedsSizeConfirm(false); setMismatch(null);
    // 改传: 按 AI/文件名识别出的集直接落盘 (direct), 由媒体扫描归集。
    setTargetEpisode(detected);
    const key = `episode:${itemId}:${episode.episode_kind || "tv"}:${detected}`;
    const intent = { mode: "episode", bangumi_id: itemId, episode: detected, episode_kind: episode.episode_kind || "tv", conflict_policy: "replace", confirm_size_mismatch: false };
    try {
      const version = await checkReplacement(file, intent);
      await runUpload({ ...intent, target_version: version }, key, [detected]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  const live = activeUpload;
  const liveProgress = Math.round(((live?.progress) || 0) * 100);
  const liveSpeed = formatRate(live?.speedBps);
  const liveEta = formatUploadEta(live?.etaSeconds);
  const speedEta = `${liveSpeed ? ` · ${liveSpeed}` : ""}${liveEta ? ` · ${liveEta}` : ""}`;
  const uploadingPhaseText = live?.phase === "installing"
    ? t("detail.local.installingPhase")
    : live?.resumed
      ? t("detail.local.resumedProgress", { percent: liveProgress, extra: speedEta })
      : t("detail.local.uploadProgress", { percent: liveProgress, extra: speedEta });
  return <Modal title={t("detail.local.title", { n: episodeDisplayNumber(episode) })} onClose={onClose} closeDisabled={uploading}><div className="local-replacement-modern"><p>{t("detail.local.intro")}</p><label className={`local-file-picker ${uploading ? "disabled" : ""}`}><Upload size={22} /><span>{file ? file.name : activeUpload?.filename || t("detail.local.pickFile")}</span><input disabled={uploading} type="file" accept={VIDEO_UPLOAD_ACCEPT} onChange={(event) => { setFile(event.target.files?.[0] || null); setError(""); setNeedsSizeConfirm(false); setMismatch(null); setPreflight(null); setTargetEpisode(Number(episode.episode)); }} /></label>{preflight?.target_exists && <div className="form-note">{t("detail.local.targetExists")}</div>}{activeUpload && <><ProgressBar value={activeUpload.progress} label={uploadingPhaseText} />{activeUpload.phase === "installing" && <div className="form-note upload-processing-note">{t("detail.local.installingNote")}</div>}</>}{mismatch && <div className="form-error"><b>{t("detail.local.mismatchTitle")}</b><ul>{mismatch.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul><div className="sheet-actions">{mismatch.detected != null && mismatch.detected !== mismatch.target && <GlassButton className="primary" onClick={() => { void uploadRetarget(mismatch.detected as number); }}>{t("detail.local.retargetTo", { n: mismatch.detected })}</GlassButton>}<GlassButton onClick={() => { void upload(true); }}>{t("detail.local.keepUploadingTo", { n: mismatch.target })}</GlassButton><GlassButton onClick={() => setMismatch(null)}>{t("detail.local.backCheck")}</GlassButton></div></div>}{error && <div className="form-error">{error}</div>}<div className="sheet-actions"><GlassButton disabled={uploading} onClick={onClose}>{uploading ? t("detail.local.processing") : t("detail.local.cancel")}</GlassButton>{needsSizeConfirm ? <GlassButton className="primary" disabled={uploading} onClick={() => { void upload(true); }}>{t("detail.local.confirmSize")}</GlassButton> : <GlassButton className="primary" disabled={!file || uploading || mismatch != null} onClick={() => { void upload(false); }}>{activeUpload?.phase === "installing" ? t("detail.local.serverProcessing") : uploading ? t("detail.local.uploading") : t("detail.local.startUpload")}</GlassButton>}</div></div></Modal>;
}

interface BulkUploadTarget {
  mode: "hash" | "source" | "direct";
  target_key: string;
  hash?: string;
  source_url?: string;
  source_hash?: string;
  episode: number;
  name?: string;
}

interface BulkUploadEntry {
  file_index: number;
  name: string;
  relative_path?: string;
  size: number;
  episode?: number | null;
  suggested_episode?: number | null;
  confidence?: number;
  reason?: string;
  needs_resolution?: boolean;
  size_mismatch?: boolean;
  has_existing?: boolean;
  /** AI 语义匹配="ai"; 文件名 fallback="filename"; 人工="manual"。 */
  matched_by?: string;
  target_options: BulkUploadTarget[];
  default_target_key?: string;
}

interface BulkUploadPlan {
  ok: boolean;
  entries: BulkUploadEntry[];
  needs_resolution_count?: number;
  fallback_reason?: string;
}

const VIDEO_UPLOAD_ACCEPT = "video/*,.mp4,.m4v,.mov,.qt,.3gp,.3g2,.mkv,.webm,.avi,.divx,.ts,.mts,.m2ts,.mpg,.mpeg,.m2p,.vob,.flv,.f4v,.wmv,.asf,.ogv,.rm,.rmvb,.mxf";

type BulkDecision = { targetKey: string; policy: "replace" | "keep_both" | "skip" };

function BulkLocalReplacement({ itemId, episodes, displayOf, onDone, onBusyChange }: { itemId: number; episodes: number[]; displayOf?: (episode: number) => number; onDone: (episodes: number[]) => void; onBusyChange: (busy: boolean) => void }) {
  const t = useT();
  const showEpisode = displayOf || ((episode: number) => episode);
  const [files, setFiles] = useState<File[]>([]);
  const [plan, setPlan] = useState<BulkUploadPlan | null>(null);
  const [decisions, setDecisions] = useState<Record<number, BulkDecision>>({});
  const [planning, setPlanning] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [live, setLive] = useState<{ current: number; total: number; speedBps?: number; etaSeconds?: number; resumed?: boolean; installing?: boolean }>({ current: 0, total: 0 });
  const [error, setError] = useState("");
  const [confirmWarnings, setConfirmWarnings] = useState(false);
  const analyze = async (selectedFiles: File[]) => {
    if (!selectedFiles.length) return;
    setFiles(selectedFiles); setPlan(null); setError(""); setPlanning(true); setProgress(0);
    try {
      const payload = await api<BulkUploadPlan>("/api/bulk-upload-plan", {
        method: "POST",
        body: JSON.stringify({
          bangumi_id: itemId,
          selected_episodes: episodes,
          files: selectedFiles.map((file, index) => ({
            index,
            name: file.name,
            relative_path: (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name,
            size: file.size,
          })),
        }),
      });
      const initial: Record<number, BulkDecision> = {};
      payload.entries.forEach((entry, index) => {
        const preferred = entry.target_options.find((target) => target.target_key === entry.default_target_key)
          || entry.target_options.find((target) => target.mode === "hash")
          || entry.target_options.find((target) => target.mode === "source")
          || entry.target_options[0];
        initial[index] = { targetKey: preferred?.target_key || "", policy: entry.needs_resolution ? "skip" : "replace" };
      });
      setPlan(payload); setDecisions(initial);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setPlanning(false); }
  };
  // 仅 AI 明确匹配 (confidence≥0.55) 的条目免二次确认; 文件名 fallback 恒 0.72,
  // 旧阈值 0.7 恰好放过它们——按「匹配来源」判定而不是猜置信度 (2026-11-03)。
  const suspicious = (plan?.entries || []).filter((entry, index) => {
    const decision = decisions[index];
    return decision?.policy !== "skip" && (entry.needs_resolution || entry.size_mismatch || (entry.matched_by != null && entry.matched_by !== "ai") || (entry.confidence ?? 1) < .7);
  });
  const runUpload = async () => {
    if (!plan) return;
    const active = plan.entries.map((entry, index) => ({ entry, index, decision: decisions[index] })).filter((row) => row.decision?.policy !== "skip");
    if (!active.length) { setError(t("detail.bulk.noFiles")); return; }
    setConfirmWarnings(false); setUploading(true); onBusyChange(true); setError(""); setProgress(0); setLive({ current: 0, total: active.length });
    try {
      for (let position = 0; position < active.length; position += 1) {
        const { entry, decision } = active[position];
        const file = files[entry.file_index];
        const target = entry.target_options.find((option) => option.target_key === decision.targetKey);
        if (!file || !target) throw new Error(t("detail.bulk.noTarget", { name: entry.name }));
        const warnings = [entry.needs_resolution ? "manual_resolution" : "", entry.size_mismatch ? "size_mismatch" : "", (entry.confidence ?? 1) < .7 ? "low_confidence" : ""].filter(Boolean);
        const intent = bulkTargetIntent(itemId, target, {
          conflictPolicy: decision.policy === "keep_both" ? "keep_both" : "replace",
          overwrite: decision.policy === "replace",
          confirmSizeMismatch: Boolean(entry.size_mismatch),
        });
        if (decision.policy === "replace") intent.target_version = await checkReplacement(file, intent);
        if (warnings.length) intent.validation_warnings = warnings;
        const targetUploadKey = `episode:${itemId}:tv:${target.episode}`;
        await runMediaUpload({
          file,
          uploadKey: targetUploadKey,
          buildIntent: () => intent,
          onState: (state) => setLive({
            current: position + 1,
            total: active.length,
            speedBps: state.speedBps,
            etaSeconds: state.etaSeconds,
            resumed: state.resumed,
            installing: state.phase === "installing",
          }),
        });
        setProgress((position + 1) / active.length);
      }
      setProgress(1); onDone(episodes);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setUploading(false); onBusyChange(false); }
  };
  const beginUpload = () => suspicious.length ? setConfirmWarnings(true) : runUpload();
  return <div className="bulk-local-replacement">
    <p>{t("detail.bulk.intro")}</p>
    <label className="local-file-picker"><FolderUp size={22} /><span>{files.length ? t("detail.bulk.filesChosen", { count: files.length }) : t("detail.bulk.pickFolder")}</span><input type="file" multiple accept={VIDEO_UPLOAD_ACCEPT} {...({ webkitdirectory: "" } as React.InputHTMLAttributes<HTMLInputElement>)} onChange={(event) => analyze(Array.from(event.target.files || []))} /></label>
    {planning && <><Skeleton lines={4} /><small>{t("detail.bulk.parsing", { episodes: episodes.join("、") })}</small></>}
    {plan && <div className="bulk-plan-modern">
      {plan.fallback_reason && <div className="form-note">{plan.fallback_reason}</div>}
      {plan.entries.map((entry, index) => <article className={entry.needs_resolution ? "warning" : ""} key={`${entry.file_index}-${entry.name}`}>
        <div><b>{entry.name}</b><small>{entry.reason || t("detail.bulk.recognizedAs", { n: (entry.episode ?? entry.suggested_episode) ? showEpisode(Number(entry.episode ?? entry.suggested_episode)) : "?" })}</small></div>
        <select aria-label={t("detail.bulk.targetAria", { name: entry.name })} value={decisions[index]?.targetKey || ""} onChange={(event) => setDecisions((current) => ({ ...current, [index]: { ...(current[index] || { policy: "replace" }), targetKey: event.target.value } }))}>
          <option value="">{t("detail.bulk.chooseTarget")}</option>{entry.target_options.map((target) => <option value={target.target_key} key={target.target_key}>{t("detail.bulk.targetOption", { n: showEpisode(target.episode), mode: target.mode === "hash" ? t("detail.bulk.modeHash") : target.mode === "source" ? t("detail.bulk.modeSource") : t("detail.bulk.modeDirect"), name: target.name || t("detail.bulk.fallbackFile") })}</option>)}
        </select>
        <select aria-label={t("detail.bulk.conflictAria", { name: entry.name })} value={decisions[index]?.policy || "skip"} onChange={(event) => setDecisions((current) => ({ ...current, [index]: { ...(current[index] || { targetKey: "" }), policy: event.target.value as BulkDecision["policy"] } }))}><option value="replace">{t("detail.bulk.policyReplace")}</option><option value="keep_both">{t("detail.bulk.policyKeepBoth")}</option><option value="skip">{t("detail.bulk.policySkip")}</option></select>
      </article>)}
    </div>}
    {(uploading || progress > 0) && <ProgressBar value={progress} label={uploading
      ? live.installing
        ? t("detail.bulk.installingItem", { current: live.current, total: live.total })
        : t("detail.bulk.progressItem", { percent: Math.round(progress * 100), current: Math.max(1, live.current), total: live.total, extra: `${formatRate(live.speedBps) ? ` · ${formatRate(live.speedBps)}` : ""}${formatUploadEta(live.etaSeconds) ? ` · ${formatUploadEta(live.etaSeconds)}` : ""}` })
      : t("detail.bulk.done")} />}
    {error && <div className="form-error">{error}</div>}
    {plan && <GlassButton className="primary" disabled={planning || uploading} onClick={beginUpload}><Upload size={17} />{uploading ? t("detail.bulk.uploading") : t("detail.bulk.confirmStart")}</GlassButton>}
    {confirmWarnings && <Modal title={t("detail.bulk.confirmTitle")} onClose={() => setConfirmWarnings(false)}><div className="episode-action-sheet"><p>{t("detail.bulk.confirmIntro", { count: suspicious.length })}</p><div className="bulk-warning-list">{suspicious.map((entry) => <div key={entry.name}><b>{entry.name}</b><span>{entry.reason || t("detail.bulk.reasonFallback")}</span></div>)}</div><div className="sheet-actions"><GlassButton onClick={() => setConfirmWarnings(false)}>{t("detail.bulk.backCheck")}</GlassButton><GlassButton className="primary" onClick={runUpload}>{t("detail.bulk.continueUpload")}</GlassButton></div></div></Modal>}
  </div>;
}

export function buildManualMetadataPatch(input: {
  initialTitle: string;
  initialOriginalTitle: string;
  initialYear: string;
  initialSubjectId: number;
  title: string;
  originalTitle: string;
  year: string;
  subject: string;
  clearSubject: boolean;
  clearCover: boolean;
}): { bangumi_subject_id?: number; title?: string; original_title?: string; year?: number; clear_cover?: boolean } {
  const patch: { bangumi_subject_id?: number; title?: string; original_title?: string; year?: number; clear_cover?: boolean } = {};
  if (input.title.trim() !== input.initialTitle.trim()) {
    patch.title = input.title.trim();
  }
  if (input.originalTitle.trim() !== input.initialOriginalTitle.trim()) {
    patch.original_title = input.originalTitle.trim();
  }
  if (input.year.trim() !== input.initialYear.trim()) {
    patch.year = input.year.trim() ? Number(input.year.trim()) : 0;
  }
  if (input.clearSubject) {
    patch.bangumi_subject_id = 0;
  } else if (input.subject.trim() && Number(input.subject.trim()) !== input.initialSubjectId) {
    patch.bangumi_subject_id = Number(input.subject.trim());
  }
  if (input.clearCover) {
    patch.clear_cover = true;
  }
  return patch;
}

/** 手动修改刮削信息: 番剧 ID 重绑(留空不动/勾选清除)、名称/原名/年份覆盖、封面上传。
 * 空/0 值语义 = 清除该字段, 缺省 = 不改动(后端 apply_manual_metadata 契约)。 */
function MetadataEditor({ item, onClose }: { item: BangumiItem; onClose: () => void }) {
  const t = useT();
  const queryClient = useQueryClient();
  const libraryKey = String(item.library_key || "");
  const subjectId = Number(item.bangumi_tv?.subject?.id || (item.bangumi_tv as { subject_id?: number } | undefined)?.subject_id || 0);
  const customCover = (item.cover || "").startsWith("/static/media-covers/");
  const initialTitle = item.title || "";
  const initialOriginalTitle = item.raw_title || "";
  const initialYear = item.year ? String(item.year) : "";
  const [subject, setSubject] = useState(subjectId ? String(subjectId) : "");
  const [clearSubject, setClearSubject] = useState(false);
  const [title, setTitle] = useState(initialTitle);
  const [originalTitle, setOriginalTitle] = useState(initialOriginalTitle);
  const [year, setYear] = useState(initialYear);
  const [coverFile, setCoverFile] = useState<File | null>(null);
  const [coverPreview, setCoverPreview] = useState("");
  const [clearCover, setClearCover] = useState(false);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => () => {
    if (coverPreview) URL.revokeObjectURL(coverPreview);
  }, [coverPreview]);

  const save = async () => {
    setError(""); setSaving(true);
    try {
      if (coverFile) await endpoints.uploadLibraryCover(libraryKey, coverFile);
      const patch = buildManualMetadataPatch({
        initialTitle,
        initialOriginalTitle,
        initialYear,
        initialSubjectId: subjectId,
        title,
        originalTitle,
        year,
        subject,
        clearSubject,
        clearCover,
      });
      if (Object.keys(patch).length > 0) {
        await endpoints.patchLibraryMetadata(libraryKey, patch);
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["catalog"] }),
        queryClient.invalidateQueries({ queryKey: ["scrape-reviews"] }),
        queryClient.invalidateQueries({ queryKey: ["jobs"] }),
      ]);
      onClose();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal title={t("detail.meta.title")} onClose={onClose}>
      <div className="metadata-editor">
        <div className="metadata-editor-grid">
          <label>{t("detail.meta.subjectId")}
            <input inputMode="numeric" placeholder={subjectId ? String(subjectId) : t("detail.meta.unbound")} value={clearSubject ? "" : subject} disabled={clearSubject}
              onChange={(event) => setSubject(event.target.value.replace(/[^0-9]/g, ""))} />
            <small>{t("detail.meta.subjectHint")}</small>
          </label>
          <label className="metadata-check">
            <input type="checkbox" checked={clearSubject} onChange={(event) => setClearSubject(event.target.checked)} />
            <span>{t("detail.meta.clearBinding")}</span>
          </label>
          <label>{t("detail.meta.name")}<input value={title} maxLength={200} onChange={(event) => setTitle(event.target.value)} /><small>{t("detail.meta.nameHint")}</small></label>
          <label>{t("detail.meta.originalName")}<input value={originalTitle} maxLength={200} onChange={(event) => setOriginalTitle(event.target.value)} /></label>
          <label>{t("detail.meta.year")}<input inputMode="numeric" value={year} placeholder={t("detail.meta.yearPlaceholder")} onChange={(event) => setYear(event.target.value.replace(/[^0-9]/g, "").slice(0, 4))} /></label>
          <div className="metadata-cover">
            <span className="metadata-cover-box">{(coverPreview || item.cover) ? <img src={coverPreview || item.cover} alt="" onError={(event) => { event.currentTarget.hidden = true; }} /> : null}</span>
            <div className="metadata-cover-actions">
              <label className="glass-button"><Upload size={15} />{t("detail.meta.uploadCover")}
                <input hidden type="file" accept=".jpg,.jpeg,.png,.webp" onChange={(event) => { const file = event.target.files?.[0] || null; setCoverFile(file); setClearCover(false); if (file) setCoverPreview(URL.createObjectURL(file)); }} />
              </label>
              {(customCover || coverFile) && (
                <label className="metadata-check">
                  <input type="checkbox" checked={clearCover} onChange={(event) => { setClearCover(event.target.checked); if (event.target.checked) { setCoverFile(null); setCoverPreview(""); } }} />
                  <span>{t("detail.meta.clearCover")}</span>
                </label>
              )}
              <small>{t("detail.meta.coverHint")}</small>
            </div>
          </div>
        </div>
        {error && <div className="form-error">{error}</div>}
        <div className="sheet-actions">
          <GlassButton disabled={saving} onClick={onClose}>{t("detail.meta.cancel")}</GlassButton>
          {/* 原条件 `clearSubject && … && !clearSubject` 恒假（自相矛盾），
              实际语义只有 saving；清除绑定本就无需 ID，空值状态合法。 */}
          <GlassButton className="primary" disabled={saving} onClick={() => { void save(); }}>{saving ? t("detail.meta.saving") : t("detail.meta.saveApply")}</GlassButton>
        </div>
      </div>
    </Modal>
  );
}

function EpisodeStatusHead({ statusText, status, airdate, card, liveStage, awaitingScan }: {
  statusText: string; status: string; airdate?: string | null; card?: FansubDownloadCard | null;
  liveStage?: string | null; awaitingScan?: boolean;
}) {
  const t = useT();
  // live 快照(source=live)的 stage 是 qB 实时状态, 比弹窗打开时刻的 catalog
  // 快照新: 覆盖显示, 否则会出现「进度条 100% 已落盘 + 徽章排队中」的自相矛盾。
  // B2 目录码: stage 为中立码(complete/error/...), 标签经 catalog.stage.* 渲染。
  const liveStageLabel = stageText(liveStage, t);
  const stageFailed = liveStage === "error";
  const stageComplete = liveStage === "complete";
  const badgeText = liveStageLabel || statusText;
  const badgeStatus = liveStageLabel ? (stageComplete ? "ok" : status) : status;
  return (<>
    <div className="episode-card-head">
      <span className={`episode-state-badge state-${badgeStatus}`}>{badgeText}</span>
      {airdate ? <span className="episode-airdate">{t("catalog.airdateLabel", { date: airdate })}</span> : null}
    </div>
    {awaitingScan ? <small className="episode-await-scan">{t("catalog.awaitingScan")}</small> : null}
    {card && card.group ? (
      <div className={card.downloading && !stageFailed ? "fansub-card is-downloading" : "fansub-card"}>
        <div className="fansub-head">
          <b>{card.group}</b>
          <span className="fansub-state">{stageFailed ? t("catalog.source.taskError") : liveStageLabel ? liveStageLabel : card.downloading ? t("catalog.stage.downloading") : status === "complete" || stageComplete ? t("catalog.source.landed") : t("catalog.source.notUpdated")}</span>
        </div>
        {!card.downloading && card.forecast && !stageFailed ? (
          <div className="fansub-forecast">{t("detail.forecast.expectedPrefix")} <b>{card.forecast.forecast_at}</b> {t("detail.forecast.expectedSuffix")}</div>
        ) : null}
        {!card.downloading && card.forecast && !stageFailed ? (
          <small className="fansub-basis">
            {card.forecast.basis === "anime+group"
              ? t("detail.forecast.basisBoth", { anime: card.forecast.anime_samples, group: card.forecast.group_samples })
              : t("detail.forecast.basisGroup", { group: card.forecast.group_samples })}
            {card.forecast.stale ? t("detail.forecast.staleSuffix") : ""}
          </small>
        ) : null}
        {!card.downloading && !card.forecast && !stageFailed && status !== "complete" && !stageComplete ? (
          <small className="fansub-basis">{t("detail.forecast.noSamples")}</small>
        ) : null}
      </div>
    ) : null}
  </>);
}

function BulkReplacementDialog({ item, canAppend, canReplaceSource, canUploadSubmit, onClose, onDone }: { item: BangumiItem; canAppend?: boolean; canReplaceSource?: boolean; canUploadSubmit?: boolean; onClose: () => void; onDone: (episodes: number[]) => void }) {
  const t = useT();
  const displayOf = (episode: number) => episodeDisplayNumberOf(item.episode_statuses, episode);
  const allEpisodes = (item.episode_statuses || []).map((entry) => Number(entry.episode)).filter((episode) => episode > 0);
  const suggested = (item.episode_statuses || []).filter((entry) => entry.status !== "complete").map((entry) => Number(entry.episode));
  const [selected, setSelected] = useState<number[]>(suggested.length ? suggested : allEpisodes);
  const [mode, setMode] = useState<"choose" | "cloud" | "local">("choose");
  const [uploadBusy, setUploadBusy] = useState(false);
  const toggle = (episode: number) => setSelected((current) => current.includes(episode) ? current.filter((value) => value !== episode) : [...current, episode].sort((a, b) => a - b));
  if (mode === "cloud") return <CloudReplacementDialog itemId={item.id} title={item.title} episodes={selected} displayOf={displayOf} canAppend={canAppend} onClose={() => setMode("choose")} onDone={onDone} />;
  return <Modal title={t("detail.bulkMode.title")} onClose={onClose} closeDisabled={uploadBusy} wide><div className="bulk-replacement-dialog">
    <header><div><b>{item.title}</b><span>{t("detail.bulkMode.intro")}</span></div><GlassButton onClick={() => setSelected(selected.length === allEpisodes.length ? [] : allEpisodes)}>{selected.length === allEpisodes.length ? t("detail.bulkMode.clear") : t("detail.bulkMode.selectAll")}</GlassButton></header>
    <div className="bulk-episode-picker">{allEpisodes.map((episode) => <button className={selected.includes(episode) ? "selected" : ""} key={episode} onClick={() => toggle(episode)}>{displayOf(episode)}</button>)}</div>
    {mode === "choose" && <div className="bulk-mode-grid">{canReplaceSource && <button disabled={!selected.length} onClick={() => setMode("cloud")}><CloudDownload size={28} /><b>{t("detail.bulkMode.cloud")}</b><span>{t("detail.bulkMode.cloudDesc")}</span></button>}{canUploadSubmit && <button disabled={!selected.length} onClick={() => setMode("local")}><FolderUp size={28} /><b>{t("detail.bulkMode.local")}</b><span>{t("detail.bulkMode.localDesc")}</span></button>}</div>}
    {mode !== "choose" && <GlassButton onClick={() => setMode("choose")}><ArrowLeft size={16} />{t("detail.bulkMode.rechoose")}</GlassButton>}
    {mode === "local" && <BulkLocalReplacement itemId={item.id} episodes={selected} displayOf={displayOf} onDone={onDone} onBusyChange={setUploadBusy} />}
  </div></Modal>;
}

export function firstPlayableTarget(statuses: EpisodeStatus[], media?: EpisodeMedia[]): { episode: number; file: number } | null {
  if (media) {
    const playable = media.find((entry) => (entry.kind || "tv") === "tv" && entry.playable);
    return playable ? { episode: playable.episode, file: playable.file || 0 } : null;
  }
  const legacy = statuses.find((entry) => (entry.episode_kind || "tv") === "tv" && entry.status === "complete" && entry.video_files?.length);
  return legacy ? { episode: legacy.episode, file: legacy.video_files?.[0]?.index || 0 } : null;
}

/** 继续观看目标：最近观看的可播放集优先; 该集已看完(completed 标记或播放到接近结尾,
 *  与播放端 resume 余量规则一致)时自动跳到之后的下一可播集(最后一集看完则保持原集重看);
 *  无观看进度回第一集。 */
export function continueWatchingTarget(
  latest: Pick<WatchProgress, "episode" | "episode_kind" | "file" | "position" | "duration" | "completed"> | undefined,
  playable: EpisodeMedia[],
): { episode: number; file: number; kind?: "sp" } | null {
  const target = (row: EpisodeMedia) => ({
    episode: row.episode, file: row.file || 0, ...(row.kind === "sp" ? { kind: "sp" as const } : {}),
  });
  const first = playable.find(row => (row.kind ?? "tv") === "tv") || playable[0];
  if (!first) return null;
  if (!latest) return target(first);
  const sameKind = playable.filter(row => (row.kind ?? "tv") === (latest.episode_kind ?? "tv"));
  const current = sameKind.find(entry => Number(entry.episode) === Number(latest.episode));
  if (!current) return target(first);
  const finished =
    latest.completed === true ||
    (Number(latest.duration) > 0 && Number(latest.position) >= Number(latest.duration) - Math.min(90, Number(latest.duration) * 0.2));
  return target(finished ? sameKind[sameKind.indexOf(current) + 1] || current : current);
}

export function activeEpisodeKind(selected: "tv" | "sp", specialCount: number): "tv" | "sp" {
  // 切到 SP 后换到没有特别篇的季度/条目时, 不能继续显示空白列表而页签又消失。
  return selected === "sp" && specialCount > 0 ? "sp" : "tv";
}

/** 集是否已看完: completed 标记或播放进度 ≥85%(与 bangumi 标记看过同口径)。 */
export function isEpisodeWatched(progress?: Pick<WatchProgress, "position" | "duration" | "completed">): boolean {
  if (!progress) return false;
  if (progress.completed === true) return true;
  const duration = Number(progress.duration || 0);
  return duration > 0 && Number(progress.position || 0) / duration >= 0.85;
}

/** 开始播放被禁用时的原因说明：空串表示可以播放（或本就没有已完成的集，
 * 无需解释）。已落盘但暂无可播文件（等待媒体扫描/文件修复）是最常见的场景，
 * 必须把状态讲出来，而不是留给用户一个没有解释的灰色按钮。 */
export function playBlockReason(input: {
  hasTarget: boolean;
  completeEpisodes: number;
  mediaLoading: boolean;
  mediaError: boolean;
}): string {
  if (input.hasTarget || input.completeEpisodes <= 0) return "";
  if (input.mediaLoading) return tNow("detail.playBlock.checking");
  if (input.mediaError) return tNow("detail.playBlock.readFailed");
  return tNow("detail.playBlock.landedUnplayable", { count: input.completeEpisodes });
}

export default function DetailPage({ user, preferences, onPreferences }: { user: User; preferences: Preferences; onPreferences: (patch: Partial<Preferences>) => void }) {
  const isGuest = user.role === "guest";
  const { id } = useParams();
  const routeItemId = Number(id || 0);
  const navigate = useNavigate();
  // B2 目录码: 剧集状态/来源标签/状态明细经 useT 订阅语言切换重渲染。
  const t = useT();
  const queryClient = useQueryClient();
  // 预热 hls.js 运行时 chunk：详情页点"播放"进播放器时免首次动态 import 延迟。
  useEffect(() => {
    void preloadMuxedHlsRuntime().catch(() => undefined);
  }, []);
  const [selected, setSelected] = useState<EpisodeStatus | null>(null);
  const [cloudReplace, setCloudReplace] = useState<EpisodeStatus | null>(null);
  const [localReplace, setLocalReplace] = useState<EpisodeStatus | null>(null);
  const [appendSource, setAppendSource] = useState<EpisodeStatus | null>(null);
  const [episodeMenu, setEpisodeMenu] = useState<{ episode: EpisodeStatus; anchor: { x: number; y: number } } | null>(null);
  const [menuCopy, setMenuCopy] = useState<{ kind: "success" | "manual"; label: string; text?: string; reason?: string } | null>(null);
  const [bulkReplace, setBulkReplace] = useState(false);
  const [metaOpen, setMetaOpen] = useState(false);
  const [rangeTab, setRangeTab] = useState<{ id: number; extra: boolean } | null>(null);
  const [episodeKind, setEpisodeKind] = useState<"tv" | "sp">("tv");
  const [copyState, setCopyState] = useState<{ kind: "idle" | "success" | "manual"; magnet?: string; reason?: string }>({ kind: "idle" });
  const catalog = useCatalogQuery(user.id);
  const { refetch: refetchCatalog } = catalog;
  const routeItem = useMemo(() => catalog.data?.items.find((entry) => Number(entry.id) === routeItemId), [catalog.data?.items, routeItemId]);
  const [params] = useSearchParams();
  const itemId = resolveLibraryItem(routeItemId, routeItem, preferences.series_installments, params);
  const episodeMedia = useQuery({ queryKey: ["episode-media", user.id, itemId], queryFn: ({ signal }) => endpoints.episodeMedia(itemId, signal), enabled: itemId > 0, staleTime: 6 * 60 * 60_000 });
  const watchRoomsQuery = useQuery({ queryKey: ["watch-rooms", user.id], queryFn: endpoints.watchRooms, enabled: !isGuest, staleTime: 10_000 });
  const hostedRoom = useMemo(() => (watchRoomsQuery.data?.rooms || []).find((room) => room.host_username === user.username) || null, [watchRoomsQuery.data?.rooms, user.username]);
  const hostedRoomId = hostedRoom?.id;
  const closeHostedRoom = useMutation({
    mutationFn: (roomId: string) => endpoints.closeWatchRoom(roomId),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: ["watch-rooms", user.id] }); },
  });
  const watchProgress = useWatchProgressQuery(user.id);
  const item = useMemo(() => catalog.data?.items.find((entry) => Number(entry.id) === itemId), [catalog.data?.items, itemId]);
  const downloadKeys = useMemo(() => {
    const keys = [...(item?.episode_statuses ?? []), ...(item?.special_episode_statuses ?? [])]
      .filter(needsEpisodeDownloadStatus).map(episodeDownloadKey);
    if (selected && !selected.playable && selected.status !== "upcoming") keys.push(episodeDownloadKey(selected));
    return [...new Set(keys)].sort();
  }, [item, selected]);
  const liveDownload = useQuery({
    queryKey: ["episode-download", itemId, user.id, downloadKeys],
    queryFn: ({ signal }) => endpoints.episodeDownloads(itemId, downloadKeys, signal),
    enabled: itemId > 0 && user.role !== "guest" && downloadKeys.length > 0,
    placeholderData: (data, previous) =>
      previous?.queryKey[1] === itemId && previous?.queryKey[2] === user.id ? data : undefined,
    refetchInterval: (query) => {
      const stages = Object.values(query.state.data?.episodes ?? {}).map((row) => row.stage);
      return stages.some((stage) => ["preparing", "checking", "metadata", "queued", "allocating", "awaiting_media", "moving"].includes(stage || "")) ? 2_000 : 5_000;
    },
    staleTime: 1_000,
  });
  const downloadRows = liveDownload.data?.episodes;
  const newlyPlayable = Object.entries(downloadRows || {}).filter(([key, row]) =>
    row.playable && downloadKeys.includes(key)).map(([key]) => key).join(",");
  useEffect(() => {
    if (!newlyPlayable) return;
    invalidateEpisodeMedia(queryClient, user.id, itemId);
    void refetchCatalog();
  }, [newlyPlayable, queryClient, user.id, itemId, refetchCatalog]);
  const currentSelected = useMemo(
    () => selected && episodeWithDownload(
      [...(item?.episode_statuses || []), ...(item?.special_episode_statuses || [])]
        .find((entry) => episodeDownloadKey(entry) === episodeDownloadKey(selected)) || selected,
      downloadRows?.[episodeDownloadKey(selected)],
    ),
    [item?.episode_statuses, item?.special_episode_statuses, selected, downloadRows],
  );
  const selectedDownload = currentSelected ? downloadRows?.[episodeDownloadKey(currentSelected)] : undefined;
  const prioritizedEpisode = useState<string | null>(null);
  const prioritize = useMutation({
    mutationFn: (episode: Pick<EpisodeStatus, "episode" | "episode_kind">) =>
      endpoints.prioritizeEpisode(itemId, Number(episode.episode), episode.episode_kind === "sp" ? "sp" : undefined),
    onSuccess: (_data, episode) => { prioritizedEpisode[1](episodeDownloadKey(episode)); void liveDownload.refetch(); },
  });
  const retry = useMutation({
    mutationFn: (episode: EpisodeStatus) => api<Record<string, unknown>>("/api/retry-download", { method: "POST", body: JSON.stringify({ bangumi_id: itemId, episode: episode.episode, torrent_id: episode.retry_torrent_id, source_url: episode.retry_source_url, source_hash: episode.retry_source_hash }) }),
    onSuccess: () => void pollCatalogUntilFresh(queryClient, user.id),
  });
  const refreshAfterReplacement = (replacedEpisodes: number[] = [], episodeKind: "tv" | "sp" = "tv") => {
    // 快照重建需要时间; 先把目标集切到下载中, 配合 live download 接口
    // 立即显示 qB 阶段/进度, 不让旧 missing 行继续占据弹层。
    if (replacedEpisodes.length) markEpisodesReplacing(queryClient, user.id, itemId, replacedEpisodes, episodeKind);
    invalidateEpisodeMedia(queryClient, user.id, itemId);
    void queryClient.invalidateQueries({ queryKey: ["episode-download", itemId] });
    void queryClient.invalidateQueries({ queryKey: ["replacement-options", itemId] });
    // 上传/换源会立刻产生 upload_finalize 任务: 立即失效 jobs 缓存, 让任务页
    // (SSE/轮询) 与详情页角标马上反映「落盘→qB 校验」当前步骤, 无需等待轮询周期。
    void queryClient.invalidateQueries({ queryKey: jobsQueryKey(user.id) });
    void pollCatalogUntilFresh(queryClient, user.id, { initialDelayMs: 0 });
  };
  // 自动刷新下载开关(默认开): 开启时缺失集由服务端自动补齐, 手动「刷新下载」按钮隐藏。
  // 例外: 该集 qB 任务已 error/missingFiles 时自动补种可能被暂缓, 保留手动重建入口。
  const autoRefreshSetting = useQuery({
    queryKey: ["settings", "auto-refresh-download"],
    queryFn: async () => api<Record<string, any>>("/api/settings"),
    staleTime: 10 * 60 * 1000,
  });
  const autoRefreshDownload = autoRefreshDownloadEnabled(autoRefreshSetting.data);
  const selectedTaskFailed = (currentSelected?.qb_tasks || []).some((task) =>
    ["error", "missingfiles"].includes(String(task.state || "").toLowerCase()),
  );
  const followed = item ? followedByCurrentUser(item) : false;
  // 追加源需要「允许重复下载」权限; user.permissions 是后端 effective 权限(管理员自动全量)。
  const canAppendSources = (user.permissions || []).includes("subscription.duplicate");
  // 换源入口与后端门禁一一对应: 云端换源=番剧换源权限, 本地换源=上传文件权限。
  const canReplaceSource = user.is_admin || (user.permissions || []).includes("download.replace");
  const canPrioritize = user.is_admin || (user.permissions || []).includes("download.priority");
  const canUploadSubmit = user.is_admin || (user.permissions || []).includes("upload.submit");
  const follow = useMutation({
    mutationFn: (next: boolean) => endpoints.follow(itemId, next),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["catalog"] }),
  });
  const rescrape = useMutation({
    mutationFn: () => endpoints.rescrapeItem(String(item?.library_key || "")),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["catalog"] }),
        queryClient.invalidateQueries({ queryKey: ["scrape-reviews"] }),
        queryClient.invalidateQueries({ queryKey: ["jobs"] }),
      ]);
    },
  });
  if (catalog.isLoading) return <section className="detail-page page"><Skeleton lines={8} /></section>;
  if (catalog.error && !catalog.data) return <section className="detail-page page"><EmptyState title={t("detail.page.loadFailedTitle")} body={catalog.error.message} action={<GlassButton onClick={() => catalog.refetch()}>{t("detail.page.reload")}</GlassButton>} /></section>;
  if (!item) return <section className="detail-page page"><EmptyState title={t("detail.page.notFoundTitle")} body={t("detail.page.notFoundBody")} action={<GlassButton onClick={() => navigate("/library")}>{t("detail.page.backLibrary")}</GlassButton>} /></section>;
  const subject = item.bangumi_tv?.subject;
  const expected = Number(item.summary?.expected_count || item.bangumi_tv?.expected_count || 0);
  const landed = Number(item.summary?.landed_count || 0);
  const progressItems = progressRows(watchProgress.data?.items || {}).filter((entry) => Number(entry.bangumi_id) === itemId);
  const latestProgress = progressItems.sort((left, right) => Number(right.updated_at || 0) - Number(left.updated_at || 0))[0];
  // 已看完的最新一集自动跳到之后的下一可播集, 而不是停在原集重播
  const continueTarget: { episode: number; file: number; kind?: "sp" } | null =
    continueWatchingTarget(latestProgress, (episodeMedia.data?.items || []).filter((entry) => entry.playable).sort((left, right) => Number(left.display_episode || left.episode) - Number(right.display_episode || right.episode))) ||
    firstPlayableTarget(item.episode_statuses || [], episodeMedia.data?.items);
  const completeEpisodes = (item.episode_statuses || []).filter((entry) => (entry.episode_kind || "tv") === "tv" && entry.status === "complete").length;
  const playBlockHint = playBlockReason({
    hasTarget: Boolean(continueTarget),
    completeEpisodes,
    mediaLoading: episodeMedia.isPending || episodeMedia.isFetching,
    mediaError: episodeMedia.isError,
  });
  const specialCount = item.special_episode_statuses?.length || 0;
  const shownEpisodeKind = activeEpisodeKind(episodeKind, specialCount);
  const tvRows = item.episode_statuses || [];
  const otherRows = tvRows.filter(isOutsideSeason);
  const seasonRows = tvRows.filter((row) => !isOutsideSeason(row));
  const showOther = otherRows.length > 0 && (rangeTab?.id === itemId ? rangeTab.extra : !seasonRows.some((row) => row.playable));
  const visibleStatuses = (shownEpisodeKind === "sp" ? (item.special_episode_statuses || []) : showOther ? otherRows : seasonRows)
    .map((episode) => episodeWithDownload(episode, downloadRows?.[episodeDownloadKey(episode)]));
  const visibleMedia = new Map<string, EpisodeMedia>((episodeMedia.data?.items || []).map((entry) => [`${entry.kind || "tv"}:${Number(entry.episode)}`, entry]));
  const progressFor = (episode: number, kind: "tv" | "sp"): WatchProgress | undefined =>
    progressItems.find(entry => (entry.episode_kind ?? "tv") === kind && Number(entry.episode) === Number(episode));
  const copyMagnet = async (episode: EpisodeStatus) => {
    const magnet = magnetOf(episode);
    const result = await copyText(magnet);
    if (result.ok) {
      setCopyState({ kind: "success" });
      window.setTimeout(() => setCopyState((current) => current.kind === "success" ? { kind: "idle" } : current), 1_600);
    } else {
      setCopyState({ kind: "manual", magnet, reason: result.reason });
    }
  };
  const copyFromMenu = async (label: string, text: string) => {
    const result = await copyText(text);
    if (result.ok) {
      setMenuCopy({ kind: "success", label });
      window.setTimeout(() => setMenuCopy((current) => current?.kind === "success" ? null : current), 1_800);
    } else {
      setMenuCopy({ kind: "manual", label, text, reason: result.reason });
    }
  };
  const handleEpisodeMenuAction = (action: EpisodeContextMenuAction) => {
    const episode = episodeMenu?.episode;
    if (!episode) return;
    if (action === "details") { setSelected(episode); return; }
    if (action === "append-source") { setAppendSource(episode); return; }
    if (action === "cloud-replace") { setCloudReplace(episode); return; }
    if (action === "local-replace") { setLocalReplace(episode); return; }
    const media = visibleMedia.get(`${episode.episode_kind || "tv"}:${Number(episode.episode)}`);
    if (action === "copy-play-link") {
      void copyFromMenu(t("detail.page.playLinkLabel"), new URL(watchPlaybackHref(item.id, episode.episode, media?.file || 0, (episode.episode_kind || "tv") === "sp" ? "sp" : "tv"), window.location.origin).href);
      return;
    }
    void copyFromMenu(t("detail.page.magnetLabel"), magnetOf(episode));
  };
  return (
    <section className="detail-page">
      <header className="detail-hero" style={{ "--detail-cover": `url(${coverOf(item)})` } as React.CSSProperties}>
        <GlassButton className="detail-back" data-middle-href="/library" onClick={() => navigate("/library")}><ArrowLeft size={17} />{t("detail.page.backLibrary")}</GlassButton>
        <img src={coverOf(item)} alt={item.title} onError={(event) => { event.currentTarget.src = "/static/monitor-hero.png"; }} />
        <div className="detail-title">
          <span>{item.group_kind === "local_media" ? t("catalog.localMedia") : item.group_name || t("detail.page.groupUnknown")}</span><h1 className={(item.title || "").length > 22 ? "detail-title-long" : (item.title || "").length > 12 ? "detail-title-medium" : ""}>{item.title}</h1>{(item.raw_title || "").trim() && (item.raw_title || "").trim().toLowerCase() !== (item.title || "").trim().toLowerCase() ? <p>{item.raw_title}</p> : null}
          <div className="detail-pills"><b>{subject?.rating?.score ? `Bangumi ${subject.rating.score}` : "Bangumi"}</b><span>{subject?.rating?.total ? t("detail.page.ratingCount", { count: subject.rating.total }) : t("detail.page.noRating")}</span><span>{t("detail.page.airedEpisodes", { count: item.bangumi_tv?.aired_count || 0 })}</span></div>
          <div className="detail-actions"><GlassButton className="primary" disabled={!continueTarget} title={playBlockHint || undefined} data-middle-href={continueTarget ? watchPlaybackHref(item.id, continueTarget.episode, continueTarget.file || 0, continueTarget.kind, hostedRoomId) : undefined} onClick={() => continueTarget && navigate(watchPlaybackHref(item.id, continueTarget.episode, continueTarget.file || 0, continueTarget.kind, hostedRoomId))}><Play size={17} />{hostedRoom ? t("detail.page.playInRoom") : latestProgress?.position ? t("detail.page.continuePlay") : t("detail.page.startPlay")}</GlassButton>{!isGuest && <GlassButton className={followed ? "followed" : ""} disabled={follow.isPending} onClick={() => follow.mutate(!followed)}><Heart size={17} fill={followed ? "currentColor" : "none"} />{followed ? t("detail.page.followed") : t("detail.page.follow")}</GlassButton>}<GlassButton onClick={() => { setBulkReplace(true); }} hidden={!canReplaceSource && !canUploadSubmit}><Layers3 size={17} />{t("detail.page.bulkReplace")}</GlassButton>{user.is_admin && isMediaLibraryItem(item) && <>
            <GlassButton disabled={rescrape.isPending} title={t("detail.page.rescrapeTitle")} onClick={() => rescrape.mutate()}><ScanSearch size={17} />{rescrape.isPending ? t("detail.page.rescraping") : t("detail.page.rescrape")}</GlassButton>
            <GlassButton title={t("detail.page.editMetaTitle")} onClick={() => setMetaOpen(true)}><PenLine size={17} />{t("detail.page.editMeta")}</GlassButton>
          </>}{subject?.id && <a className="glass-button" target="_blank" rel="noreferrer" href={`https://bangumi.tv/subject/${subject.id}`}><ExternalLink size={17} />Bangumi</a>}</div>
        {playBlockHint && <p className="play-block-hint" role="status">{playBlockHint}</p>}
        {(follow.error || rescrape.error) && <div className="form-error">{(follow.error || rescrape.error) instanceof Error ? (follow.error || rescrape.error)!.message : String(follow.error || rescrape.error)}</div>}
        </div>
        <div className="detail-summary"><h2>{t("detail.page.summaryTitle")}</h2><p>{subject?.summary || t("detail.page.noSummary")}</p></div>
      </header>
      <div className="detail-content">
        <section className="episode-section">
          {hostedRoom && (
            <div className="detail-host-room-banner" role="status">
              <span><Users size={16} />{t("detail.page.hostingRoom", { name: hostedRoom.name })}</span>
              <GlassButton disabled={closeHostedRoom.isPending} onClick={() => closeHostedRoom.mutate(hostedRoom.id)}>
                {closeHostedRoom.isPending ? t("detail.page.closingRoom") : t("detail.page.closeRoom")}
              </GlassButton>
            </div>
          )}
          <div className="section-title"><div><h2>{t("detail.page.episodeList")}</h2></div><span>{landed}/{expected || "-"}</span></div>
          {(item.series_entries?.length || 0) > 1 && (() => { const entryLabels = seriesEntryLabels(item.series_entries || [], t); return <div className="installment-picker" aria-label={t("detail.page.seasonPickerAria")}>{item.series_entries?.map((entry, index) => <button key={entry.id} type="button" className={entry.id === item.id ? "active" : ""} onClick={() => { if (item.series_key) onPreferences({ series_installments: { ...(preferences.series_installments || {}), [item.series_key]: entry.id } }); navigate(libraryHref(entry.id, "installment"), { replace: true }); }}>{entryLabels[index]}<small>{entry.landed_count}/{entry.expected_count || "-"}</small></button>)}</div>; })()}
          {specialCount > 0 && <div className="episode-kind-tabs" role="tablist" aria-label={t("detail.page.kindTabsAria")}><button type="button" role="tab" aria-selected={shownEpisodeKind === "tv"} className={shownEpisodeKind === "tv" ? "active" : ""} onClick={() => setEpisodeKind("tv")}>TV</button><button type="button" role="tab" aria-selected={shownEpisodeKind === "sp"} className={shownEpisodeKind === "sp" ? "active" : ""} onClick={() => setEpisodeKind("sp")}>SP <small>{specialCount}</small></button></div>}
          {shownEpisodeKind === "tv" && otherRows.length > 0 && <div className="episode-kind-tabs" role="tablist" aria-label={t("detail.page.rangeTabsAria")}>
            <button type="button" role="tab" aria-selected={!showOther} className={!showOther ? "active" : ""} onClick={() => setRangeTab({ id: itemId, extra: false })}>{t("detail.page.thisSeason")}</button>
            <button type="button" role="tab" aria-selected={showOther} className={showOther ? "active" : ""} onClick={() => setRangeTab({ id: itemId, extra: true })}>{t("detail.page.pendingResort")} <small>{otherRows.length}</small></button>
          </div>}
          <ProgressBar value={expected ? landed / expected : 0} label={expected ? t("catalog.progressCountExpected", { landed, expected }) : t("catalog.progressCount", { landed })} />
          <div className="episode-media-grid">{visibleStatuses.map((episode) => { const kind = episode.episode_kind || shownEpisodeKind; const media = visibleMedia.get(`${kind}:${Number(episode.episode)}`); const watched = progressFor(episode.episode, kind); const ratio = watched?.duration ? Math.max(0, Math.min(1, watched.position / watched.duration)) : 0; const watchDone = isEpisodeWatched(watched); const thumbnail = media?.thumbnail || coverOf(item); const canPlay = episodeCanPlay(episode, media, downloadRows?.[episodeDownloadKey(episode)]); const downloadStage = episodeDownloadStage(episode, downloadRows?.[episodeDownloadKey(episode)]); const downloadPercent = formatEpisodeDownloadPercent(progressOf(episode)); const stageLabel = stageText(downloadStage, t); const downloadBadge = !canPlay && (episode.status === "downloading" || downloadStage === "awaiting_media") ? episode.replacement_pending ? t("detail.page.replacing") : stageLabel && downloadStage !== "downloading" ? `${stageLabel}${Number(downloadPercent) > 0 ? ` · ${downloadPercent}%` : ""}` : t("detail.page.downloadPercent", { percent: downloadPercent }) : !canPlay && episode.status === "incomplete" ? t("detail.page.incomplete") : null;
const range = episodeRange(episode); const sourceBadge = episodeSourceBadge(episode.qb_tasks || [], t); const watchHref = watchPlaybackHref(item.id, episode.episode, media?.file ?? episode.video_files?.[0]?.index ?? 0, kind === "sp" ? "sp" : "tv"); return <button key={`${kind}:${episode.episode}`} className={`episode-media-card ${episode.status}`} data-middle-href={canPlay ? watchHref : undefined} onClick={() => canPlay ? navigate(watchHref) : !isGuest ? setSelected(episode) : undefined} onContextMenu={(event) => { if (isGuest) return; event.preventDefault(); setEpisodeMenu({ episode, anchor: { x: event.clientX, y: event.clientY } }); }}><span className="episode-media-cover"><img src={thumbnail} alt="" loading="lazy" onError={(event) => { const next = nextImageFallback(event.currentTarget.src, coverOf(item), "/static/monitor-hero.png"); if (next) event.currentTarget.src = next; }} />{canPlay && <i><Play size={18} /></i>}{watchDone && <b className="episode-watched-badge">{t("detail.page.watched")}</b>}{sourceBadge && <b className={`episode-source-badge tone-${sourceBadge.tone}`} title={isGuest ? undefined : t("detail.page.sourceBadgeTitle")} onClick={(event) => { event.stopPropagation(); if (!isGuest) setSelected(episode); }}>{sourceBadge.text}</b>}{downloadBadge && <b className="episode-download-badge">{downloadBadge}</b>}{ratio > 0 && <><b className="episode-progress-track" /><em style={{ width: `${ratio * 100}%` }} /></>}</span><span className="episode-media-title"><b>{range ? t("detail.page.episodeN", { n: range }) : kind === "sp" ? (() => { const name = episodeName(media, t) || t("catalog.episodeName.special", { n: episode.episode }); return /^sp/i.test(name) ? name : `SP ${name}`; })() : `${episodeDisplayNumber(media || episode)}. ${episodeName(media, t) || t("catalog.episodeName.tv", { n: episodeDisplayNumber(episode) })}`}</b>{media?.airdate && <small>{media.airdate}</small>}</span></button>; })}</div>
          <EpisodeExtras key={itemId} itemId={itemId} userId={user.id} />
        </section>
        <aside className="detail-facts"><h2>{t("detail.page.subscribeInfo")}</h2><dl><dt>{t("detail.page.currentFansub")}</dt><dd>{(item.fansub_distribution || []).length ? <ul className="fansub-dist">{(item.fansub_distribution || []).map((segment) => <li key={`${segment.start}-${segment.end}-${segment.state}`}>{segment.start === segment.end ? t("detail.page.episodeN", { n: segment.start }) : t("detail.page.fansubRange", { start: segment.start, end: segment.end })}{segment.state === "expected" ? t("detail.page.fansubExpected") : segment.state === "downloading" ? t("detail.page.fansubDownloading") : " · "}{segment.groups.join(" + ")}</li>)}</ul> : item.group_kind === "local_media" ? t("catalog.localMedia") : item.group_name || t("detail.page.unrecorded")}</dd><dt>{t("detail.page.officialProgress")}</dt><dd>{item.bangumi_tv?.aired_count || 0} / {item.bangumi_tv?.expected_count || "?"}</dd><dt>{t("detail.page.localDone")}</dt><dd>{t("detail.page.localDoneCount", { count: landed })}</dd><dt>{t("detail.page.downloadState")}</dt><dd>{t("detail.page.activeTasks", { count: item.qb?.active_count || 0 })}</dd></dl>{user.is_admin && <div className="desktop-diagnostic"><small>{t("detail.page.savePath")}</small><code>{item.host_save_path || item.local?.path || "-"}</code><small>RSS</small><code>{item.rss_link || "-"}</code></div>}</aside>
      </div>
      {!isGuest && currentSelected && (() => { const details = progressDetails(currentSelected); const selectedStage = episodeDownloadStage(currentSelected, selectedDownload); const ratio = progressOf(currentSelected); const downloadStage = stageText(selectedStage, t); const downloadPercent = formatEpisodeDownloadPercent(ratio, 1); const downloading = currentSelected.status === "downloading" || selectedStage === "awaiting_media"; const selectedMedia = visibleMedia.get(episodeDownloadKey(currentSelected)); const selectedPlayable = episodeCanPlay(currentSelected, selectedMedia, selectedDownload); return <Modal title={currentSelected.episode_kind === "sp" ? `SP ${episodeDisplayNumber(currentSelected)}` : t("detail.page.episodeN", { n: episodeRange(currentSelected) ?? episodeDisplayNumber(currentSelected) })} onClose={() => { setSelected(null); setCopyState({ kind: "idle" }); prioritize.reset(); retry.reset(); }}><div className="episode-action-sheet"><EpisodeStatusHead statusText={episodeStatusText(currentSelected, t)} status={currentSelected.status} airdate={currentSelected.official_airdate} card={currentSelected.download_card} liveStage={selectedStage} awaitingScan={selectedStage === "awaiting_media"} /><EpisodeDownloadSources tasks={currentSelected.qb_tasks || []} />{selectedDownload?.source !== "live" && <details className="episode-tooltip-raw"><summary>{t("detail.page.rawDetails")}</summary><p>{episodeTooltipText(currentSelected, t) || retryUnavailableReason(currentSelected, t) || t("detail.page.chooseAction")}</p></details>}{downloading && <div className="episode-download-live"><ProgressBar value={ratio} label={downloadStage ? `${downloadStage} · ${downloadPercent}%` : t("detail.page.downloadPercent", { percent: downloadPercent })} />{Number(details.total_size || 0) > 0 ? <div className="episode-download-metrics"><span><small>{t("detail.page.downloadedTotal")}</small><b>{formatBytes(details.completed_size)} / {formatBytes(details.total_size)}</b></span><span><small>{t("detail.page.speed")}</small><b>{selectedDownload?.speed_available === false ? "—" : formatBytes(details.download_speed, true)}</b></span><span><small>{t("detail.page.etaRemaining")}</small><b>{ratio >= 1 || selectedDownload?.speed_available === false ? "—" : formatEta(details.eta_seconds)}</b></span></div> : <small className="download-live-warning">{t("detail.page.qbPreparing")}</small>}{liveDownload.isError && <small className="download-live-warning">{t("detail.page.liveUnavailable")}</small>}</div>}<div className="sheet-actions">{selectedPlayable && <GlassButton className="primary" onClick={() => navigate(watchPlaybackHref(item.id, currentSelected.episode, selectedMedia?.file ?? currentSelected.video_files?.[0]?.index ?? 0, currentSelected.episode_kind || "tv"))}><Play size={17} />{t("detail.page.play")}</GlassButton>}{canPrioritize && (currentSelected.qb_tasks || []).some((task) => Number(task.progress ?? 0) < 0.999) && (() => { const activeTasks = (currentSelected.qb_tasks || []).filter((task) => Number(task.progress ?? 0) < 0.999); const needsResume = activeTasks.some((task) => task.state === "pausedDL" || task.state === "stoppedDL" || task.state === "error"); const alreadyPrioritized = prioritizedEpisode[0] === episodeDownloadKey(currentSelected) || (!needsResume && activeTasks.some((task) => Number(task.priority ?? 99) === 1)); const busy = prioritize.isPending || alreadyPrioritized; return <GlassButton className="primary" disabled={busy} title={alreadyPrioritized ? t("detail.page.prioritizeTitleAlready") : t("detail.page.prioritizeTitle")} onClick={() => prioritize.mutate(currentSelected)}><Zap size={17} />{busy ? t("detail.page.prioritizing") : t("detail.page.prioritize")}</GlassButton>; })()}<GlassButton disabled={!magnetOf(currentSelected)} onClick={() => { void copyMagnet(currentSelected); }}><Copy size={17} />{copyState.kind === "success" ? t("detail.page.copied") : t("detail.page.copyMagnet")}</GlassButton>{(!autoRefreshDownload || selectedTaskFailed) && <GlassButton className={currentSelected.can_retry_download ? "primary" : ""} disabled={!currentSelected.can_retry_download || retry.isPending} onClick={() => retry.mutate(currentSelected)}><RefreshCw size={17} />{t("detail.page.refreshDownload")}</GlassButton>}<GlassButton hidden={!canReplaceSource} onClick={() => { setCloudReplace(currentSelected); setSelected(null); setCopyState({ kind: "idle" }); }}><CloudDownload size={17} />{t("detail.page.cloudReplace")}</GlassButton><GlassButton hidden={!canUploadSubmit} onClick={() => { setLocalReplace(currentSelected); setSelected(null); setCopyState({ kind: "idle" }); }}><Upload size={17} />{t("detail.page.localReplace")}</GlassButton></div>{copyState.kind === "success" && <div className="form-note copy-feedback">{t("detail.page.magnetCopied")}</div>}{copyState.kind === "manual" && <div className="copy-manual"><b>{t("detail.page.copyBlocked")}</b><span>{t("detail.page.copyMagnetManual")}</span><textarea readOnly value={copyState.magnet || ""} onFocus={(event) => event.currentTarget.select()} /><small>{copyState.reason}</small></div>}{retry.error && <div className="form-error">{retry.error instanceof Error ? retry.error.message : String(retry.error)}</div>}{prioritize.error && <div className="form-error">{prioritize.error instanceof Error ? prioritize.error.message : String(prioritize.error)}</div>}</div></Modal>; })()}
      {cloudReplace && <CloudReplacementDialog itemId={item.id} title={item.title} episodes={[cloudReplace.episode]} episodeKind={cloudReplace.episode_kind || "tv"} displayOf={(episode) => episodeDisplayNumberOf(item.episode_statuses, episode)} canAppend={canAppendSources} onClose={() => setCloudReplace(null)} onDone={(episodes) => refreshAfterReplacement(episodes, cloudReplace.episode_kind || "tv")} />}
      {localReplace && <LocalReplacementDialog itemId={item.id} title={item.title || item.raw_title || ""} episode={localReplace} onClose={() => setLocalReplace(null)} onDone={(episodes) => refreshAfterReplacement(episodes, localReplace.episode_kind || "tv")} />}
      {appendSource && <CloudReplacementDialog itemId={item.id} title={item.title} episodes={[appendSource.episode]} episodeKind={appendSource.episode_kind || "tv"} displayOf={(episode) => episodeDisplayNumberOf(item.episode_statuses, episode)} canAppend appendOnly onClose={() => setAppendSource(null)} onDone={(episodes) => refreshAfterReplacement(episodes, appendSource.episode_kind || "tv")} />}
      {episodeMenu && (() => { const menuEpisode = episodeMenu.episode; const menuKind = menuEpisode.episode_kind || "tv"; return <EpisodeContextMenu anchor={episodeMenu.anchor} capabilities={{ canReplaceSource, canAppendSources, canUploadSubmit, playable: menuKind === "tv" && episodeCanPlay(menuEpisode, visibleMedia.get(episodeDownloadKey(menuEpisode)), downloadRows?.[episodeDownloadKey(menuEpisode)]), hasMagnet: Boolean(magnetOf(menuEpisode)) }} onAction={handleEpisodeMenuAction} onClose={() => setEpisodeMenu(null)} />; })()}
      {menuCopy?.kind === "success" && <div className="episode-copy-toast" role="status">{t("detail.page.copyToast", { label: menuCopy.label })}</div>}
      {menuCopy?.kind === "manual" && <Modal title={t("detail.page.copyManualTitle", { label: menuCopy.label })} onClose={() => setMenuCopy(null)}><div className="copy-manual"><b>{t("detail.page.copyBlocked")}</b><span>{t("detail.page.copyLinkManual")}</span><textarea readOnly value={menuCopy.text || ""} onFocus={(event) => event.currentTarget.select()} /><small>{menuCopy.reason}</small></div></Modal>}
      {bulkReplace && <BulkReplacementDialog item={item} canAppend={canAppendSources} canReplaceSource={canReplaceSource} canUploadSubmit={canUploadSubmit} onClose={() => setBulkReplace(false)} onDone={(episodes) => { setBulkReplace(false); refreshAfterReplacement(episodes); }} />}
      {metaOpen && item.library_key && <MetadataEditor item={item} onClose={() => setMetaOpen(false)} />}
    </section>
  );
}
