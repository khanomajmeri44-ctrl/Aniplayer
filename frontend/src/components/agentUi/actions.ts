import {
  isSafeExternalUrl,
  isSafeInternalPath,
  isSafeStatePath,
  type AgentUiAction,
  type AgentUiValue,
} from "../../agentUi";
import { tNow } from "../../i18n";
import { copyText } from "../../lib/clipboard";
import { evaluateTemplate, writeStatePath } from "../../lib/agentUiExpression";

export interface AgentUiActionHandlers {
  onNavigate: (path: string) => void;
  onSend: (message: string) => void;
  onNotice: (message: string) => void;
}

function toSafeUiValue(value: unknown, depth = 0): AgentUiValue {
  if (depth > 8) return null;
  if (value === null || value === undefined) return null;
  if (typeof value === "boolean" || typeof value === "number") return Number.isFinite(Number(value)) ? value : null;
  if (typeof value === "string") return value.slice(0, 8_000);
  if (Array.isArray(value)) return value.slice(0, 240).map(item => toSafeUiValue(item, depth + 1));
  if (typeof value === "object") {
    const out: Record<string, AgentUiValue> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>).slice(0, 80)) {
      if (k === "__proto__" || k === "prototype" || k === "constructor") continue;
      out[k.slice(0, 80)] = toSafeUiValue(v, depth + 1);
    }
    return out;
  }
  return null;
}

function toText(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return "";
}

export function dispatchAgentUiAction(
  action: AgentUiAction,
  scope: Record<string, unknown>,
  updateState: (updater: (current: Record<string, AgentUiValue>) => Record<string, AgentUiValue>) => void,
  handlers: AgentUiActionHandlers,
): void {
  if (action.type === "navigate") {
    const evaluated = evaluateTemplate(action.path || "", scope);
    const safePath = isSafeInternalPath(toText(evaluated));
    if (safePath) {
      handlers.onNavigate(safePath);
    } else {
      handlers.onNotice(tNow("agent.actions.navigateBlocked"));
    }
    return;
  }

  if (action.type === "external") {
    const evaluated = evaluateTemplate(action.href || "", scope);
    const safeHref = isSafeExternalUrl(toText(evaluated));
    if (safeHref) {
      window.open(safeHref, "_blank", "noopener,noreferrer");
    } else {
      handlers.onNotice(tNow("agent.actions.externalBlocked"));
    }
    return;
  }

  if (action.type === "copy") {
    const evaluated = evaluateTemplate(action.text || "", scope);
    const content = toText(evaluated);
    if (!content) return;
    void copyText(content).then(result => {
      handlers.onNotice(result.ok ? tNow("agent.actions.copied") : tNow("agent.actions.copyFailed"));
    });
    return;
  }

  if (action.type === "set") {
    const updates = action.updates;
    if (!updates) return;
    const evaluatedEntries: Array<[string, AgentUiValue]> = [];
    for (const [path, rawVal] of Object.entries(updates)) {
      if (!isSafeStatePath(path)) continue;
      const evaluated = evaluateTemplate(rawVal, scope);
      evaluatedEntries.push([path, toSafeUiValue(evaluated)]);
    }
    if (!evaluatedEntries.length) return;
    updateState(current => {
      let next = current;
      for (const [path, value] of evaluatedEntries) {
        next = writeStatePath(next, path, value);
      }
      return next;
    });
    return;
  }

  if (action.type === "send") {
    const evaluated = evaluateTemplate(action.message || "", scope);
    const message = toText(evaluated).trim();
    if (message) {
      handlers.onSend(message.slice(0, 1_000));
    }
  }
}
