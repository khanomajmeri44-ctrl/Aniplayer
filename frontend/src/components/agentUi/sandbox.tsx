import { useEffect, useRef } from "react";
import { LoaderCircle } from "lucide-react";
import { tNow, useT } from "../../i18n";
import {
  isSafeStatePath,
  normalizeAgentUiAction,
  type AgentUiNode,
  type AgentUiValue,
} from "../../agentUi";
import { evaluateTemplate, writeStatePath } from "../../lib/agentUiExpression";
import { dispatchAgentUiAction, type AgentUiActionHandlers } from "./actions";

interface AgentUiSandboxProps {
  node: AgentUiNode;
  runId?: string;
  streaming?: boolean;
  state: Record<string, AgentUiValue>;
  scope: Record<string, unknown>;
  updateState: (updater: (current: Record<string, AgentUiValue>) => Record<string, AgentUiValue>) => void;
  handlers: AgentUiActionHandlers;
}

export function AgentUiSandbox({
  node,
  runId,
  streaming,
  state,
  scope,
  updateState,
  handlers,
}: AgentUiSandboxProps) {
  const t = useT();
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const stateRef = useRef(state);
  const scopeRef = useRef(scope);
  const handlersRef = useRef(handlers);
  useEffect(() => {
    stateRef.current = state;
    scopeRef.current = scope;
    handlersRef.current = handlers;
  });

  const rawHeight = typeof node.props.height === "number" ? node.props.height : 360;
  const height = Math.max(160, Math.min(900, rawHeight));
  const title = typeof node.props.title === "string" ? node.props.title : t("agent.sandbox.titleFallback");

  useEffect(() => {
    if (streaming || !runId) return;
    const listener = (event: MessageEvent) => {
      const iframeWindow = iframeRef.current?.contentWindow;
      if (!iframeWindow || event.source !== iframeWindow) return;
      const data = event.data;
      if (!data || typeof data !== "object") return;
      const payload = data as Record<string, unknown>;
      if (
        payload.source !== "aniplayer-agent-ui"
        || payload.runId !== runId
        || payload.nodeId !== node.id
      ) {
        return;
      }

      if (payload.type === "ready") {
        iframeWindow.postMessage(
          { source: "aniplayer-agent-host", runId, nodeId: node.id, type: "state", state: stateRef.current },
          "*",
        );
        return;
      }

      if (payload.type === "state" && payload.state && typeof payload.state === "object" && !Array.isArray(payload.state)) {
        const patch = payload.state as Record<string, unknown>;
        updateState(current => {
          let next = current;
          for (const [key, val] of Object.entries(patch).slice(0, 32)) {
            if (!isSafeStatePath(key)) continue;
            if (val === null || typeof val === "boolean" || typeof val === "number" || typeof val === "string") {
              next = writeStatePath(next, key, val);
            }
          }
          return next;
        });
        return;
      }

      if (payload.type === "action") {
        const safeAction = normalizeAgentUiAction(payload.action);
        if (!safeAction) return;
        if (safeAction.type === "send") {
          // 沙箱内脚本能编程触发 action 消息(无需用户手势); send 会以当前用户
          // 发起新一轮 agent 会话。真实按钮点击(React 组件)天然带手势, 只有
          // 必须先求值模板再展示完整文本给用户确认, 确认后直接发送字面量,
          // 阻断「模板插值/截断藏匿恶意指令」与「网页→沙箱→新会话」静默环。
          // 确认能力不可用时默认拒绝(fail-closed)。
          const confirmFn = typeof window.confirm === "function" ? window.confirm.bind(window) : null;
          if (!confirmFn) return;
          const evaluated = evaluateTemplate(safeAction.message || "", scopeRef.current);
          const resolved = (
            typeof evaluated === "string"
              ? evaluated
              : typeof evaluated === "number" || typeof evaluated === "boolean"
                ? String(evaluated)
                : ""
          ).trim().slice(0, 1_000);
          if (!resolved) return;
          // tNow: 事件回调内取当前语言（非渲染上下文）。
          if (!confirmFn(tNow("agent.sandbox.confirmSend", { content: resolved }))) return;
          handlersRef.current.onSend(resolved);
          return;
        }
        dispatchAgentUiAction(safeAction, scopeRef.current, updateState, handlersRef.current);
      }
    };
    window.addEventListener("message", listener);
    return () => window.removeEventListener("message", listener);
  }, [streaming, runId, node.id, updateState]);

  useEffect(() => {
    if (streaming || !runId) return;
    const iframeWindow = iframeRef.current?.contentWindow;
    if (!iframeWindow) return;
    iframeWindow.postMessage(
      { source: "aniplayer-agent-host", runId, nodeId: node.id, type: "state", state },
      "*",
    );
  }, [state, streaming, runId, node.id]);

  if (streaming || !runId) {
    return (
      <div className="agent-ui-sandbox-placeholder" style={{ minHeight: Math.min(height, 200) }}>
        <LoaderCircle size={16} className="spin" />
        <span>{t("agent.sandbox.generating")}</span>
      </div>
    );
  }

  const src = `/api/v1/agent/ui/sandbox/${encodeURIComponent(runId)}/${encodeURIComponent(node.id)}`;

  return (
    <div className="agent-ui-sandbox-wrap">
      <iframe
        ref={iframeRef}
        className="agent-ui-sandbox-frame"
        title={title}
        src={src}
        sandbox="allow-scripts"
        referrerPolicy="no-referrer"
        style={{ height }}
      />
    </div>
  );
}
