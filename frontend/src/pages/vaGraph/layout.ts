import type { VoiceGraphEdge, VoiceGraphNode } from "../../types";

/** 自研力导向布局(无外部依赖): 斥力 + 边弹簧 + 向心力 + 阻尼。
 * 固定种子随机初始位 → 同一输入永远得到同一布局(测试确定性)。 */

export interface LayoutNode {
  id: number;
  x: number;
  y: number;
  vx: number;
  vy: number;
  radius: number;
}

export interface LayoutEdge {
  a: number;
  b: number;
  weight: number;
}

export interface LayoutBounds {
  width: number;
  height: number;
}

interface SimParams {
  repulsion: number;
  /** 直连节点间的斥力折减: 弹簧要把它们固定在 rest 附近, 斥力过强会顶开。 */
  adjacentDamping: number;
  spring: number;
  centerPull: number;
  friction: number;
  maxSpeed: number;
}

const PARAMS: SimParams = {
  repulsion: 9000,
  adjacentDamping: 0.35,
  spring: 0.028,
  centerPull: 0.0045,
  friction: 0.86,
  maxSpeed: 14,
};

/** mulberry32: 小而稳定的可种子 PRNG。 */
export function mulberry32(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function edgeKeyOf(a: number, b: number): string {
  return a < b ? `${a}-${b}` : `${b}-${a}`;
}

/** 节点显示半径: 出演作品越多越大(有上限)。 */
export function nodeRadius(node: VoiceGraphNode): number {
  return 17 + Math.min(15, Math.sqrt(Math.max(0, Number(node.works) || 0)) * 3.2);
}

export function createLayoutNodes(nodes: VoiceGraphNode[], bounds: LayoutBounds, seed = 20261130): Map<number, LayoutNode> {
  const random = mulberry32(seed);
  const layout = new Map<number, LayoutNode>();
  const margin = 60;
  for (const node of nodes) {
    layout.set(Number(node.id), {
      id: Number(node.id),
      x: margin + random() * Math.max(1, bounds.width - margin * 2),
      y: margin + random() * Math.max(1, bounds.height - margin * 2),
      vx: 0,
      vy: 0,
      radius: nodeRadius(node),
    });
  }
  return layout;
}

export function toLayoutEdges(edges: VoiceGraphEdge[]): LayoutEdge[] {
  return edges.map((edge) => ({ a: Number(edge.a), b: Number(edge.b), weight: Number(edge.weight) || 1 }));
}

/** 单步模拟; 返回本步总动能(收敛判据)。 */
export function stepForceLayout(nodes: Map<number, LayoutNode>, layoutEdges: LayoutEdge[], bounds: LayoutBounds, alpha: number): number {
  const list = [...nodes.values()];
  const centerX = bounds.width / 2;
  const centerY = bounds.height / 2;
  const linked = new Set(layoutEdges.map((edge) => edgeKeyOf(edge.a, edge.b)));
  let energy = 0;
  for (let i = 0; i < list.length; i += 1) {
    const node = list[i];
    let fx = (centerX - node.x) * PARAMS.centerPull;
    let fy = (centerY - node.y) * PARAMS.centerPull;
    for (let j = 0; j < list.length; j += 1) {
      if (i === j) continue;
      const other = list[j];
      const dx = node.x - other.x;
      const dy = node.y - other.y;
      const distanceSq = dx * dx + dy * dy;
      const distance = Math.max(12, Math.sqrt(distanceSq));
      const damping = linked.has(edgeKeyOf(node.id, other.id)) ? PARAMS.adjacentDamping : 1;
      const force = (PARAMS.repulsion * alpha * damping) / distanceSq;
      fx += (dx / distance) * force;
      fy += (dy / distance) * force;
    }
    node.vx = (node.vx + fx) * PARAMS.friction;
    node.vy = (node.vy + fy) * PARAMS.friction;
  }
  for (const edge of layoutEdges) {
    const a = nodes.get(edge.a);
    const b = nodes.get(edge.b);
    if (!a || !b) continue;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const distance = Math.max(1, Math.sqrt(dx * dx + dy * dy));
    // 越多共同作品, 弹簧越紧(想靠得越近)。
    const rest = a.radius + b.radius + 92 - Math.min(46, (edge.weight - 1) * 14);
    const force = (distance - rest) * PARAMS.spring * alpha;
    const ux = (dx / distance) * force;
    const uy = (dy / distance) * force;
    a.vx += ux;
    a.vy += uy;
    b.vx -= ux;
    b.vy -= uy;
  }
  for (const node of list) {
    const speed = Math.hypot(node.vx, node.vy);
    if (speed > PARAMS.maxSpeed) {
      node.vx = (node.vx / speed) * PARAMS.maxSpeed;
      node.vy = (node.vy / speed) * PARAMS.maxSpeed;
    }
    node.x += node.vx;
    node.y += node.vy;
    const minX = node.radius + 10;
    const maxX = Math.max(minX + 1, bounds.width - node.radius - 10);
    const minY = node.radius + 10;
    const maxY = Math.max(minY + 1, bounds.height - node.radius - 10);
    if (node.x < minX) { node.x = minX; node.vx = 0; }
    if (node.x > maxX) { node.x = maxX; node.vx = 0; }
    if (node.y < minY) { node.y = minY; node.vy = 0; }
    if (node.y > maxY) { node.y = maxY; node.vy = 0; }
    energy += node.vx * node.vx + node.vy * node.vy;
  }
  return energy;
}

export interface RunOptions extends LayoutBounds {
  iterations?: number;
  seed?: number;
}

/** 同步跑完整个模拟(测试/无动画模式)。 */
export function runForceLayout(nodes: VoiceGraphNode[], edges: VoiceGraphEdge[], options: RunOptions): Map<number, LayoutNode> {
  const layout = createLayoutNodes(nodes, options, options.seed);
  const layoutEdges = toLayoutEdges(edges);
  const iterations = options.iterations ?? 320;
  let alpha = 1;
  for (let i = 0; i < iterations; i += 1) {
    const energy = stepForceLayout(layout, layoutEdges, options, alpha);
    alpha = Math.max(0.02, alpha * 0.985);
    if (energy < 0.4) break;
  }
  return layout;
}

export const SIM_FRICTION = PARAMS.friction;
