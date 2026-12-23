import { useEffect, useState, useMemo } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import {
  CheckCircle2,
  Download,
  RefreshCw,
  RotateCcw,
  SearchCheck,
  Sparkles,
  Trash2,
  XCircle,
  Activity,
  Hourglass,
  BrainCircuit,
  ScanText,
} from "lucide-react";
import { api, endpoints } from "../lib/api";
import { libraryHref } from "../lib/libraryNavigation";
import { connectJobEvents, jobsPollingInterval, jobsQueryOptions } from "../lib/jobsQuery";
import { formatEta, formatSize, formatSpeed } from "../lib/downloadMetrics";
import { matchingRescues, rescueRows } from "../lib/pikpak";
import { PikPakRescueOverview, useRescueTasks } from "../components/PikPakRescuePanel";
import { jobError, jobMessage, jobTitle } from "../lib/jobText";
import { useLocale, useT, type UiLocale } from "../i18n";
import { EmptyState, GlassButton, Modal, ProgressBar, Skeleton } from "../components/Ui";
import { formatEtaRange } from "../components/AiSubtitleDialog";
import type { ActiveDownloadRow, Job } from "../types";
import ScrapeReviewModal from "../components/ScrapeReviewModal";
import AgentJobTraceModal from "../components/AgentJobTraceModal";

export type TaskFilter = "all" | "active" | "attention" | "finished";
/** Agent 类任务可打开「AI 过程」追踪视图(思维链+检索信息)。 */
export function agentTraceAvailable(job: Pick<Job, "type">): boolean {
  return job.type === "agent_download" || job.type === "agent_search";
}
/** AI 字幕任务: 行内阶段时间线 + ETA + 重试入口。 */
export function aiSubtitleJob(job: Pick<Job, "type">): boolean {
  return job.type === "ai_subtitle";
}
export function aiSubtitleBatchJob(job: Pick<Job, "type">): boolean {
  return job.type === "ai_subtitle_batch";
}
/** 画面文字翻译任务: 阶段时间线 + 重试入口。 */
export function hardsubJob(job: Pick<Job, "type">): boolean {
  return job.type === "hardsub";
}
/** 自动补全提示卡/失败检索卡: 给出详情页处理入口; 非补全卡或无番剧 id 返回空。 */
export function backfillNoticeLink(
  job: Pick<Job, "type" | "status"> & { mikan_bangumi_id?: number; backfill?: Job["backfill"] },
): string {
  if (job.type !== "backfill_notice" && !job.backfill) return "";
  if (job.status !== "waiting_input" && job.status !== "failed") return "";
  const id = Number(job.mikan_bangumi_id || job.backfill?.bangumi_id || 0);
  return id > 0 ? libraryHref(id, "installment") : "";
}
/** 缺集自动补全任务: 等待卡与后台小寻检索任务都带阶段详情。 */
export function backfillJob(job: Pick<Job, "type" | "backfill">): boolean {
  return Boolean(job.backfill) || job.type === "backfill_notice";
}
function jobTimeLabel(value: string | undefined, locale: UiLocale): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const sameDay = date.toDateString() === now.toDateString();
  const localeTag =
    locale === "zh-Hant" ? "zh-TW" : locale === "ja" ? "ja-JP" : locale === "en" ? "en-US" : "zh-CN";
  const hm = date.toLocaleTimeString(localeTag, { hour: "2-digit", minute: "2-digit" });
  return sameDay ? hm : `${date.toLocaleDateString(localeTag, { month: "numeric", day: "numeric" })} ${hm}`;
}

/** 网盘取回任务的实时指标: 速度/ETA/字节/文件数。 */
function NetdiskProgressMeta({ view, active }: { view: NonNullable<Job["netdisk"]>; active: boolean }) {
  const t = useT();
  const filesTotal = Number(view.files_total || 0);
  const filesDone = Number(view.files_done || 0);
  const bytesTotal = Number(view.bytes_total || 0);
  const bytesDone = Number(view.bytes_done || 0);
  const parts = [
    filesTotal > 0 ? t("tasks.netdisk.files", { done: filesDone, total: filesTotal }) : "",
    active ? formatSpeed(Number(view.speed_bps || 0)) : "",
    active ? formatEta(view.eta_seconds == null ? null : Number(view.eta_seconds), t) : "",
    bytesTotal > 0 ? `${formatSize(bytesDone)}/${formatSize(bytesTotal)}` : "",
  ].filter(Boolean);
  if (parts.length === 0) return null;
  return (
    <p className="task-progress-meta">
      {parts.map((part) => (
        <span key={part}>{part}</span>
      ))}
    </p>
  );
}

export function QbDownloadsOverview({ onClose }: { onClose: () => void }) {
  const t = useT();
  const locale = useLocale();
  const downloads = useQuery({
    queryKey: ["downloads-active"],
    queryFn: ({ signal }) => endpoints.activeDownloads(signal),
    refetchInterval: 5000,
    refetchIntervalInBackground: false,
    staleTime: 2000,
    // 弹窗重开先用上次数据渲染，刷新结果回来后再替换，避免闪空。
    placeholderData: (previous) => previous,
  });
  // 稳定引用：内联 `|| []` 每次渲染都是新数组，会让下面两个 useMemo 完全失效
  //（eslint exhaustive-deps 此前仅剩的两条 warning 即源于此）。
  const rows = useMemo(() => downloads.data?.items || [], [downloads.data]);
  const downloading = useMemo(() => rows.filter((row) => !row.waiting), [rows]);
  const waiting = useMemo(() => rows.filter((row) => row.waiting), [rows]);
  const renderRow = (row: ActiveDownloadRow) => {
    const progress = row.progress || { ratio: 0, percent: 0, total_size: 0, completed_size: 0, download_speed: 0 };
    const href = libraryHref(row.bangumi_id, "installment");
    return (
      <div className="qb-download-row" key={`${row.bangumi_id}:${row.episode}`}>
        <span className="qb-download-title">
          <a href={href}>{row.title}</a>
          <b>{t("tasks.qb.episode", { ep: row.display_episode ?? row.episode ?? "" })}</b>
        </span>
        <ProgressBar value={Math.max(0, Math.min(1, Number(progress.ratio || 0)))} />
        <span className="qb-download-meta">
          {Number(progress.percent || 0).toFixed(1)}%
          {formatSpeed(progress.download_speed) && <i>{formatSpeed(progress.download_speed)}</i>}
          {formatEta(progress.eta_seconds, t) && <i>{formatEta(progress.eta_seconds, t)}</i>}
          {progress.total_size > 0 && (
            <i>
              {formatSize(progress.completed_size)}/{formatSize(progress.total_size)}
            </i>
          )}
        </span>
      </div>
    );
  };
  const localeTag =
    locale === "zh-Hant" ? "zh-TW" : locale === "ja" ? "ja-JP" : locale === "en" ? "en-US" : "zh-CN";
  const updated = downloads.data?.updated_at
    ? new Date(downloads.data.updated_at).toLocaleTimeString(localeTag)
    : "";
  return (
    <Modal title={t("tasks.qbProgress")} onClose={onClose}>
      <div className="qb-downloads-modal">
        <div className="qb-download-modal-head">
          <span className="settings-help">
            {updated ? t("tasks.qb.updated", { time: updated }) : t("tasks.qb.liveHint")}
          </span>
          <GlassButton disabled={downloads.isFetching} onClick={() => void downloads.refetch()}>
            <RefreshCw size={15} />
            {t("tasks.refresh")}
          </GlassButton>
        </div>
        {downloads.error && (
          <p className="form-error">
            {downloads.error instanceof Error ? downloads.error.message : String(downloads.error)}
          </p>
        )}
        {rows.length === 0 ? (
          <p className="settings-help" role="status">
            {downloads.isLoading ? t("tasks.qb.loading") : t("tasks.qb.empty")}
          </p>
        ) : (
          <div className="qb-downloads">
            {downloading.length > 0 && (
              <div className="qb-download-group">
                <div className="qb-download-heading">
                  <Activity size={15} />
                  <b>{t("tasks.qb.downloading")}</b>
                  <span>{downloading.length}</span>
                </div>
                {downloading.map(renderRow)}
              </div>
            )}
            {waiting.length > 0 && (
              <div className="qb-download-group">
                <div className="qb-download-heading">
                  <Hourglass size={15} />
                  <b>{t("tasks.qb.waiting")}</b>
                  <span>{waiting.length}</span>
                </div>
                {waiting.map(renderRow)}
              </div>
            )}
          </div>
        )}
      </div>
    </Modal>
  );
}

export function matchesTaskFilter(job: Pick<Job, "status">, filter: TaskFilter): boolean {
  if (filter === "all") return true;
  if (filter === "active") return ["queued", "running", "canceling"].includes(job.status);
  if (filter === "attention") return ["failed", "waiting_input"].includes(job.status);
  return ["succeeded", "canceled"].includes(job.status);
}

export default function TasksPage({
  userId,
  canViewRescue = true,
  manageSettings = false,
}: {
  userId: string;
  canViewRescue?: boolean;
  manageSettings?: boolean;
}) {
  // 消息键查看时渲染（B1 i18n 样板）：切语即时重渲染，SSE 无需重连。
  const t = useT();
  const locale = useLocale();
  const [filter, setFilter] = useState<TaskFilter>("all");
  const [qbOpen, setQbOpen] = useState(false);
  const [reviewItemId, setReviewItemId] = useState<number | null>(null);
  const [traceJob, setTraceJob] = useState<Job | null>(null);
  const [searchParams] = useSearchParams();
  const focusJobId = searchParams.get("job") || "";
  const queryClient = useQueryClient();
  const [eventsLive, setEventsLive] = useState(false);
  const jobs = useQuery({
    ...jobsQueryOptions(userId, queryClient),
    refetchInterval: (query) => jobsPollingInterval(query.state.data?.jobs, eventsLive),
  });
  useEffect(() => connectJobEvents(queryClient, userId, setEventsLive), [queryClient, userId]);
  const action = useMutation({
    mutationFn: ({ id, action }: { id: string; action: "cancel" | "delete" }) => endpoints.jobAction(id, action),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["jobs"] }),
  });
  const aiRetry = useMutation({
    mutationFn: ({ id }: { id: string }) =>
      api<{ ok: boolean }>("/api/v1/aisubs/retry", { method: "POST", body: JSON.stringify({ job_id: id }) }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["jobs"] }),
  });
  const hardsubRetry = useMutation({
    mutationFn: ({ id }: { id: string }) =>
      api<{ ok: boolean }>("/api/v1/hardsub/retry", { method: "POST", body: JSON.stringify({ job_id: id }) }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["jobs"] }),
  });
  // 「查看任务」深链: /tasks?job=<id> 滚动定位并高亮对应行。
  useEffect(() => {
    if (!focusJobId || jobs.isLoading || !jobs.data) return;
    const element = document.getElementById(`task-${focusJobId}`);
    if (element) element.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [focusJobId, jobs.isLoading, jobs.data]);
  const seriesAction = useMutation({
    mutationFn: ({ key, same }: { key: string; same: boolean }) =>
      fetch(`/api/v1/series-reviews/${encodeURIComponent(key)}/resolve`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ same_series: same }),
      }).then(async (response) => {
        if (!response.ok) throw new Error(await response.text());
        return response.json();
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
      void queryClient.invalidateQueries({ queryKey: ["catalog"] });
    },
  });
  const rescue = useRescueTasks(userId, canViewRescue);
  const cloud = canViewRescue ? rescueRows(rescue.data) : [];
  const visibleCloud = matchingRescues(cloud, filter);
  const list = jobs.data?.jobs || [];
  const visibleJobs = list.filter((job) => matchesTaskFilter(job, filter));
  const actionError = action.error || seriesAction.error || aiRetry.error || hardsubRetry.error;
  const prefetchDownloads = () => {
    void queryClient.prefetchQuery({
      queryKey: ["downloads-active"],
      queryFn: ({ signal }) => endpoints.activeDownloads(signal),
      staleTime: 2000,
    });
  };
  const activeCloudTab = canViewRescue && filter !== "finished";
  const cloudFeedback =
    activeCloudTab &&
    (rescue.isLoading ||
      rescue.isError ||
      (filter === "all" && Boolean(rescue.data?.cleanup_pending || rescue.data?.released_videos)));
  const refreshAll = () => {
    void jobs.refetch();
    if (canViewRescue) void rescue.refetch();
  };
  return (
    <section className="page tasks-page">
      <header className="page-heading">
        <div>
          <span className="eyebrow">
            <Download size={15} /> {t("tasks.eyebrow")}
          </span>
          <h1>{t("tasks.title")}</h1>
          <p>{t("tasks.subtitle")}</p>
        </div>
        <div className="tasks-head-actions">
          <GlassButton
            onClick={() => setQbOpen(true)}
            onPointerEnter={prefetchDownloads}
            onFocus={prefetchDownloads}
          >
            <Download size={17} />
            {t("tasks.qbProgress")}
          </GlassButton>
          <GlassButton disabled={jobs.isFetching || (canViewRescue && rescue.isFetching)} onClick={refreshAll}>
            <RefreshCw size={17} />
            {t("tasks.refresh")}
          </GlassButton>
        </div>
      </header>
      <div className="task-filter-bar glass-band">
        <div className="segmented" role="group" aria-label={t("tasks.filterAria")}>
          {(
            [
              ["all", t("tasks.filterAll")],
              ["active", t("tasks.filterActive")],
              ["attention", t("tasks.filterAttention")],
              ["finished", t("tasks.filterFinished")],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              aria-pressed={filter === value}
              className={filter === value ? "active" : ""}
              onClick={() => setFilter(value)}
            >
              {label}
              <span>
                {list.filter((job) => matchesTaskFilter(job, value)).length + matchingRescues(cloud, value).length}
              </span>
            </button>
          ))}
        </div>
        <span aria-live="polite">{t("tasks.count", { count: visibleJobs.length + visibleCloud.length })}</span>
      </div>
      {activeCloudTab && (
        <PikPakRescueOverview
          data={rescue.data}
          rows={visibleCloud}
          loading={rescue.isLoading}
          refreshing={rescue.isFetching}
          failed={rescue.isError}
          refresh={() => void rescue.refetch()}
          manage={manageSettings}
          summary={filter === "all"}
        />
      )}
      {jobs.error && (
        <EmptyState
          title={t("tasks.errorTitle")}
          body={jobs.error.message}
          action={<GlassButton onClick={() => jobs.refetch()}>{t("tasks.reload")}</GlassButton>}
        />
      )}
      {actionError && (
        <p className="error-note" role="alert">
          {actionError.message}
        </p>
      )}
      {jobs.isLoading && <Skeleton lines={6} />}
      {!jobs.isLoading && !jobs.error && visibleJobs.length === 0 && !visibleCloud.length && !cloudFeedback && (
        <EmptyState
          title={filter === "all" ? t("tasks.emptyAll") : t("tasks.emptyCategory")}
          body={t("tasks.emptyBody")}
        />
      )}
      <div className="task-list">
        {visibleJobs.map((job) => {
          const active = ["queued", "running", "canceling"].includes(job.status);
          const waitingInput = job.status === "waiting_input";
          const createdLabel = jobTimeLabel(job.created_at, locale);
          const completedLabel = jobTimeLabel(job.completed_at, locale);
          return (
            <article
              id={`task-${job.id}`}
              className={`task-row ${job.status}${focusJobId === job.id ? " flash-highlight" : ""}`}
              key={job.id}
            >
              <div className="task-icon">
                {job.status === "succeeded" ? (
                  <CheckCircle2 />
                ) : job.status === "failed" ? (
                  <XCircle />
                ) : waitingInput ? (
                  <SearchCheck />
                ) : aiSubtitleJob(job) || aiSubtitleBatchJob(job) ? (
                  <Sparkles />
                ) : hardsubJob(job) ? (
                  <ScanText />
                ) : (
                  <Download />
                )}
              </div>
              <div className="task-content">
                <div className="task-title">
                  <strong>
                    {job.type === "pikpak_cleanup" ? t("tasks.pikpak.title.cleanup") : jobTitle(job, t)}
                  </strong>
                  <span>
                    {job.status === "queued"
                      ? t("tasks.status.queued")
                      : job.status === "running"
                        ? t("tasks.status.running")
                        : waitingInput
                          ? t("tasks.status.waiting_input")
                          : job.status === "succeeded"
                            ? t("tasks.status.succeeded")
                            : job.status === "failed"
                              ? t("tasks.status.failed")
                              : job.status === "canceling"
                                ? t("tasks.status.canceling")
                                : t("tasks.status.canceled")}
                  </span>
                </div>
                <p>{job.status === "failed" ? jobError(job, t) || jobMessage(job, t) : jobMessage(job, t)}</p>
                {["pikpak_retrieve", "pikpak_cleanup"].includes(job.type) &&
                  job.status === "failed" &&
                  job.error &&
                  job.message && <p className="task-retry-detail">{jobMessage(job, t)}</p>}
                {job.netdisk && <NetdiskProgressMeta view={job.netdisk} active={active} />}
                {aiSubtitleJob(job) && job.aisubs && <AiSubtitleStageStrip job={job} active={active} />}
                {hardsubJob(job) && job.hardsub && <HardsubStageStrip job={job} active={active} />}
                {aiSubtitleJob(job) && job.aisubs?.eta && active && (
                  <p className="ai-eta">{t("tasks.etaEstimate", { range: formatEtaRange(job.aisubs.eta) })}</p>
                )}
                {backfillJob(job) && <BackfillStageStrip job={job} />}
                {(job.result_steps?.length || 0) > 0 && (
                  <details className="task-steps" onClick={(event) => event.stopPropagation()}>
                    <summary>{t("tasks.stepsSummary")}</summary>
                    <ol>
                      {job.result_steps!.map((step, index) => (
                        <li key={index}>
                          <b>{step.title}</b>
                          <span>{step.detail}</span>
                        </li>
                      ))}
                    </ol>
                  </details>
                )}
                <div className="task-times">
                  {createdLabel && <span>{t("tasks.createdAt", { time: createdLabel })}</span>}
                  {completedLabel && <span>{t("tasks.completedAt", { time: completedLabel })}</span>}
                </div>
                {job.status !== "failed" && <ProgressBar value={Number(job.percent || 0) / 100} />}
              </div>
              <div className="task-actions">
                {agentTraceAvailable(job) && (
                  <GlassButton onClick={() => setTraceJob(job)}>
                    <BrainCircuit size={17} />
                    {t("tasks.aiTrace")}
                  </GlassButton>
                )}
                {aiSubtitleJob(job) && !active && job.status !== "succeeded" && (
                  <GlassButton
                    className="primary"
                    disabled={aiRetry.isPending}
                    onClick={() => aiRetry.mutate({ id: job.id })}
                  >
                    <RotateCcw size={17} />
                    {aiRetry.isPending ? t("tasks.retrying") : t("tasks.retry")}
                  </GlassButton>
                )}
                {hardsubJob(job) && (job.status === "failed" || job.status === "canceled") && (
                  <GlassButton
                    className="primary"
                    disabled={hardsubRetry.isPending}
                    onClick={() => hardsubRetry.mutate({ id: job.id })}
                  >
                    <RotateCcw size={17} />
                    {hardsubRetry.isPending ? t("tasks.retrying") : t("tasks.retry")}
                  </GlassButton>
                )}
                {(waitingInput || job.status === "failed") && backfillJob(job) && backfillNoticeLink(job) ? (
                  <a className="glass-button primary" href={backfillNoticeLink(job)}>
                    <SearchCheck size={17} />
                    {t("tasks.goDetail")}
                  </a>
                ) : waitingInput && job.type === "series_review" && job.series_pair ? (
                  <>
                    <GlassButton
                      className="primary"
                      disabled={seriesAction.isPending}
                      onClick={() => seriesAction.mutate({ key: job.series_pair!.key, same: true })}
                    >
                      <CheckCircle2 size={17} />
                      {t("tasks.sameSeries")}
                    </GlassButton>
                    <GlassButton
                      disabled={seriesAction.isPending}
                      onClick={() => seriesAction.mutate({ key: job.series_pair!.key, same: false })}
                    >
                      <XCircle size={17} />
                      {t("tasks.notSameSeries")}
                    </GlassButton>
                  </>
                ) : waitingInput && job.media_item_id ? (
                  <GlassButton className="primary" onClick={() => setReviewItemId(Number(job.media_item_id))}>
                    <SearchCheck size={17} />
                    {t("tasks.handle")}
                  </GlassButton>
                ) : active ? (
                  job.cancelable === false ? (
                    <span className="task-safe-label">{t("tasks.safeProcessing")}</span>
                  ) : (
                    <GlassButton
                      disabled={action.isPending}
                      onClick={() => action.mutate({ id: job.id, action: "cancel" })}
                    >
                      <XCircle size={17} />
                      {t("tasks.cancel")}
                    </GlassButton>
                  )
                ) : (
                  <GlassButton
                    disabled={action.isPending}
                    onClick={() => action.mutate({ id: job.id, action: "delete" })}
                  >
                    <Trash2 size={17} />
                    {t("tasks.delete")}
                  </GlassButton>
                )}
              </div>
            </article>
          );
        })}
      </div>
      {qbOpen && <QbDownloadsOverview onClose={() => setQbOpen(false)} />}
      {reviewItemId && <ScrapeReviewModal itemId={reviewItemId} onClose={() => setReviewItemId(null)} />}
      {traceJob && <AgentJobTraceModal job={traceJob} onClose={() => setTraceJob(null)} />}
    </section>
  );
}

/** AI 字幕任务的阶段时间线: 每个阶段带真实状态, 运行中显示具体操作说明。 */
function AiSubtitleStageStrip({ job, active }: { job: Job; active: boolean }) {
  const t = useT();
  const rawStages = job.aisubs?.stages || [];
  if (rawStages.length === 0) return null;
  // 历史任务的 queue 阶段可能停留在 running(旧后端没有在首个真实阶段
  // 开始时收尾); 任务已结束时统一收敛, 避免"已完成"卡片仍在转圈。
  const terminal = ["succeeded", "failed", "canceled"].includes(job.status);
  const ending = job.status === "failed" ? "failed" : job.status === "succeeded" ? "success" : "skipped";
  const stages = rawStages.map((stage) => {
    if (!terminal || (stage.status !== "running" && stage.status !== "pending")) return stage;
    return { ...stage, status: stage.status === "pending" && job.status === "succeeded" ? "skipped" : ending };
  });
  const meta: string[] = [];
  if (job.aisubs?.audio_seconds)
    meta.push(t("tasks.aisubs.audioMinutes", { minutes: Math.round(job.aisubs.audio_seconds / 60) }));
  if (job.aisubs?.cue_count) meta.push(t("tasks.aisubs.cues", { count: job.aisubs.cue_count }));
  if (job.aisubs?.usage_seconds)
    meta.push(t("tasks.aisubs.recognizedMinutes", { minutes: Math.round(job.aisubs.usage_seconds / 60) }));
  if (job.aisubs?.cost_usd) meta.push(t("tasks.aisubs.cost", { cost: job.aisubs.cost_usd.toFixed(4) }));
  return (
    <div className="ai-stage-block">
      <div className="ai-stage-strip" aria-label={t("tasks.stagesAria")}>
        {stages.map((stage) => (
          <span key={stage.key} className={`ai-stage ${stage.status}`} title={stage.detail || stage.label}>
            {stage.status === "running" ? <i className="ai-stage-spin" aria-hidden /> : null}
            {stage.label}
          </span>
        ))}
      </div>
      {active && stages.some((stage) => stage.status === "running" && stage.detail) ? (
        <p className="ai-stage-detail">
          {stages
            .filter((stage) => stage.status === "running" && stage.detail)
            .map((stage) => stage.detail)
            .join(" · ")}
        </p>
      ) : null}
      {meta.length > 0 && !active ? <p className="ai-stage-detail">{meta.join(" · ")}</p> : null}
    </div>
  );
}

/** 画面文字翻译任务的阶段时间线: 复用 ai-stage 样式。 */
function HardsubStageStrip({ job, active }: { job: Job; active: boolean }) {
  const t = useT();
  const rawStages = job.hardsub?.stages || [];
  if (rawStages.length === 0) return null;
  const terminal = ["succeeded", "failed", "canceled"].includes(job.status);
  const ending = job.status === "failed" ? "failed" : job.status === "succeeded" ? "success" : "skipped";
  const stages = rawStages.map((stage) => {
    if (!terminal || (stage.status !== "running" && stage.status !== "pending")) return stage;
    return { ...stage, status: stage.status === "pending" && job.status === "succeeded" ? "skipped" : ending };
  });
  const meta: string[] = [];
  if (job.hardsub?.video_seconds)
    meta.push(t("tasks.hardsub.videoMinutes", { minutes: Math.round((job.hardsub.video_seconds || 0) / 60) }));
  if (job.hardsub?.ocr_gpu) meta.push(t("tasks.hardsub.gpuInference"));
  const coverage = job.hardsub?.coverage;
  if (coverage?.observed)
    meta.push(t("tasks.hardsub.replaced", { replaced: coverage.replaced ?? 0, observed: coverage.observed }));
  if (coverage?.frames) meta.push(t("tasks.hardsub.framesModified", { count: coverage.frames }));
  return (
    <div className="ai-stage-block">
      <div className="ai-stage-strip" aria-label={t("tasks.stagesAria")}>
        {stages.map((stage) => (
          <span key={stage.key} className={`ai-stage ${stage.status}`} title={stage.detail || stage.label}>
            {stage.status === "running" ? <i className="ai-stage-spin" aria-hidden /> : null}
            {stage.label}
          </span>
        ))}
      </div>
      {active && stages.some((stage) => stage.status === "running" && stage.detail) ? (
        <p className="ai-stage-detail">
          {stages
            .filter((stage) => stage.status === "running" && stage.detail)
            .map((stage) => stage.detail)
            .join(" · ")}
        </p>
      ) : null}
      {meta.length > 0 && !active ? <p className="ai-stage-detail">{meta.join(" · ")}</p> : null}
    </div>
  );
}

/** 缺集自动补全的阶段与来源详情: 与小寻检索结果分离, 只呈现在任务列表。 */
function BackfillStageStrip({ job }: { job: Job }) {
  const t = useT();
  const view = job.backfill;
  if (!view) return null;
  const terminal = ["succeeded", "failed", "canceled"].includes(job.status);
  const ending = job.status === "failed" ? "failed" : job.status === "succeeded" ? "success" : "skipped";
  const stages = (view.stages || []).map((stage) => {
    if (!terminal || (stage.status !== "running" && stage.status !== "pending")) return stage;
    const detail =
      stage.key === "agent"
        ? ending === "success"
          ? t("tasks.backfill.agentDone")
          : t("tasks.backfill.agentIncomplete")
        : stage.detail;
    return { ...stage, status: ending, detail };
  });
  const meta: string[] = [];
  if (view.group_name) meta.push(t("tasks.backfill.groupName", { name: view.group_name }));
  if (view.official_airdate) meta.push(t("tasks.backfill.airdate", { date: view.official_airdate }));
  if (view.attempts) meta.push(t("tasks.backfill.attempts", { count: view.attempts }));
  if (view.source_title) meta.push(t("tasks.backfill.source", { name: view.source_title }));
  return (
    <div className="ai-stage-block">
      {stages.length > 0 && (
        <div className="ai-stage-strip" aria-label={t("tasks.backfillStagesAria")}>
          {stages.map((stage) => (
            <span key={stage.key} className={`ai-stage ${stage.status}`} title={stage.detail || stage.label}>
              {stage.status === "running" ? <i className="ai-stage-spin" aria-hidden /> : null}
              {stage.label}
            </span>
          ))}
        </div>
      )}
      {view.reason_text ? (
        <p className="ai-stage-detail">
          {view.reason_text}
          {meta.length > 0 ? ` · ${meta.join(" · ")}` : ""}
        </p>
      ) : meta.length > 0 ? (
        <p className="ai-stage-detail">{meta.join(" · ")}</p>
      ) : null}
    </div>
  );
}
