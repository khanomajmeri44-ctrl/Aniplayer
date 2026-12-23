import { useEffect, useMemo, useRef, useState } from "react";
import { useT } from "../../i18n";
import { createLayoutNodes, stepForceLayout, toLayoutEdges, type LayoutEdge, type LayoutNode } from "./layout";
import { displayName, neighborsOf, type GraphModel } from "./model";

/** 声优关系图画布: SVG + 自研力导向模拟。
 * 结构(节点/边元素)由 React 渲染一次; 位置由 rAF 循环直接写 DOM 属性,
 * 避免每帧 reconcile 几百个 SVG 节点。入场/流光/脉冲等动画全部走 CSS
 * keyframes(accent token), 尊重 prefers-reduced-motion(全局开关 + 本组件
 * 的同步收敛模式)。 */

interface TransformState { x: number; y: number; k: number }

const ZOOM_MIN = 0.45;
const ZOOM_MAX = 2.8;
const DRAG_THRESHOLD = 4;

interface VaGraphCanvasProps {
  model: GraphModel;
  selectedId: number | null;
  searchIds: number[];
  reducedMotion: boolean;
  resetSignal: number;
  onSelect: (id: number | null) => void;
  onEdgeSelect?: (a: number, b: number, x: number, y: number) => void;
}

export default function VaGraphCanvas({ model, selectedId, searchIds, reducedMotion, resetSignal, onSelect, onEdgeSelect }: VaGraphCanvasProps) {
  const t = useT();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const worldRef = useRef<SVGGElement | null>(null);
  const nodeEls = useRef(new Map<number, SVGGElement>());
  const edgeEls = useRef(new Map<string, SVGPathElement>());
  const sparkEls = useRef(new Map<string, SVGPathElement>());
  const hitEls = useRef(new Map<string, SVGPathElement>());
  const layoutRef = useRef(new Map<number, LayoutNode>());
  const simEdgesRef = useRef<LayoutEdge[]>([]);
  const alphaRef = useRef(0);
  const dirtyRef = useRef(false);
  const transformRef = useRef<TransformState>({ x: 0, y: 0, k: 1 });
  const transformTargetRef = useRef<TransformState>({ x: 0, y: 0, k: 1 });
  const dragRef = useRef<{ pid: number | null; moved: boolean; lastX: number; lastY: number; mode: "node" | "pan" | null }>({ pid: null, moved: false, lastX: 0, lastY: 0, mode: null });
  const rectRef = useRef<DOMRect | null>(null);
  const [bounds, setBounds] = useState({ width: 900, height: 560 });
  // 悬停态连位置一起存(在事件处理器里读 ref 计算), 避免渲染期访问 ref。
  const [hover, setHover] = useState<{ id: number; x: number; y: number } | null>(null);
  const [entering, setEntering] = useState(false);

  const focusId = hover?.id ?? selectedId;
  const relatedIds = useMemo(() => {
    if (focusId == null) return null;
    const set = new Set<number>([focusId]);
    for (const id of neighborsOf(model, focusId)) set.add(Number(id));
    return set;
  }, [focusId, model]);
  const searchSet = useMemo(() => new Set(searchIds), [searchIds]);

  const structureKey = useMemo(
    () => `${resetSignal}|${model.nodes.map((node) => node.id).join(",")}`,
    [model.nodes, resetSignal],
  );

  // 量测容器尺寸(布局以画布为界)。
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return undefined;
    const measure = () => setBounds({ width: Math.max(320, el.clientWidth), height: Math.max(360, el.clientHeight) });
    measure();
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // 结构或尺寸变化 → 重建布局并同步落位。不依赖 rAF: 嵌入式 webview/后台
  // 标签页可能长期不触发 rAF, 首帧必须有可用布局。reducedMotion 直接收敛
  // 到位; 正常模式先同步跑一段部分收敛(立即成图), rAF 可用时再继续缓动。
  useEffect(() => {
    layoutRef.current = createLayoutNodes(model.nodes, bounds);
    simEdgesRef.current = toLayoutEdges(model.edges);
    dirtyRef.current = true;
    let enteringTimer = 0;
    if (reducedMotion) {
      for (let i = 0; i < 320; i += 1) {
        const energy = stepForceLayout(layoutRef.current, simEdgesRef.current, bounds, Math.max(0.03, 1 - i / 340));
        if (energy < 0.5) break;
      }
      alphaRef.current = 0;
      setEntering(false);
    } else {
      for (let i = 0; i < 130; i += 1) {
        const energy = stepForceLayout(layoutRef.current, simEdgesRef.current, bounds, Math.max(0.06, 1 - i / 150));
        if (energy < 1.5) break;
      }
      alphaRef.current = 0.42;
      // 入场描线/弹入只在结构变化后的一小段时间内启用, 避免拖拽/平移时误触发。
      setEntering(true);
      enteringTimer = window.setTimeout(() => setEntering(false), 1900);
    }
    applyPositionsToDom(layoutRef.current, nodeEls.current, edgeEls.current, sparkEls.current, hitEls.current);
    applyTransformToDom(worldRef.current, transformRef.current);
    dirtyRef.current = false;
    return () => { if (enteringTimer) window.clearTimeout(enteringTimer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [structureKey, bounds.width, bounds.height, reducedMotion]);

  // rAF 主循环: 模拟余热步进 + 视图变换缓动。rAF 不可用的环境里上面的
  // 同步落位与各事件处理器内的直写已保证完整可用性, 这里只是平滑增强。
  useEffect(() => {
    let raf = 0;
    const frame = () => {
      const tr = transformRef.current;
      const target = transformTargetRef.current;
      tr.x += (target.x - tr.x) * 0.2;
      tr.y += (target.y - tr.y) * 0.2;
      tr.k += (target.k - tr.k) * 0.2;
      applyTransformToDom(worldRef.current, tr);
      if (alphaRef.current > 0.004) {
        const energy = stepForceLayout(layoutRef.current, simEdgesRef.current, bounds, alphaRef.current);
        alphaRef.current = Math.max(0.02, alphaRef.current * 0.988);
        if (energy < 1.2) alphaRef.current = Math.min(alphaRef.current, 0.02);
        applyPositionsToDom(layoutRef.current, nodeEls.current, edgeEls.current, sparkEls.current, hitEls.current);
        dirtyRef.current = false;
      } else if (dirtyRef.current) {
        applyPositionsToDom(layoutRef.current, nodeEls.current, edgeEls.current, sparkEls.current, hitEls.current);
        dirtyRef.current = false;
      }
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
  }, [bounds, structureKey]);

  // 滚轮缩放(围绕指针锚点)。
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return undefined;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const rect = svg.getBoundingClientRect();
      const target = transformTargetRef.current;
      const factor = Math.exp(-event.deltaY * 0.0016);
      const nextK = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, target.k * factor));
      const cx = event.clientX - rect.left;
      const cy = event.clientY - rect.top;
      // 目标态为锚点缩放: 屏幕点在世界坐标里保持不动。
      const wx = (cx - target.x) / target.k;
      const wy = (cy - target.y) / target.k;
      target.k = nextK;
      target.x = cx - wx * nextK;
      target.y = cy - wy * nextK;
      transformRef.current = { ...target };
      applyTransformToDom(worldRef.current, transformRef.current);
    };
    svg.addEventListener("wheel", onWheel, { passive: false });
    return () => svg.removeEventListener("wheel", onWheel);
  }, []);

  const toWorld = (clientX: number, clientY: number) => {
    const rect = rectRef.current;
    const tr = transformRef.current;
    if (!rect) return { x: 0, y: 0 };
    return { x: (clientX - rect.left - tr.x) / tr.k, y: (clientY - rect.top - tr.y) / tr.k };
  };

  const onPointerDown = (event: React.PointerEvent<SVGSVGElement>) => {
    if (event.button !== 0) return;
    const target = event.target instanceof Element ? event.target.closest<SVGGElement>("[data-node-id]") : null;
    rectRef.current = svgRef.current?.getBoundingClientRect() ?? null;
    dragRef.current = { pid: target ? Number(target.dataset.nodeId) : null, moved: false, lastX: event.clientX, lastY: event.clientY, mode: target ? "node" : "pan" };
    try { event.currentTarget.setPointerCapture(event.pointerId); } catch { /* 合成事件/非活动指针可能抛 NotFoundError */ }
  };

  const onPointerMove = (event: React.PointerEvent<SVGSVGElement>) => {
    const drag = dragRef.current;
    if (!drag.mode) return;
    const dx = event.clientX - drag.lastX;
    const dy = event.clientY - drag.lastY;
    if (!drag.moved && Math.hypot(event.clientX - drag.lastX, event.clientY - drag.lastY) > DRAG_THRESHOLD) drag.moved = true;
    if (drag.mode === "node" && drag.pid != null) {
      if (!drag.moved) return;
      const pos = layoutRef.current.get(drag.pid);
      if (!pos) return;
      const world = toWorld(event.clientX, event.clientY);
      pos.x = world.x;
      pos.y = world.y;
      pos.vx = 0;
      pos.vy = 0;
      applyPositionsToDom(layoutRef.current, nodeEls.current, edgeEls.current, sparkEls.current, hitEls.current);
      dirtyRef.current = true;
    } else if (drag.mode === "pan") {
      const target = transformTargetRef.current;
      target.x += dx;
      target.y += dy;
      transformRef.current = { ...target };
      applyTransformToDom(worldRef.current, transformRef.current);
      drag.lastX = event.clientX;
      drag.lastY = event.clientY;
    }
  };

  const onPointerUp = (event: React.PointerEvent<SVGSVGElement>) => {
    const drag = dragRef.current;
    dragRef.current = { pid: null, moved: false, lastX: 0, lastY: 0, mode: null };
    try { event.currentTarget.releasePointerCapture(event.pointerId); } catch { /* 指针可能已释放 */ }
    if (drag.mode === "node" && drag.pid != null && !drag.moved) {
      onSelect(drag.pid);
      return;
    }
    if (drag.mode === "pan" && !drag.moved) onSelect(null);
  };

  const onNodeEnter = (pid: number) => {
    const pos = layoutRef.current.get(pid);
    const tr = transformRef.current;
    if (!pos) return;
    setHover({ id: pid, x: pos.x * tr.k + tr.x, y: pos.y * tr.k + tr.y });
  };
  const onNodeLeave = () => setHover(null);

  const resetView = () => {
    const target = transformTargetRef.current;
    target.x = 0;
    target.y = 0;
    target.k = 1;
    transformRef.current = { ...target };
    applyTransformToDom(worldRef.current, transformRef.current);
  };

  const doubleClick = (event: React.MouseEvent<SVGSVGElement>) => {
    const target = event.target instanceof Element ? event.target.closest<SVGGElement>("[data-node-id]") : null;
    resetView();
    if (target) {
      const pid = Number(target.dataset.nodeId);
      onSelect(pid);
      const pos = layoutRef.current.get(pid);
      if (pos) {
        const target2 = transformTargetRef.current;
        target2.x = bounds.width / 2 - pos.x * target2.k;
        target2.y = bounds.height / 2 - pos.y * target2.k;
        transformRef.current = { ...target2 };
        applyTransformToDom(worldRef.current, transformRef.current);
      }
    }
  };

  const showSparks = model.edges.length <= 400;
  const hoverNode = hover ? model.nodeById.get(hover.id) : undefined;

  return (
    <div className="va-graph-stage" ref={containerRef}>
      <svg
        ref={svgRef}
        className={`va-graph-svg${focusId != null ? " focused" : ""}${entering ? " entering" : ""}`}
        width={bounds.width}
        height={bounds.height}
        viewBox={`0 0 ${bounds.width} ${bounds.height}`}
        role="img"
        aria-label={t("detail.vaGraph.stageAria")}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onDoubleClick={doubleClick}
      >
        <defs>
          <clipPath id="va-avatar-clip" clipPathUnits="objectBoundingBox">
            <circle cx="0.5" cy="0.5" r="0.5" />
          </clipPath>
          <radialGradient id="va-node-halo">
            <stop offset="0%" stopColor="rgba(var(--accent-rgb), .5)" />
            <stop offset="100%" stopColor="rgba(var(--accent-rgb), 0)" />
          </radialGradient>
        </defs>
        <g ref={worldRef} className="va-world">
          <g className="va-edges">
            {model.edges.map((edge, edgeIndex) => {
              const key = `${Math.min(edge.a, edge.b)}-${Math.max(edge.a, edge.b)}`;
              const active = relatedIds != null && (relatedIds.has(Number(edge.a)) || relatedIds.has(Number(edge.b)));
              const width = Math.max(1, Math.min(5, 1 + Math.log2(Math.max(1, edge.weight)) * 1.1));
              return (
                <g key={key} className={active ? "va-edge-group active" : "va-edge-group"} style={{ "--ei": edgeIndex } as React.CSSProperties}>
                  <path
                    className="va-edge"
                    pathLength={1}
                    ref={(el) => { if (el) edgeEls.current.set(key, el); else edgeEls.current.delete(key); }}
                    strokeWidth={width}
                  />
                  {showSparks && (
                    <path
                      className="va-edge-spark"
                      pathLength={1}
                      ref={(el) => { if (el) sparkEls.current.set(key, el); else sparkEls.current.delete(key); }}
                    />
                  )}
                  <path
                    className="va-edge-hit"
                    ref={(el) => { if (el) hitEls.current.set(key, el); else hitEls.current.delete(key); }}
                    onClick={(event) => {
                      if (!onEdgeSelect) return;
                      event.stopPropagation();
                      const rect = containerRef.current?.getBoundingClientRect();
                      if (!rect) return;
                      onEdgeSelect(Number(edge.a), Number(edge.b), event.clientX - rect.left, event.clientY - rect.top);
                    }}
                  />
                </g>
              );
            })}
          </g>
          <g className="va-nodes">
            {model.nodes.map((node, index) => {
              const pid = Number(node.id);
              const isSelected = selectedId === pid;
              const isRelated = relatedIds == null || relatedIds.has(pid);
              const isMatched = searchSet.has(pid);
              return (
                <g
                  key={pid}
                  ref={(el) => { if (el) nodeEls.current.set(pid, el); else nodeEls.current.delete(pid); }}
                  className={`va-node${isSelected ? " selected" : ""}${!isRelated ? " unrelated" : ""}${isMatched ? " matched" : ""}${node.avatar ? "" : " no-avatar"}`}
                  data-node-id={pid}
                  style={{ "--i": index } as React.CSSProperties}
                  onPointerEnter={() => onNodeEnter(pid)}
                  onPointerLeave={onNodeLeave}
                >
                  <g className="va-node-pop">
                    <circle className="va-node-halo" r={26} fill="url(#va-node-halo)" />
                    {(isSelected || isMatched) && <circle className="va-node-ring" r={30} />}
                    <image
                      className="va-node-avatar"
                      href={node.avatar || "/static/app-icon-192.png"}
                      clipPath="url(#va-avatar-clip)"
                      width={32}
                      height={32}
                      x={-16}
                      y={-16}
                      preserveAspectRatio="xMidYMid slice"
                      onError={(event) => { event.currentTarget.setAttribute("href", "/static/app-icon-192.png"); }}
                    />
                    <circle className="va-node-border" r={17.5} />
                    <text className="va-node-initial" textAnchor="middle" dy="4">{displayName(node).slice(0, 1)}</text>
                    <text className="va-node-label" textAnchor="middle" dy={38}>{displayName(node)}</text>
                  </g>
                </g>
              );
            })}
          </g>
        </g>
      </svg>
      {hoverNode && hover && (
        <div className="va-graph-tip glass-surface" style={{ left: hover.x, top: hover.y }}>
          <b>{displayName(hoverNode)}</b>
          {hoverNode.name_original && hoverNode.name_original !== hoverNode.name && <small>{hoverNode.name_original}</small>}
          <span>{t("vaGraph.tipWorks", { count: hoverNode.works })} · {t("vaGraph.tipLinks", { count: model.edges.filter((edge) => edge.a === hoverNode.id || edge.b === hoverNode.id).length })}</span>
        </div>
      )}
    </div>
  );
}

/** 轻弧贝塞尔连线(水平中点略下垂, 减少直线交叉的僵硬感)。 */
function edgePath(a: LayoutNode, b: LayoutNode): string {
  const mx = (a.x + b.x) / 2;
  const my = (a.y + b.y) / 2;
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const len = Math.max(1, Math.hypot(dx, dy));
  const off = Math.min(22, len * 0.12);
  const cx = mx + (-dy / len) * off;
  const cy = my + (dx / len) * off;
  return `M ${a.x.toFixed(2)},${a.y.toFixed(2)} Q ${cx.toFixed(2)},${cy.toFixed(2)} ${b.x.toFixed(2)},${b.y.toFixed(2)}`;
}

/** 直写 DOM: 位置更新不经过 React, 避免 rAF 频率下的整树 reconcile。
 * 这些函数必须在事件处理器/布局 effect 里也可独立调用——嵌入式 webview
 * 与后台标签页可能长期不触发 rAF, 图不能依赖它才有可用布局。 */
function applyTransformToDom(world: SVGGElement | null, tr: TransformState) {
  if (!world) return;
  world.setAttribute("transform", `translate(${tr.x.toFixed(2)},${tr.y.toFixed(2)}) scale(${tr.k.toFixed(4)})`);
}

function applyPositionsToDom(
  layout: Map<number, LayoutNode>,
  nodeEls: Map<number, SVGGElement>,
  edgeEls: Map<string, SVGPathElement>,
  sparkEls: Map<string, SVGPathElement>,
  hitEls: Map<string, SVGPathElement>,
) {
  for (const [id, el] of nodeEls) {
    const pos = layout.get(id);
    if (pos) el.setAttribute("transform", `translate(${pos.x.toFixed(2)},${pos.y.toFixed(2)})`);
  }
  for (const [key, el] of edgeEls) {
    const [aStr, bStr] = key.split("-");
    const a = layout.get(Number(aStr));
    const b = layout.get(Number(bStr));
    if (!a || !b) continue;
    el.setAttribute("d", edgePath(a, b));
    const spark = sparkEls.get(key);
    if (spark) spark.setAttribute("d", edgePath(a, b));
    const hit = hitEls.get(key);
    if (hit) hit.setAttribute("d", edgePath(a, b));
  }
}
