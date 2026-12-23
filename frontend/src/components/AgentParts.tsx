import { AlertTriangle, Bot, Check, Circle, ExternalLink, Library, LoaderCircle, Search, Sparkles } from "lucide-react";
import type { AgentApproval } from "../types";
import { tNow, useT } from "../i18n";
import { GlassButton } from "./Ui";

export function AgentActivity({ log, running, includeThink = false }: { log?: Array<{ kind: string; text: string }>; running?: boolean; includeThink?: boolean }) {
  const t = useT();
  // think(思维链)默认仍不在聊天面板展示; 任务列表「查看 AI 过程」追踪
  // 视图传 includeThink 显式打开。
  const lines = (log || []).filter((line) => includeThink || line.kind !== "think");
  if (!lines.length && !running) return null;
  return <div className="agent-activity" aria-live="polite">
    {lines.map((line, index) => {
      const kind = line.kind || "info";
      const icon = kind === "think" ? <Bot size={13} /> : kind === "tool" ? <Search size={13} /> : kind === "stage" ? <Check size={13} /> : kind === "usage" ? <Sparkles size={13} /> : kind === "cloud" ? <Sparkles size={13} /> : kind === "external" ? <ExternalLink size={13} /> : kind === "local" ? <Library size={13} /> : kind === "filter" ? <Check size={13} /> : <Circle size={13} />;
      return <div key={index} className={`agent-activity-line ${kind}`}><span>{icon}</span><p>{line.text}</p></div>;
    })}
    {running && <div className="agent-activity-line running"><span><LoaderCircle size={13} /></span><p>{t("agent.activity.searching")}</p></div>}
  </div>;
}

export function AgentApprovals({ approvals, runId, confirmPending, confirmedActions, onConfirm }: {
  approvals: AgentApproval[];
  runId: string;
  confirmPending: boolean;
  confirmedActions: string[];
  onConfirm: (runId: string, proposalId: string) => void;
}) {
  const actionable = approvals.filter((approval) => approval.action);
  if (!actionable.length) return null;
  // tNow 而非 useT: 本组件被 lib/agentChat.test.ts 以 renderToStaticMarkup 渲染，
  // useSyncExternalStore 在静态渲染下缺 getServerSnapshot 会抛错；父组件均订阅
  // locale，重渲染时取值一致。
  return <div className="agent-fixes agent-approvals" role="list" aria-label={tNow("agent.approvals.label")}>
    <div className="agent-fixes-head"><AlertTriangle size={14} /><b>{tNow("agent.approvals.title")}</b><small>{tNow("agent.approvals.hint")}</small></div>
    {actionable.map((approval) => {
      const action = approval.action!;
      const done = confirmedActions.includes(action.id) || ["queued", "completed"].includes(action.state);
      return <div key={action.id} className="agent-fix-row" role="listitem">
        <div className="agent-fix-info">
          <b>{approval.title}</b>
          <span className={action.type === "quark_file_operation" ? "agent-approval-path" : undefined}>{approval.operation === "move" ? `${approval.source} → ${approval.destination}` : approval.operation === "mkdir" ? approval.destination : approval.source}</span>
          {approval.reason && <span>{tNow("agent.approvals.reason", { reason: approval.reason })}</span>}
          {approval.approval_reason && <span>{approval.approval_reason}</span>}
          {action.source_label && <span>{action.source_label}</span>}
        </div>
        <GlassButton className="agent-confirm-action" disabled={confirmPending || done} onClick={() => onConfirm(runId, action.id)}>
          {done ? <><Check size={15} />{tNow("agent.approvals.executed")}</> : <><AlertTriangle size={15} />{action.label || tNow("agent.approvals.confirmAction")}</>}
        </GlassButton>
      </div>;
    })}
  </div>;
}
