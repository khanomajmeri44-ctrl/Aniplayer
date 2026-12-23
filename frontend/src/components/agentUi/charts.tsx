import { useState, type ReactNode } from "react";
import { useT } from "../../i18n";
import { MAX_AGENT_UI_ITEMS, type AgentUiNode } from "../../agentUi";
import { evaluateTemplate } from "../../lib/agentUiExpression";

const CHART_COLORS = [
  "#5baee3",
  "#4c8fd6",
  "#73c5b4",
  "#f0a65b",
  "#c67fd6",
  "#ef7b91",
  "#7898e8",
  "#68b86d",
];

interface ChartDatum {
  label: string;
  x: number;
  y: number;
}

function parseNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

function stringifyLabel(value: unknown, fallback: string): string {
  if (typeof value === "string" && value.trim()) return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return fallback;
}

function normalizeChartData(rawData: unknown, xKey: string, yKey: string, labelKey: string): ChartDatum[] {
  if (!Array.isArray(rawData)) return [];
  const rows: ChartDatum[] = [];
  for (let i = 0; i < Math.min(rawData.length, MAX_AGENT_UI_ITEMS); i += 1) {
    const entry = rawData[i];
    if (typeof entry === "number" && Number.isFinite(entry)) {
      rows.push({ label: `#${i + 1}`, x: i, y: entry });
      continue;
    }
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) continue;
    const obj = entry as Record<string, unknown>;
    const yVal = parseNumber(obj[yKey] ?? obj.value ?? obj.y ?? obj.score ?? obj.count);
    if (yVal === null) continue;
    const rawX = obj[xKey] ?? obj.x ?? obj.name ?? obj.label ?? `#${i + 1}`;
    const xNum = parseNumber(rawX);
    const rawLabel = obj[labelKey] ?? obj.label ?? obj.name ?? obj[xKey];
    rows.push({
      label: stringifyLabel(rawLabel, `#${i + 1}`).slice(0, 32),
      x: xNum ?? i,
      y: yVal,
    });
  }
  return rows;
}

export function AgentUiChart({ props }: { props: Record<string, unknown> }) {
  const t = useT();
  const kindRaw = typeof props.kind === "string" ? props.kind.toLowerCase() : "bar";
  const kind = ["bar", "line", "pie", "scatter"].includes(kindRaw) ? kindRaw : "bar";
  const xKey = typeof props.x === "string" && props.x ? props.x : "x";
  const yKey = typeof props.y === "string" && props.y ? props.y : "y";
  const labelKey = typeof props.label === "string" && props.label ? props.label : "label";
  const title = typeof props.title === "string" ? props.title : "";
  const data = normalizeChartData(props.data, xKey, yKey, labelKey);
  const [activeIndex, setActiveIndex] = useState<number | null>(null);

  if (!data.length) {
    return (
      <div className="agent-ui-chart agent-ui-empty">
        {title && <div className="agent-ui-chart-title">{title}</div>}
        <p className="agent-ui-muted">{t("agent.chart.emptyData")}</p>
      </div>
    );
  }

  const active = activeIndex !== null && data[activeIndex] ? data[activeIndex] : null;
  const W = 520;
  const H = 240;
  const pad = { top: 20, right: 20, bottom: 38, left: 44 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;

  if (kind === "pie") {
    const positive = data.map(d => ({ ...d, y: Math.max(0, d.y) }));
    const total = positive.reduce((sum, d) => sum + d.y, 0);
    if (total <= 0) {
      return (
        <div className="agent-ui-chart agent-ui-empty">
          {title && <div className="agent-ui-chart-title">{title}</div>}
          <p className="agent-ui-muted">{t("agent.chart.pieZero")}</p>
        </div>
      );
    }
    const cx = 130;
    const cy = 118;
    const r = 86;
    const slices = positive.reduce<Array<{ item: ChartDatum; idx: number; d: string; ratio: number; color: string; nextAngle: number }>>((acc, item, idx) => {
      const start = acc.length ? acc[acc.length - 1].nextAngle : -Math.PI / 2;
      const ratio = item.y / total;
      const sweep = ratio * Math.PI * 2;
      const end = start + sweep;
      const largeArc = sweep > Math.PI ? 1 : 0;
      const x1 = cx + r * Math.cos(start);
      const y1 = cy + r * Math.sin(start);
      const x2 = cx + r * Math.cos(end);
      const y2 = cy + r * Math.sin(end);
      const d = ratio >= 0.9999
        ? `M ${cx} ${cy - r} A ${r} ${r} 0 1 1 ${cx - 0.01} ${cy - r} Z`
        : `M ${cx} ${cy} L ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${largeArc} 1 ${x2.toFixed(2)} ${y2.toFixed(2)} Z`;
      acc.push({ item, idx, d, ratio, color: CHART_COLORS[idx % CHART_COLORS.length], nextAngle: end });
      return acc;
    }, []);

    return (
      <div className="agent-ui-chart" role="figure" aria-label={title || t("agent.chart.pieFallback")}>
        <div className="agent-ui-chart-head">
          {title && <span className="agent-ui-chart-title">{title}</span>}
          {active && <span className="agent-ui-chart-tip">{active.label}: {active.y} ({Math.round((Math.max(0, active.y) / total) * 100)}%)</span>}
        </div>
        <div className="agent-ui-pie-layout">
          <svg viewBox="0 0 260 236" className="agent-ui-svg-canvas agent-ui-pie-svg">
            {slices.map(slice => (
              <path
                key={slice.idx}
                d={slice.d}
                fill={slice.color}
                opacity={activeIndex === null || activeIndex === slice.idx ? 0.92 : 0.45}
                stroke="#ffffff"
                strokeWidth={1.5}
                onMouseEnter={() => setActiveIndex(slice.idx)}
                onClick={() => setActiveIndex(current => (current === slice.idx ? null : slice.idx))}
              />
            ))}
          </svg>
          <ul className="agent-ui-chart-legend">
            {slices.slice(0, 12).map(slice => (
              <li
                key={slice.idx}
                className={activeIndex === slice.idx ? "active" : undefined}
                onMouseEnter={() => setActiveIndex(slice.idx)}
                onClick={() => setActiveIndex(current => (current === slice.idx ? null : slice.idx))}
              >
                <i style={{ background: slice.color }} />
                <span>{slice.item.label}</span>
                <b>{slice.item.y}</b>
              </li>
            ))}
          </ul>
        </div>
      </div>
    );
  }

  const yValues = data.map(d => d.y);
  const minY = Math.min(0, ...yValues);
  const maxY = Math.max(1, ...yValues);
  const spanY = maxY - minY || 1;
  const toSvgY = (val: number) => pad.top + plotH - ((val - minY) / spanY) * plotH;

  const xValues = data.map(d => d.x);
  const minX = Math.min(...xValues);
  const maxX = Math.max(...xValues);
  const spanX = maxX - minX || 1;

  const ticksY = [0, 0.25, 0.5, 0.75, 1].map(t => minY + spanY * t);
  const labelStride = Math.max(1, Math.ceil(data.length / 8));

  return (
    <div className="agent-ui-chart" role="figure" aria-label={title || t("agent.chart.kindChart", { kind })}>
      <div className="agent-ui-chart-head">
        {title && <span className="agent-ui-chart-title">{title}</span>}
        {active && <span className="agent-ui-chart-tip">{active.label}: {active.y}</span>}
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="agent-ui-svg-canvas" onMouseLeave={() => setActiveIndex(null)}>
        {ticksY.map((tick, idx) => {
          const yPos = toSvgY(tick);
          return (
            <g key={idx}>
              <line x1={pad.left} x2={W - pad.right} y1={yPos} y2={yPos} stroke="rgba(100,145,178,0.18)" strokeDasharray="3 3" />
              <text x={pad.left - 8} y={yPos + 4} textAnchor="end" fontSize="10" fill="#6b8496">
                {Number.isInteger(tick) ? tick : tick.toFixed(1)}
              </text>
            </g>
          );
        })}

        {kind === "bar" && (() => {
          const slot = plotW / data.length;
          const barW = Math.max(6, Math.min(44, slot * 0.66));
          const zeroY = toSvgY(0);
          return data.map((item, idx) => {
            const xPos = pad.left + idx * slot + (slot - barW) / 2;
            const yVal = toSvgY(item.y);
            const top = Math.min(zeroY, yVal);
            const height = Math.max(2, Math.abs(zeroY - yVal));
            return (
              <g key={idx} onMouseEnter={() => setActiveIndex(idx)} onClick={() => setActiveIndex(idx)}>
                <rect
                  x={xPos}
                  y={top}
                  width={barW}
                  height={height}
                  rx={4}
                  fill={CHART_COLORS[idx % CHART_COLORS.length]}
                  opacity={activeIndex === null || activeIndex === idx ? 0.9 : 0.45}
                />
                {idx % labelStride === 0 && (
                  <text x={xPos + barW / 2} y={H - 12} textAnchor="middle" fontSize="10" fill="#5b7487">
                    {item.label.length > 8 ? `${item.label.slice(0, 7)}…` : item.label}
                  </text>
                )}
              </g>
            );
          });
        })()}

        {kind === "line" && (() => {
          const step = data.length > 1 ? plotW / (data.length - 1) : 0;
          const points = data.map((item, idx) => ({
            cx: data.length === 1 ? pad.left + plotW / 2 : pad.left + idx * step,
            cy: toSvgY(item.y),
            item,
            idx,
          }));
          const d = points.map((p, idx) => `${idx === 0 ? "M" : "L"} ${p.cx.toFixed(2)} ${p.cy.toFixed(2)}`).join(" ");
          return (
            <g>
              <path d={d} fill="none" stroke="#4c9ac9" strokeWidth={2.5} strokeLinecap="round" strokeLinejoin="round" />
              {points.map(p => (
                <g key={p.idx} onMouseEnter={() => setActiveIndex(p.idx)} onClick={() => setActiveIndex(p.idx)}>
                  <circle cx={p.cx} cy={p.cy} r={activeIndex === p.idx ? 5.5 : 3.8} fill="#ffffff" stroke="#4c9ac9" strokeWidth={2.2} />
                  {p.idx % labelStride === 0 && (
                    <text x={p.cx} y={H - 12} textAnchor="middle" fontSize="10" fill="#5b7487">
                      {p.item.label.length > 8 ? `${p.item.label.slice(0, 7)}…` : p.item.label}
                    </text>
                  )}
                </g>
              ))}
            </g>
          );
        })()}

        {kind === "scatter" && data.map((item, idx) => {
          const cx = data.length === 1 ? pad.left + plotW / 2 : pad.left + ((item.x - minX) / spanX) * plotW;
          const cy = toSvgY(item.y);
          return (
            <g key={idx} onMouseEnter={() => setActiveIndex(idx)} onClick={() => setActiveIndex(idx)}>
              <circle
                cx={cx}
                cy={cy}
                r={activeIndex === idx ? 6.5 : 4.5}
                fill={CHART_COLORS[idx % CHART_COLORS.length]}
                opacity={activeIndex === null || activeIndex === idx ? 0.88 : 0.4}
              />
            </g>
          );
        })}
      </svg>
    </div>
  );
}

const SVG_ATTR_WHITELIST = new Set([
  "d", "fill", "stroke", "strokeWidth", "strokeLinecap", "strokeLinejoin", "opacity",
  "x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "r", "rx", "ry",
  "width", "height", "points", "fontSize", "fontWeight", "textAnchor", "transform",
]);

function safeSvgProps(props: Record<string, unknown>): Record<string, string | number> {
  const out: Record<string, string | number> = {};
  for (const [key, val] of Object.entries(props)) {
    if (!SVG_ATTR_WHITELIST.has(key)) continue;
    if (typeof val === "number" && Number.isFinite(val)) {
      out[key] = val;
    } else if (typeof val === "string" && !/(?:url\s*\(|javascript:|expression\s*\()/i.test(val)) {
      out[key] = val.slice(0, key === "d" || key === "points" ? 8_000 : 240);
    }
  }
  return out;
}

function renderSvgNode(node: AgentUiNode, scope: Record<string, unknown>, key: string, depth: number): ReactNode {
  if (depth > 12) return null;
  const evaluated = evaluateTemplate(node.props, scope) as Record<string, unknown>;
  const attrs = safeSvgProps(evaluated);
  const children = (node.children || []).map((child, idx) => renderSvgNode(child, scope, `${child.id}-${idx}`, depth + 1));

  switch (node.type) {
    case "svgG": return <g key={key} {...attrs}>{children}</g>;
    case "svgPath": return <path key={key} {...attrs} />;
    case "svgCircle": return <circle key={key} {...attrs} />;
    case "svgEllipse": return <ellipse key={key} {...attrs} />;
    case "svgRect": return <rect key={key} {...attrs} />;
    case "svgLine": return <line key={key} {...attrs} />;
    case "svgPolyline": return <polyline key={key} {...attrs} />;
    case "svgPolygon": return <polygon key={key} {...attrs} />;
    case "svgText": return <text key={key} {...attrs}>{typeof evaluated.text === "string" ? evaluated.text : ""}</text>;
    default: return null;
  }
}

export function AgentUiSvg({ node, scope }: { node: AgentUiNode; scope: Record<string, unknown> }) {
  const t = useT();
  const evaluated = evaluateTemplate(node.props, scope) as Record<string, unknown>;
  const width = Math.max(40, Math.min(800, parseNumber(evaluated.width) ?? 320));
  const height = Math.max(40, Math.min(600, parseNumber(evaluated.height) ?? 180));
  const rawViewBox = typeof evaluated.viewBox === "string" && /^-?\d+(?:\.\d+)?(?:\s+-?\d+(?:\.\d+)?){3}$/.test(evaluated.viewBox.trim())
    ? evaluated.viewBox.trim()
    : `0 0 ${width} ${height}`;
  const title = typeof evaluated.title === "string" ? evaluated.title : "";

  return (
    <div className="agent-ui-svg-wrap" role="img" aria-label={title || t("agent.chart.vectorFallback")}>
      {title && <div className="agent-ui-chart-title">{title}</div>}
      <svg viewBox={rawViewBox} className="agent-ui-svg-canvas">
        {(node.children || []).map((child, idx) => renderSvgNode(child, scope, `${child.id}-${idx}`, 0))}
      </svg>
    </div>
  );
}

interface MapMarker {
  lat: number;
  lng: number;
  label: string;
  detail?: string;
  color?: string;
}

function clampLat(lat: number): number {
  return Math.max(-85, Math.min(85, lat));
}

function clampLng(lng: number): number {
  return Math.max(-180, Math.min(180, lng));
}

export function AgentUiMap({ props }: { props: Record<string, unknown> }) {
  const t = useT();
  const title = typeof props.title === "string" ? props.title : "";
  const rawMarkers = Array.isArray(props.markers) ? props.markers : [];
  const markers: MapMarker[] = [];
  for (const raw of rawMarkers.slice(0, MAX_AGENT_UI_ITEMS)) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) continue;
    const obj = raw as Record<string, unknown>;
    const lat = parseNumber(obj.lat);
    const lng = parseNumber(obj.lng);
    if (lat === null || lng === null) continue;
    markers.push({
      lat: clampLat(lat),
      lng: clampLng(lng),
      label: stringifyLabel(obj.label ?? obj.name, `${lat.toFixed(2)}, ${lng.toFixed(2)}`).slice(0, 60),
      detail: typeof obj.detail === "string" ? obj.detail.slice(0, 160) : undefined,
      color: typeof obj.color === "string" && /^#[0-9a-fA-F]{3,8}$/.test(obj.color) ? obj.color : undefined,
    });
  }

  const [selected, setSelected] = useState<number | null>(markers.length ? 0 : null);

  const W = 520;
  const H = 260;

  let centerLat = 35;
  let centerLng = 135;
  if (Array.isArray(props.center) && props.center.length >= 2) {
    const cLat = parseNumber(props.center[0]);
    const cLng = parseNumber(props.center[1]);
    if (cLat !== null && cLng !== null) {
      centerLat = clampLat(cLat);
      centerLng = clampLng(cLng);
    }
  } else if (markers.length > 0) {
    centerLat = markers.reduce((sum, m) => sum + m.lat, 0) / markers.length;
    centerLng = markers.reduce((sum, m) => sum + m.lng, 0) / markers.length;
  }

  const rawZoom = parseNumber(props.zoom);
  const autoSpanLng = markers.length > 1
    ? Math.max(0.5, Math.max(...markers.map(m => m.lng)) - Math.min(...markers.map(m => m.lng))) * 1.6
    : 40;
  const autoSpanLat = markers.length > 1
    ? Math.max(0.3, Math.max(...markers.map(m => m.lat)) - Math.min(...markers.map(m => m.lat))) * 1.6
    : 24;

  const zoom = rawZoom !== null ? Math.max(1, Math.min(16, rawZoom)) : null;
  const spanLng = zoom !== null ? Math.min(360, 360 / (2 ** (zoom - 1))) : Math.min(360, Math.max(autoSpanLng, autoSpanLat * (W / H)));
  const spanLat = Math.min(170, spanLng * (H / W));

  const project = (lat: number, lng: number) => {
    const x = W / 2 + ((lng - centerLng) / (spanLng || 1)) * W;
    const y = H / 2 - ((lat - centerLat) / (spanLat || 1)) * H;
    return {
      x: Math.max(14, Math.min(W - 14, x)),
      y: Math.max(14, Math.min(H - 14, y)),
    };
  };

  const activeMarker = selected !== null && markers[selected] ? markers[selected] : null;

  return (
    <div className="agent-ui-map" role="figure" aria-label={title || t("agent.chart.mapAriaFallback")}>
      <div className="agent-ui-chart-head">
        <span className="agent-ui-chart-title">{title || t("agent.chart.mapTitleFallback")}</span>
        <span className="agent-ui-chart-tip">
          {activeMarker ? `${activeMarker.label} (${activeMarker.lat.toFixed(2)}, ${activeMarker.lng.toFixed(2)})` : t("agent.chart.markerCount", { count: markers.length })}
        </span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="agent-ui-svg-canvas agent-ui-map-svg">
        <rect x={0} y={0} width={W} height={H} rx={12} fill="rgba(225, 241, 252, 0.55)" />
        {[0.2, 0.4, 0.6, 0.8].map(t => (
          <g key={t}>
            <line x1={W * t} x2={W * t} y1={0} y2={H} stroke="rgba(91, 152, 194, 0.18)" strokeDasharray="4 4" />
            <line x1={0} x2={W} y1={H * t} y2={H * t} stroke="rgba(91, 152, 194, 0.18)" strokeDasharray="4 4" />
          </g>
        ))}
        {markers.map((marker, idx) => {
          const { x, y } = project(marker.lat, marker.lng);
          const isSelected = selected === idx;
          const color = marker.color || CHART_COLORS[idx % CHART_COLORS.length];
          return (
            <g key={idx} className="agent-ui-map-pin" onClick={() => setSelected(idx)}>
              {isSelected && <circle cx={x} cy={y} r={13} fill={color} opacity={0.22} />}
              <circle cx={x} cy={y} r={isSelected ? 7 : 5.5} fill={color} stroke="#ffffff" strokeWidth={2} />
              <text x={x} y={y - 11} textAnchor="middle" fontSize="10.5" fontWeight={isSelected ? 700 : 500} fill="#254860">
                {marker.label.length > 14 ? `${marker.label.slice(0, 13)}…` : marker.label}
              </text>
            </g>
          );
        })}
      </svg>
      {activeMarker?.detail && <p className="agent-ui-map-detail">{activeMarker.detail}</p>}
    </div>
  );
}
