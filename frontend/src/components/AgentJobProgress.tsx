import { AlertCircle, CheckCircle2, Clock3, LoaderCircle } from "lucide-react";
import { Link } from "react-router-dom";
import { tNow, type MessageKey } from "../i18n";
import type { AgentJobRef, Job } from "../types";
import { ProgressBar } from "./Ui";

const STATUS_KEYS: Record<Job["status"], MessageKey> = {
  queued: "agent.jobProgress.statusQueued",
  running: "agent.jobProgress.statusRunning",
  waiting_input: "agent.jobProgress.statusWaitingInput",
  canceling: "agent.jobProgress.statusCanceling",
  canceled: "agent.jobProgress.statusCanceled",
  succeeded: "agent.jobProgress.statusSucceeded",
  failed: "agent.jobProgress.statusFailed",
};

const ACTIVE = new Set<Job["status"]>(["queued", "running", "canceling"]);

export function AgentJobProgress({ jobs, tasks = [] }: { jobs?: AgentJobRef[]; tasks?: Job[] }) {
  // tNow 而非 useT: 本组件被 AgentJobProgress.test.tsx 以 renderToStaticMarkup 渲染，
  // useSyncExternalStore 在静态渲染下缺 getServerSnapshot 会抛错；父组件均订阅
  // locale，重渲染时取值一致。
  if (!jobs?.length) return null;
  return (
    <div className="agent-job-progress-list">
      {jobs.map((reference) => {
        const job = tasks.find((task) => task.id === reference.job_id);
        const title = job?.title || reference.title || tNow("agent.jobProgress.fallbackTitle");
        const percent = Math.max(0, Math.min(100, Number(job?.percent) || 0));
        const active = job ? ACTIVE.has(job.status) : false;
        const batch = job?.aisubs_batch;
        const progressLabel = batch?.total_episodes
          ? tNow("agent.jobProgress.episodesLabel", { done: batch.completed_episodes || 0, total: batch.total_episodes })
          : `${percent}%`;
        return (
          <section className="agent-job-progress" key={reference.job_id} aria-label={title}>
            <div className="agent-job-progress-head">
              <b>{title}</b>
              <span className={`agent-job-progress-status ${job?.status || "unknown"}`}>
                {active ? <LoaderCircle size={13} className="spin" /> : job?.status === "succeeded" ? <CheckCircle2 size={13} /> : job?.status === "failed" ? <AlertCircle size={13} /> : <Clock3 size={13} />}
                {job ? tNow(STATUS_KEYS[job.status]) : tNow("agent.jobProgress.submitted")}
              </span>
            </div>
            {job ? (
              <div role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent} aria-label={progressLabel}>
                <ProgressBar value={percent / 100} />
              </div>
            ) : (
              <p className="agent-job-progress-note">{tNow("agent.jobProgress.submittedNote")}</p>
            )}
            {active && job?.message && <p className="agent-job-progress-note">{job.message}</p>}
            {job?.status === "failed" && job.error && <p className="agent-job-progress-error">{job.error}</p>}
            {job?.status === "succeeded" && job.result_message && <p className="agent-job-progress-note">{job.result_message}</p>}
            {job && <Link className="agent-job-progress-link" to={`/tasks?job=${encodeURIComponent(job.id)}`}>{tNow("agent.jobProgress.viewDetail")}</Link>}
          </section>
        );
      })}
    </div>
  );
}
