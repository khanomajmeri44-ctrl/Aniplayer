import { tNow } from "../i18n";
import type { AgentMessage, AgentRun, AgentTokenUsage } from "../types";

export function formatAgentThreadTime(value: number): string {
  if (!value) return "";
  const diff = Math.max(0, Date.now() / 1000 - value);
  if (diff < 60) return tNow("agent.chat.timeJustNow");
  if (diff < 3600) return tNow("agent.chat.minutesAgo", { minutes: Math.floor(diff / 60) });
  if (diff < 86400) return tNow("agent.chat.hoursAgo", { hours: Math.floor(diff / 3600) });
  if (diff < 86400 * 7) return tNow("agent.chat.daysAgo", { days: Math.floor(diff / 86400) });
  return new Date(value * 1000).toLocaleDateString();
}
export function shouldRestoreRecentAgent(allowed: boolean, currentRunId: string, recentCount: number): boolean {
  return allowed && !currentRunId && recentCount > 0;
}
export function agentRunActive(run?: AgentRun | null): boolean {
  return !!run && ["queued", "planning", "researching", "composing"].includes(run.status);
}
export function mergeAgentMessages(messages: AgentMessage[], run?: AgentRun | null): AgentMessage[] {
  const result = run?.result;
  if (!run || run.status !== "completed" || !result || (!result.answer && !(result.ui || []).length)) return messages;
  const payload: AgentMessage["payload"] = {
    kind: result.conversation_only ? "conversation" : result.awaiting_clarification ? "clarification" : "recommendation",
    run_id: run.id, ui: result.ui || [], items: result.items || [], fixes: result.fixes || [], approvals: result.approvals || [], resources: result.resources || [], jobs: result.jobs || [], steps: result.steps || [],
    stages: result.stages || [], log: result.log || [], model_used: result.model_used, model_mode: result.model_mode, usage: result.usage, model_warning: result.model_warning,
  };
  const index = messages.findIndex(message => message.role === "assistant" && message.payload?.run_id === run.id && message.payload.kind !== "download_status");
  if (index >= 0) return messages;
  // Historical messages may predate run_id payloads. Match only the latest answer.
  const last = messages.at(-1);
  if (last?.role === "assistant" && !last.payload?.run_id && last.content === (result.answer || "")) {
    return [...messages.slice(0, -1), { ...last, payload }];
  }
  const status = messages.findIndex(m => m.payload?.run_id === run.id && m.payload.kind === "download_status");
  const copy = [...messages];
  copy.splice(status < 0 ? copy.length : status, 0, { id: `run-${run.id}`, thread_id: run.thread_id, role: "assistant", content: result.answer || "", citations: [], payload, created_at: run.updated_at });
  return copy;
}

export function safeAgentLink(value: string): string | undefined {
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password ? url.href : undefined;
  } catch { return undefined; }
}

/** Display hostname for a harvested resource; model output may be any string,
 * so an invalid/non-network URL degrades to "" instead of throwing in render. */
export function agentResourceHost(value: string): string {
  if (!value || value.startsWith("magnet:")) return "";
  try { return new URL(value).hostname; } catch { return ""; }
}

/** 将本轮 Token 消耗格式化为紧凑标签（优先呈现总计、输入/输出，及 GLM 缓存/推理明细）。 */
export function formatAgentTokenUsage(usage?: AgentTokenUsage | null): string {
  if (!usage || !(usage.total_tokens > 0)) return "";
  const fmt = (n: number) => Math.max(0, Math.round(n)).toLocaleString("en-US");
  const joiner = tNow("agent.chat.usageJoiner");
  const extras: string[] = [];
  if (usage.cached_tokens && usage.cached_tokens > 0) extras.push(tNow("agent.chat.usageCached", { count: fmt(usage.cached_tokens) }));
  if (usage.reasoning_tokens && usage.reasoning_tokens > 0) extras.push(tNow("agent.chat.usageReasoning", { count: fmt(usage.reasoning_tokens) }));
  const base = tNow("agent.chat.usageTotal", { total: fmt(usage.total_tokens), input: fmt(usage.prompt_tokens), output: fmt(usage.completion_tokens) });
  return extras.length ? `${base}${joiner}${extras.join(joiner)}` : base;
}

/** 鼠标悬停提示：展示本轮总消耗及各推理轮次的逐轮 Token 明细。 */
export function formatAgentUsageTooltip(usage?: AgentTokenUsage | null): string {
  if (!usage || !(usage.total_tokens > 0)) return "";
  const fmt = (n: number) => Math.max(0, Math.round(n)).toLocaleString("en-US");
  const lines = [formatAgentTokenUsage(usage)];
  if (usage.rounds && usage.rounds.length > 0) {
    for (const r of usage.rounds) {
      const rExtras: string[] = [];
      if (r.cached_tokens && r.cached_tokens > 0) rExtras.push(tNow("agent.chat.usageCached", { count: fmt(r.cached_tokens) }));
      if (r.reasoning_tokens && r.reasoning_tokens > 0) rExtras.push(tNow("agent.chat.usageReasoning", { count: fmt(r.reasoning_tokens) }));
      const suffix = rExtras.length ? tNow("agent.chat.usageRoundSuffix", { extras: rExtras.join(" / ") }) : "";
      lines.push(tNow("agent.chat.usageRound", { round: r.round, total: fmt(r.total_tokens), input: fmt(r.prompt_tokens), output: fmt(r.completion_tokens) }) + suffix);
    }
  }
  return lines.join("\n");
}
