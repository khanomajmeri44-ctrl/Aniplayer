import { useRef, useState, type ReactNode } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { tNow, useT } from "../../i18n";
import { isSafeLocalImageUrl, type AgentUiNode, type AgentUiValue } from "../../agentUi";
import { readStatePath, writeStatePath } from "../../lib/agentUiExpression";
import { dispatchAgentUiAction, type AgentUiActionHandlers } from "./actions";
import { sanitizeNodeStyle } from "./styles";

function scopeWithBoundValue(
  scope: Record<string, unknown>,
  state: Record<string, AgentUiValue>,
  bind: string | undefined,
  nextVal: AgentUiValue,
): Record<string, unknown> {
  if (!bind) return scope;
  const nextState = writeStatePath(state, bind, nextVal);
  const nextScope: Record<string, unknown> = { ...scope, state: nextState };
  const topKey = (bind.startsWith("state.") ? bind.slice("state.".length) : bind).split(".")[0];
  if (topKey && topKey in nextState && topKey !== "state") {
    nextScope[topKey] = nextState[topKey];
  }
  return nextScope;
}

export interface PrimitiveRenderContext {
  state: Record<string, AgentUiValue>;
  scope: Record<string, unknown>;
  updateState: (updater: (current: Record<string, AgentUiValue>) => Record<string, AgentUiValue>) => void;
  handlers: AgentUiActionHandlers;
  renderChildren: (nodes?: AgentUiNode[], extraLocals?: Record<string, unknown>) => ReactNode[];
}

function asString(value: unknown, fallback = ""): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return fallback;
}

function asNumber(value: unknown, fallback: number): number {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return fallback;
}

function CarouselPrimitive({
  style,
  children,
}: {
  style: ReturnType<typeof sanitizeNodeStyle>;
  children: ReactNode[];
}) {
  const t = useT();
  const trackRef = useRef<HTMLDivElement>(null);
  if (!children.length) {
    return <div className="agent-ui-carousel agent-ui-empty">{t("agent.ui.carouselEmpty")}</div>;
  }
  const scrollBy = (direction: -1 | 1) => {
    const el = trackRef.current;
    if (!el) return;
    const step = Math.max(220, Math.round(el.clientWidth * 0.78));
    el.scrollBy({ left: direction * step, behavior: "smooth" });
  };
  return (
    <div className="agent-ui-carousel-wrap">
      <div className="agent-ui-carousel-controls">
        <button type="button" className="agent-ui-carousel-btn" aria-label={t("agent.ui.scrollLeft")} onClick={() => scrollBy(-1)}>
          <ChevronLeft size={16} />
        </button>
        <button type="button" className="agent-ui-carousel-btn" aria-label={t("agent.ui.scrollRight")} onClick={() => scrollBy(1)}>
          <ChevronRight size={16} />
        </button>
      </div>
      <div ref={trackRef} className="agent-ui-carousel-track" style={style}>
        {children.map((child, idx) => (
          <div key={idx} className="agent-ui-carousel-slide">
            {child}
          </div>
        ))}
      </div>
    </div>
  );
}

function TabsPrimitive({
  node,
  props,
  ctx,
}: {
  node: AgentUiNode;
  props: Record<string, unknown>;
  ctx: PrimitiveRenderContext;
}) {
  const t = useT();
  const rawTabs = Array.isArray(props.tabs) ? props.tabs : [];
  const childNodes = node.children || [];
  const tabDefs: Array<{ value: string; label: string; childIndex: number }> = [];

  if (rawTabs.length > 0) {
    rawTabs.forEach((tab, idx) => {
      if (typeof tab === "string") {
        tabDefs.push({ value: tab, label: tab, childIndex: idx });
      } else if (tab && typeof tab === "object" && !Array.isArray(tab)) {
        const obj = tab as Record<string, unknown>;
        const label = asString(obj.label ?? obj.title ?? obj.value, t("agent.ui.tabFallback", { index: idx + 1 }));
        const value = asString(obj.value ?? obj.id ?? label, String(idx));
        tabDefs.push({ value, label, childIndex: idx });
      }
    });
  } else {
    childNodes.forEach((child, idx) => {
      const label = asString(child.props.label ?? child.props.title, t("agent.ui.tabFallback", { index: idx + 1 }));
      const value = asString(child.props.value ?? child.id, String(idx));
      tabDefs.push({ value, label, childIndex: idx });
    });
  }

  const defaultTab = asString(props.defaultTab ?? props.value, tabDefs[0]?.value || "0");
  const [localTab, setLocalTab] = useState(defaultTab);
  const boundValue = node.bind ? readStatePath(ctx.state, node.bind) : undefined;
  const activeValue = node.bind && boundValue !== undefined ? asString(boundValue, defaultTab) : localTab;

  const activeIdx = Math.max(
    0,
    tabDefs.findIndex(tab => tab.value === activeValue || String(tab.childIndex) === activeValue),
  );

  const selectTab = (value: string) => {
    setLocalTab(value);
    if (node.bind) {
      ctx.updateState(current => writeStatePath(current, node.bind!, value));
    }
    if (node.action) {
      const nextScope = scopeWithBoundValue(ctx.scope, ctx.state, node.bind, value);
      dispatchAgentUiAction(node.action, nextScope, ctx.updateState, ctx.handlers);
    }
  };

  if (!tabDefs.length) return null;

  const activeChild = childNodes[activeIdx];
  const renderedPanel = activeChild ? ctx.renderChildren([activeChild]) : null;

  return (
    <div className="agent-ui-tabs">
      <div className="agent-ui-tab-list" role="tablist">
        {tabDefs.map((tab, idx) => {
          const isActive = idx === activeIdx;
          return (
            <button
              key={`${tab.value}-${idx}`}
              type="button"
              role="tab"
              aria-selected={isActive}
              className={`agent-ui-tab${isActive ? " active" : ""}`}
              onClick={() => selectTab(tab.value)}
            >
              {tab.label}
            </button>
          );
        })}
      </div>
      {renderedPanel && <div className="agent-ui-tab-panel" role="tabpanel">{renderedPanel}</div>}
    </div>
  );
}

export function renderPrimitiveNode(
  node: AgentUiNode,
  props: Record<string, unknown>,
  ctx: PrimitiveRenderContext,
): ReactNode {
  const style = sanitizeNodeStyle(props);
  const triggerAction = () => {
    if (node.action) {
      dispatchAgentUiAction(node.action, ctx.scope, ctx.updateState, ctx.handlers);
    }
  };

  switch (node.type) {
    case "stack":
      return (
        <div className="agent-ui-stack" style={style}>
          {ctx.renderChildren(node.children)}
        </div>
      );

    case "row":
      return (
        <div className="agent-ui-row" style={style}>
          {ctx.renderChildren(node.children)}
        </div>
      );

    case "grid": {
      const cols = Math.max(1, Math.min(4, Math.trunc(asNumber(props.columns, 2))));
      return (
        <div className={`agent-ui-grid cols-${cols}`} style={style}>
          {ctx.renderChildren(node.children)}
        </div>
      );
    }

    case "card": {
      const title = asString(props.title);
      const subtitle = asString(props.subtitle);
      const interactive = Boolean(node.action);
      return (
        <div
          className={`agent-ui-card${interactive ? " interactive" : ""}`}
          style={style}
          role={interactive ? "button" : undefined}
          tabIndex={interactive ? 0 : undefined}
          onClick={interactive ? triggerAction : undefined}
          onKeyDown={interactive ? event => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              triggerAction();
            }
          } : undefined}
        >
          {(title || subtitle) && (
            <div className="agent-ui-card-head">
              {title && <h4 className="agent-ui-card-title">{title}</h4>}
              {subtitle && <small className="agent-ui-card-subtitle">{subtitle}</small>}
            </div>
          )}
          {ctx.renderChildren(node.children)}
        </div>
      );
    }

    case "carousel":
      return <CarouselPrimitive style={style}>{ctx.renderChildren(node.children)}</CarouselPrimitive>;

    case "text": {
      const content = asString(props.text ?? props.content ?? props.value);
      const variantRaw = asString(props.variant, "body").toLowerCase();
      const variant = ["title", "subtitle", "body", "caption", "muted", "code"].includes(variantRaw) ? variantRaw : "body";
      if (!content) return null;
      if (variant === "title") return <h3 className="agent-ui-text title" style={style}>{content}</h3>;
      if (variant === "subtitle") return <h4 className="agent-ui-text subtitle" style={style}>{content}</h4>;
      if (variant === "code") return <code className="agent-ui-text code" style={style}>{content}</code>;
      return <p className={`agent-ui-text ${variant}`} style={style}>{content}</p>;
    }

    case "badge": {
      const label = asString(props.label ?? props.text ?? props.value);
      const toneRaw = asString(props.tone ?? props.variant, "info").toLowerCase();
      const tone = ["info", "success", "warning", "danger", "neutral"].includes(toneRaw) ? toneRaw : "info";
      if (!label) return null;
      return <span className={`agent-ui-badge ${tone}`} style={style}>{label}</span>;
    }

    case "divider":
      return <hr className="agent-ui-divider" style={style} />;

    case "image": {
      const src = isSafeLocalImageUrl(props.src);
      const alt = asString(props.alt ?? props.caption ?? props.title, tNow("agent.ui.imageAltFallback"));
      const caption = asString(props.caption);
      if (!src) {
        return caption ? <div className="agent-ui-image-fallback">{caption}</div> : null;
      }
      return (
        <figure className="agent-ui-image-wrap">
          <img
            src={src}
            alt={alt}
            loading="lazy"
            className="agent-ui-image"
            style={style}
            onError={event => {
              if (!event.currentTarget.src.endsWith("/static/monitor-hero.png")) {
                event.currentTarget.src = "/static/monitor-hero.png";
              }
            }}
          />
          {caption && <figcaption className="agent-ui-image-caption">{caption}</figcaption>}
        </figure>
      );
    }

    case "progress": {
      const max = Math.max(0.0001, asNumber(props.max, 100));
      const rawVal = asNumber(props.value, 0);
      const pct = Math.max(0, Math.min(100, props.percent !== undefined ? asNumber(props.percent, 0) : (rawVal / max) * 100));
      const label = asString(props.label);
      const detail = asString(props.detail, `${Math.round(pct)}%`);
      return (
        <div className="agent-ui-progress" style={style}>
          {(label || detail) && (
            <div className="agent-ui-progress-head">
              <span>{label}</span>
              <small>{detail}</small>
            </div>
          )}
          <div className="agent-ui-progress-track" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100}>
            <div className="agent-ui-progress-fill" style={{ width: `${pct}%` }} />
          </div>
        </div>
      );
    }

    case "button": {
      const label = asString(props.label ?? props.text ?? node.action?.label, tNow("agent.ui.actionFallback"));
      const variantRaw = asString(props.variant, "secondary").toLowerCase();
      const variant = ["primary", "secondary", "ghost", "danger"].includes(variantRaw) ? variantRaw : "secondary";
      const disabled = Boolean(props.disabled);
      return (
        <button
          type="button"
          className={`agent-ui-button ${variant}`}
          style={style}
          disabled={disabled}
          onClick={triggerAction}
        >
          {label}
        </button>
      );
    }

    case "input": {
      const label = asString(props.label);
      const placeholder = asString(props.placeholder);
      const rawType = asString(props.inputType ?? props.kind, "text");
      const inputType = ["text", "search", "number"].includes(rawType) ? rawType : "text";
      const bound = node.bind ? readStatePath(ctx.state, node.bind) : props.value;
      const value = asString(bound);
      return (
        <label className="agent-ui-field" style={style}>
          {label && <span className="agent-ui-field-label">{label}</span>}
          <input
            type={inputType}
            className="agent-ui-input"
            placeholder={placeholder}
            value={value}
            onChange={event => {
              const nextVal: AgentUiValue = inputType === "number" && event.target.value !== ""
                ? Number(event.target.value)
                : event.target.value;
              if (node.bind) {
                ctx.updateState(current => writeStatePath(current, node.bind!, nextVal));
              }
            }}
            onKeyDown={event => {
              if (event.key === "Enter" && node.action) {
                event.preventDefault();
                triggerAction();
              }
            }}
          />
        </label>
      );
    }

    case "slider": {
      const label = asString(props.label);
      const unit = asString(props.unit);
      const min = asNumber(props.min, 0);
      const max = Math.max(min + 0.0001, asNumber(props.max, 100));
      const step = Math.max(0.01, asNumber(props.step, 1));
      const bound = node.bind ? readStatePath(ctx.state, node.bind) : props.value;
      const value = Math.max(min, Math.min(max, asNumber(bound, min)));
      return (
        <label className="agent-ui-field agent-ui-slider-field" style={style}>
          <span className="agent-ui-field-head">
            <span className="agent-ui-field-label">{label || tNow("agent.ui.sliderFallback")}</span>
            <b className="agent-ui-field-val">{value}{unit}</b>
          </span>
          <input
            type="range"
            className="agent-ui-slider"
            min={min}
            max={max}
            step={step}
            value={value}
            onChange={event => {
              const next = Number(event.target.value);
              if (node.bind) {
                ctx.updateState(current => writeStatePath(current, node.bind!, next));
              }
              if (node.action) {
                const nextScope = scopeWithBoundValue(ctx.scope, ctx.state, node.bind, next);
                dispatchAgentUiAction(node.action, nextScope, ctx.updateState, ctx.handlers);
              }
            }}
          />
        </label>
      );
    }

    case "select": {
      const label = asString(props.label);
      const rawOptions = Array.isArray(props.options) ? props.options : [];
      const options = rawOptions.map((opt, idx) => {
        if (typeof opt === "string" || typeof opt === "number") {
          return { label: String(opt), value: String(opt) };
        }
        if (opt && typeof opt === "object" && !Array.isArray(opt)) {
          const obj = opt as Record<string, unknown>;
          const val = asString(obj.value ?? obj.label, String(idx));
          return { label: asString(obj.label ?? obj.value, val), value: val };
        }
        return null;
      }).filter((item): item is { label: string; value: string } => item !== null);
      const bound = node.bind ? readStatePath(ctx.state, node.bind) : props.value;
      const value = asString(bound, options[0]?.value || "");
      return (
        <label className="agent-ui-field" style={style}>
          {label && <span className="agent-ui-field-label">{label}</span>}
          <select
            className="agent-ui-select"
            value={value}
            onChange={event => {
              const next = event.target.value;
              if (node.bind) {
                ctx.updateState(current => writeStatePath(current, node.bind!, next));
              }
              if (node.action) {
                const nextScope = scopeWithBoundValue(ctx.scope, ctx.state, node.bind, next);
                dispatchAgentUiAction(node.action, nextScope, ctx.updateState, ctx.handlers);
              }
            }}
          >
            {options.map((opt, idx) => (
              <option key={`${opt.value}-${idx}`} value={opt.value}>{opt.label}</option>
            ))}
          </select>
        </label>
      );
    }

    case "checkbox": {
      const label = asString(props.label ?? props.text);
      const bound = node.bind ? readStatePath(ctx.state, node.bind) : props.checked ?? props.value;
      const checked = Boolean(bound);
      return (
        <label className="agent-ui-checkbox" style={style}>
          <input
            type="checkbox"
            checked={checked}
            onChange={event => {
              const next = event.target.checked;
              if (node.bind) {
                ctx.updateState(current => writeStatePath(current, node.bind!, next));
              }
              if (node.action) {
                const nextScope = scopeWithBoundValue(ctx.scope, ctx.state, node.bind, next);
                dispatchAgentUiAction(node.action, nextScope, ctx.updateState, ctx.handlers);
              }
            }}
          />
          <span>{label}</span>
        </label>
      );
    }

    case "tabs":
      return <TabsPrimitive node={node} props={props} ctx={ctx} />;

    default:
      return null;
  }
}
