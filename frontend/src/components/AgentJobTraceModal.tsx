import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { BrainCircuit, CheckCircle2, Circle, LoaderCircle, Search, XCircle } from "lucide-react";
import { useT } from "../i18n";
import { endpoints } from "../lib/api";
import type { Job } from "../types";
import { AgentActivity } from "./AgentParts";
import { EmptyState, Modal, Skeleton } from "./Ui";

const ACTIVE_STATUSES = new Set(["queued", "running", "canceling"]);

/** 任务列表「查看 AI 过程」: 还原 agent 下载/找番任务的思维链与检索过程。 */
export default function AgentJobTraceModal({ job, onClose }: { job: Job; onClose: () => void }) {
  const t = useT();
  const running = ACTIVE_STATUSES.has(job.status);
  const trace = useQuery({
    queryKey: ["agent-job-trace", job.id],
    queryFn: ({ signal }) => endpoints.agentJobTrace(job.id, signal),
    // 任务进行中每 3s 刷新思维链; 结束后一次即可。
    refetchInterval: running ? 3000 : false,
  });
  const data = trace.data;
  const run = data?.run;
  return (
    <Modal title={t("agent.trace.title")} className="agent-trace-modal" onClose={onClose} wide>
      <div className="agent-trace">
        {trace.isLoading && <Skeleton lines={6} />}
        {trace.error && (
          <EmptyState title={t("agent.trace.loadFailed")} body={trace.error.message} action={<GlassButtonPlain onClick={() => trace.refetch()}>{t("agent.trace.reload")}</GlassButtonPlain>} />
        )}
        {data && (
          <>
            <div className={`agent-trace-job ${data.job.status}`}>
              <span className="agent-trace-job-icon">
                {data.job.status === "succeeded" ? <CheckCircle2 size={16} /> : data.job.status === "failed" ? <XCircle size={16} /> : running ? <LoaderCircle size={16} className="spin" /> : <Circle size={16} />}
              </span>
              <div>
                <strong>{data.job.title || job.title}</strong>
                <p>{data.job.message || data.job.error || (running ? t("agent.trace.runningNote") : t("agent.trace.finishedNote"))}</p>
              </div>
            </div>
            {!run && (
              <EmptyState
                title={t("agent.trace.noRun")}
                body={data.job.type === "agent_download" ? t("agent.trace.noRunDownloadBody") : t("agent.trace.noRunBody")}
              />
            )}
            {run && (
              <>
                <div className="agent-trace-summary">
                  <span><b>{t("agent.trace.query")}</b><i>{run.query || "—"}</i></span>
                  <span><b>{t("agent.trace.status")}</b><i>{run.status === "completed" ? t("agent.trace.statusCompleted") : run.status === "failed" ? t("agent.trace.statusFailed") : run.status === "canceled" ? t("agent.trace.statusCanceled") : t("agent.trace.statusOngoing")}{run.mode ? ` · ${run.mode}` : ""}</i></span>
                  {run.error && <span className="agent-trace-error"><b>{t("agent.trace.error")}</b><i>{run.error}</i></span>}
                  {run.answer && <span><b>{t("agent.trace.answer")}</b><i className="agent-trace-answer">{run.answer.replace(/\*\*/g, "")}</i></span>}
                </div>
                {(run.steps.length > 0 || Object.keys(run.retrieval_stats.tool_calls || {}).length > 0) && (
                  <div className="agent-trace-meta">
                    {run.steps.length > 0 && (
                      <div className="agent-trace-steps">
                        {run.steps.map((step) => (
                          <div key={step.id} className={`agent-trace-step ${step.status}`}>
                            {step.status === "completed" ? <CheckCircle2 size={13} /> : step.status === "running" ? <LoaderCircle size={13} className="spin" /> : <Circle size={13} />}
                            <span>{step.title}{step.detail ? `：${step.detail}` : ""}</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {Object.keys(run.retrieval_stats.tool_calls || {}).length > 0 && (
                      <div className="agent-trace-tools">
                        <b>{t("agent.trace.toolCalls")}</b>
                        {Object.entries(run.retrieval_stats.tool_calls || {}).map(([name, count]) => (
                          <span key={name} className="agent-trace-tool-pill">{name} × {count}</span>
                        ))}
                      </div>
                    )}
                  </div>
                )}
                {data.proposal?.source_audit && data.proposal.source_audit.length > 0 && (
                  <div className="agent-trace-audit">
                    <b><Search size={13} />{t("agent.trace.audit")}</b>
                    <table>
                      <tbody>
                        {data.proposal.source_audit.map((row, index) => (
                          <tr key={index}>
                            <td>{row.source}</td>
                            <td>{row.status === "selected" ? t("agent.trace.auditSelected") : row.status === "checked" ? t("agent.trace.auditChecked", { count: row.candidates ?? 0 }) : t("agent.trace.auditUnavailable")}</td>
                            <td>{row.detail}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                <details className="agent-trace-chain" open>
                  <summary><BrainCircuit size={14} />{t("agent.trace.chainTitle")}{run.log.length > 0 ? t("agent.trace.chainCount", { count: run.log.length }) : ""}</summary>
                  {run.log.length > 0 ? (
                    <AgentActivity log={run.log} includeThink running={running && !run.answer} />
                  ) : (
                    <p className="settings-help">{running ? t("agent.trace.chainPending") : t("agent.trace.chainEmpty")}</p>
                  )}
                </details>
                {!running && (
                  <p className="agent-trace-hint">{t("agent.trace.hint")}</p>
                )}
              </>
            )}
          </>
        )}
      </div>
    </Modal>
  );
}

function GlassButtonPlain({ children, onClick }: { children: ReactNode; onClick: () => void }) {
  return <button className="glass-button" onClick={onClick}>{children}</button>;
}
