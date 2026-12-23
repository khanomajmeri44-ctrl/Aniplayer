import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { Sparkles } from "lucide-react";
import { useT } from "../../i18n";
import {
  MAX_AGENT_UI_DEPTH,
  MAX_AGENT_UI_ITEMS,
  MAX_AGENT_UI_NODES,
  normalizeAgentUiDocument,
  type AgentUiDocument,
  type AgentUiNode,
  type AgentUiStream,
  type AgentUiValue,
} from "../../agentUi";
import { buildAgentUiScope, evaluateExpression, evaluateTemplate, readStatePath } from "../../lib/agentUiExpression";
import { parseStreamingAgentUi } from "../../lib/agentUiStream";
import type { AgentUiActionHandlers } from "./actions";
import { AgentUiChart, AgentUiMap, AgentUiSvg } from "./charts";
import { renderPrimitiveNode } from "./primitives";
import { AgentUiSandbox } from "./sandbox";
import "./agentUi.css";

interface AgentUiRendererProps {
  document: AgentUiDocument;
  runId?: string;
  streaming?: boolean;
  handlers: AgentUiActionHandlers;
}

export function AgentUiRenderer({ document, runId, streaming = false, handlers }: AgentUiRendererProps) {
  const t = useT();
  const [state, setState] = useState<Record<string, AgentUiValue>>(() => ({ ...(document.state || {}) }));
  const hydratedKeys = useRef<Set<string>>(new Set(Object.keys(document.state || {})));

  useEffect(() => {
    if (!document.state) return;
    setState(current => {
      let changed = false;
      const next = { ...current };
      for (const [key, val] of Object.entries(document.state!)) {
        if (!hydratedKeys.current.has(key) || !(key in current)) {
          next[key] = val;
          hydratedKeys.current.add(key);
          changed = true;
        }
      }
      return changed ? next : current;
    });
  }, [document.state]);

  const budget = { rendered: 0 };

  function renderSingleNode(
    node: AgentUiNode,
    locals: Record<string, unknown>,
    depth: number,
    key: string,
  ): ReactNode {
    if (depth > MAX_AGENT_UI_DEPTH || budget.rendered >= MAX_AGENT_UI_NODES) return null;
    budget.rendered += 1;

    const scope = buildAgentUiScope(state, locals);
    const evaluatedProps = evaluateTemplate(node.props, scope) as Record<string, unknown>;

    if (evaluatedProps.visible === false || evaluatedProps.hidden === true) {
      return null;
    }

    if (node.type === "chart") {
      return <AgentUiChart key={key} props={evaluatedProps} />;
    }
    if (node.type === "svg") {
      return <AgentUiSvg key={key} node={node} scope={scope} />;
    }
    if (node.type === "map") {
      return <AgentUiMap key={key} props={evaluatedProps} />;
    }
    if (node.type === "html") {
      return (
        <AgentUiSandbox
          key={key}
          node={{ ...node, props: evaluatedProps as Record<string, AgentUiValue> }}
          runId={runId}
          streaming={streaming}
          state={state}
          scope={scope}
          updateState={setState}
          handlers={handlers}
        />
      );
    }

    const renderChildren = (children?: AgentUiNode[], extraLocals?: Record<string, unknown>): ReactNode[] => {
      if (!children || !children.length) return [];
      const childLocals = extraLocals ? { ...locals, ...extraLocals } : locals;
      return children.map((child, idx) => renderNodeWithEach(child, childLocals, depth + 1, `${child.id}-${idx}`));
    };

    const element = renderPrimitiveNode(node, evaluatedProps, {
      state,
      scope,
      updateState: setState,
      handlers,
      renderChildren,
    });

    return element !== null ? <Fragment key={key}>{element}</Fragment> : null;
  }

  function resolveEachItems(expr: string, scope: Record<string, unknown>): unknown[] | null {
    const trimmed = expr.trim();
    if (!trimmed) return null;
    let evaluated: unknown = trimmed.includes("{{")
      ? evaluateTemplate(trimmed, scope)
      : readStatePath(state, trimmed);
    if (!Array.isArray(evaluated) && !trimmed.includes("{{")) {
      evaluated = evaluateExpression(trimmed, scope);
    }
    return Array.isArray(evaluated) && evaluated.length ? evaluated : null;
  }

  function hasRenderableContent(
    node: AgentUiNode,
    locals: Record<string, unknown>,
    depth: number,
  ): boolean {
    if (depth > MAX_AGENT_UI_DEPTH) return false;
    const scope = buildAgentUiScope(state, locals);
    if (node.each) {
      const items = resolveEachItems(node.each.items, scope);
      if (!items) return false;
      const alias = node.each.as;
      return items.slice(0, MAX_AGENT_UI_ITEMS).some((item, idx) =>
        hasRenderableContent({ ...node, each: undefined }, { ...locals, [alias]: item, index: idx }, depth),
      );
    }
    const evaluatedProps = evaluateTemplate(node.props, scope) as Record<string, unknown>;
    if (evaluatedProps.visible === false || evaluatedProps.hidden === true) return false;
    const children = node.children || [];
    if (node.type === "stack" || node.type === "row" || node.type === "grid" || node.type === "carousel") {
      return children.some(child => hasRenderableContent(child, locals, depth + 1));
    }
    if (node.type === "card") {
      const hasHead = Boolean(
        (typeof evaluatedProps.title === "string" && evaluatedProps.title.trim())
        || (typeof evaluatedProps.subtitle === "string" && evaluatedProps.subtitle.trim()),
      );
      return hasHead || children.some(child => hasRenderableContent(child, locals, depth + 1));
    }
    if (node.type === "text") {
      const content = evaluatedProps.text ?? evaluatedProps.content ?? evaluatedProps.value;
      return typeof content === "string" ? content.trim().length > 0 : content !== undefined && content !== null;
    }
    if (node.type === "badge") {
      const label = evaluatedProps.label ?? evaluatedProps.text ?? evaluatedProps.value;
      return typeof label === "string" ? label.trim().length > 0 : label !== undefined && label !== null;
    }
    if (node.type === "tabs") {
      const rawTabs = Array.isArray(evaluatedProps.tabs) ? evaluatedProps.tabs : [];
      return rawTabs.length > 0 || children.length > 0;
    }
    return true;
  }

  function renderNodeWithEach(
    node: AgentUiNode,
    locals: Record<string, unknown>,
    depth: number,
    key: string,
  ): ReactNode {
    if (!node.each) {
      return renderSingleNode(node, locals, depth, key);
    }
    const scope = buildAgentUiScope(state, locals);
    const evaluated = resolveEachItems(node.each.items, scope);
    if (!evaluated) return null;
    const alias = node.each.as;
    return (
      <Fragment key={key}>
        {evaluated.slice(0, MAX_AGENT_UI_ITEMS).map((item, idx) =>
          renderSingleNode(
            { ...node, each: undefined },
            { ...locals, [alias]: item, index: idx },
            depth,
            `${key}-${idx}`,
          ),
        )}
      </Fragment>
    );
  }

  if (!streaming && !hasRenderableContent(document.root, {}, 0)) {
    return null;
  }

  return (
    <section
      className={`agent-ui-surface${streaming ? " streaming" : ""}`}
      aria-label={document.title || t("agent.ui.fallbackAria")}
    >
      {(document.title || streaming) && (
        <header className="agent-ui-header">
          {document.title && <strong>{document.title}</strong>}
          {streaming && (
            <span className="agent-ui-streaming-pill">
              <Sparkles size={12} />
              {t("agent.ui.streaming")}
            </span>
          )}
        </header>
      )}
      <div className="agent-ui-body">
        {renderNodeWithEach(document.root, {}, 0, document.root.id || "root")}
      </div>
    </section>
  );
}

function normalizeDocTitle(doc: AgentUiDocument): string {
  return (doc.title || "").replace(/\s+/g, " ").trim().toLowerCase();
}

function dedupeUiDocuments(docs: AgentUiDocument[]): AgentUiDocument[] {
  const result: AgentUiDocument[] = [];
  const seenKeys: string[] = [];
  for (const doc of docs) {
    const titleKey = normalizeDocTitle(doc);
    const dedupeKey = titleKey ? `title:${titleKey}` : `json:${JSON.stringify(doc)}`;
    const existingIndex = seenKeys.indexOf(dedupeKey);
    if (existingIndex >= 0) {
      result[existingIndex] = doc;
    } else {
      seenKeys.push(dedupeKey);
      result.push(doc);
    }
  }
  return result;
}

export function AgentUiArtifactList({
  documents,
  stream,
  runId,
  handlers,
}: {
  documents?: AgentUiDocument[];
  stream?: AgentUiStream | null;
  runId?: string;
  handlers: AgentUiActionHandlers;
}) {
  const normalizedDocs = (documents || [])
    .slice(0, 8)
    .map(doc => normalizeAgentUiDocument(doc))
    .filter((doc): doc is AgentUiDocument => !!doc);
  const dedupedDocs = dedupeUiDocuments(normalizedDocs);

  const streamingDoc = stream ? parseStreamingAgentUi(stream) : undefined;
  const streamingTitleKey = streamingDoc ? normalizeDocTitle(streamingDoc) : "";
  const safeDocs = streamingTitleKey
    ? dedupedDocs.filter(doc => normalizeDocTitle(doc) !== streamingTitleKey)
    : dedupedDocs;

  if (!safeDocs.length && !streamingDoc) return null;

  return (
    <div className="agent-ui-list">
      {safeDocs.map((doc, idx) => (
        <AgentUiRenderer
          key={`${runId || "doc"}-${idx}-${doc.title || doc.root.id}`}
          document={doc}
          runId={runId}
          handlers={handlers}
        />
      ))}
      {streamingDoc && (
        <AgentUiRenderer
          key={`${runId || "stream"}-draft`}
          document={streamingDoc}
          runId={runId}
          streaming={true}
          handlers={handlers}
        />
      )}
    </div>
  );
}
