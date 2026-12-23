import { useT, type TranslateFn } from "../../i18n";
import { stageText } from "../../lib/catalogText";
import { formatEpisodeDownloadPercent } from "../../lib/episodeDownloadDisplay";
import type { QbTaskSummary } from "../../types";

const stageByState: Record<string, string> = {
  allocating: "allocating",
  checkingdl: "checking",
  checkingup: "checking",
  checkingresumedata: "preparing",
  error: "error",
  forcedmetadl: "metadata",
  metadl: "metadata",
  missingfiles: "error",
  moving: "moving",
  pauseddl: "paused",
  queueddl: "queued",
  queuedup: "queued",
  stalleddl: "stalled",
  stoppeddl: "paused",
};

function sourceStatus(task: QbTaskSummary) {
  const progress = Number(task.progress ?? 0);
  const stage = stageByState[String(task.state || "").toLowerCase()];
  const waiting = stage === "paused" || stage === "queued" || stage === "stalled";
  const tone = stage === "error" ? "failed"
    : progress >= 1 && (!stage || waiting) ? "done"
    : stage && !waiting ? "processing"
    : stage === "paused" || stage === "queued" ? stage : "active";
  return { progress, stage, tone };
}

export function episodeSourceBadge(tasks: QbTaskSummary[], t: TranslateFn) {
  if (tasks.length < 2) return null;
  const states = tasks.map(sourceStatus);
  const failed = states.filter(({ tone }) => tone === "failed").length;
  if (failed) return { tone: "failed", text: t("catalog.sourceBadge.failed", { count: failed }) };
  const processing = states.find(({ tone }) => tone === "processing");
  if (processing) return { tone: "active", text: stageText(processing.stage, t) };
  const done = states.filter(({ tone }) => tone === "done").length;
  if (done) return { tone: "done", text: t("catalog.sourceBadge.done", { count: done }) };
  const active = states.filter(({ tone }) => tone === "active");
  if (active.length) {
    const percent = formatEpisodeDownloadPercent(active.reduce((sum, entry) => sum + entry.progress, 0) / active.length);
    return { tone: "active", text: t("catalog.sourceBadge.active", { count: active.length, percent }) };
  }
  const queued = states.filter(({ tone }) => tone === "queued").length;
  if (queued) return { tone: "queued", text: t("catalog.sourceBadge.queued", { count: queued }) };
  return { tone: "queued", text: t("catalog.stage.paused") };
}

export function EpisodeDownloadSources({ tasks }: { tasks: QbTaskSummary[] }) {
  const t = useT();
  if (tasks.length < 2) return null;
  return <div className="episode-sources">{tasks.map((task, index) => {
    const { progress, stage, tone } = sourceStatus(task);
    const done = tone === "done";
    const label = done ? t("catalog.status.downloaded") : stageText(stage, t) || t("catalog.stage.downloading");
    const rowTone = tone === "processing" || tone === "queued" ? "active" : tone;
    return <div key={index} className={`episode-source-row tone-${rowTone}`}>
      <b>{task.name || t("detail.sources.sourceN", { n: index + 1 })}</b>
      <span>{label} · {formatEpisodeDownloadPercent(progress)}%</span>
    </div>;
  })}</div>;
}
