import type { VoiceGraphEdge, VoiceGraphNode, VoiceGraphPayload, VoiceGraphSubject } from "../../types";

/** 关系图可见模型的默认头部规模: 度数最高的前 N 位声优。
 * 后端快照最多 240 个节点, 默认只渲染头部子集保证动画流畅。 */
export const DEFAULT_VISIBLE_COUNT = 28;
export const MIN_VISIBLE_COUNT = 12;

export interface GraphModel {
  nodes: VoiceGraphNode[];
  nodeById: Map<number, VoiceGraphNode>;
  edges: VoiceGraphEdge[];
  /** 声优 -> 相邻声优 id 列表(按共同作品数降序)。 */
  neighbors: Map<number, number[]>;
  /** 无向边查找键 "min-max" -> 边。 */
  edgeByKey: Map<string, VoiceGraphEdge>;
  subjects: Record<string, VoiceGraphSubject>;
  totalNodes: number;
  subjectCount: number;
  state: "ready" | "warming";
}

export function edgeKey(a: number, b: number): string {
  return a < b ? `${a}-${b}` : `${b}-${a}`;
}

export function buildGraphModel(payload: VoiceGraphPayload): GraphModel {
  const nodes = payload.nodes || [];
  const nodeById = new Map<number, VoiceGraphNode>();
  for (const node of nodes) nodeById.set(Number(node.id), node);
  const edges = (payload.edges || []).filter((edge) => nodeById.has(Number(edge.a)) && nodeById.has(Number(edge.b)));
  const adjacency = new Map<number, { id: number; weight: number }[]>();
  const edgeByKey = new Map<string, VoiceGraphEdge>();
  for (const edge of edges) {
    const a = Number(edge.a);
    const b = Number(edge.b);
    edgeByKey.set(edgeKey(a, b), edge);
    if (!adjacency.has(a)) adjacency.set(a, []);
    if (!adjacency.has(b)) adjacency.set(b, []);
    adjacency.get(a)!.push({ id: b, weight: Number(edge.weight) || 0 });
    adjacency.get(b)!.push({ id: a, weight: Number(edge.weight) || 0 });
  }
  const neighbors = new Map<number, number[]>();
  for (const [id, list] of adjacency) {
    neighbors.set(id, list.sort((x, y) => y.weight - x.weight).map((row) => row.id));
  }
  return {
    nodes,
    nodeById,
    edges,
    neighbors,
    edgeByKey,
    subjects: payload.subjects || {},
    totalNodes: Number(payload.total_nodes) || nodes.length,
    subjectCount: Number(payload.subject_count) || 0,
    state: payload.state === "ready" ? "ready" : "warming",
  };
}

/** 可见子集投影: 头部 count 个节点 + 它们之间的边 + 相关作品元数据。 */
export function visibleSlice(model: GraphModel, count: number): GraphModel {
  const visibleNodes = model.nodes.slice(0, Math.max(1, Math.min(count, model.nodes.length)));
  const kept = new Set(visibleNodes.map((node) => Number(node.id)));
  const edges = model.edges.filter((edge) => kept.has(Number(edge.a)) && kept.has(Number(edge.b)));
  const subjects: Record<string, VoiceGraphSubject> = {};
  const takeSubject = (id: number) => {
    const subject = model.subjects[String(id)];
    if (subject) subjects[String(id)] = subject;
  };
  for (const edge of edges) {
    for (const subjectId of edge.subjects || []) takeSubject(Number(subjectId));
  }
  for (const node of visibleNodes) {
    for (const subjectId of node.top_works || []) takeSubject(Number(subjectId));
  }
  return { ...model, nodes: visibleNodes, edges, subjects };
}

export function neighborsOf(model: GraphModel, personId: number): VoiceGraphNode[] {
  return (model.neighbors.get(personId) || [])
    .map((id) => model.nodeById.get(id))
    .filter((node): node is VoiceGraphNode => Boolean(node));
}

/** 两个声优的共同作品元数据(边 subjects 引用)。 */
export function sharedSubjectsOf(model: GraphModel, a: number, b: number): VoiceGraphSubject[] {
  const edge = model.edgeByKey.get(edgeKey(a, b));
  if (!edge) return [];
  return (edge.subjects || [])
    .map((id) => model.subjects[String(id)])
    .filter((subject): subject is VoiceGraphSubject => Boolean(subject));
}

/** 节点代表作元数据(tooltip 用)。 */
export function topWorksOf(model: GraphModel, node: VoiceGraphNode): VoiceGraphSubject[] {
  return (node.top_works || [])
    .map((id) => model.subjects[String(id)])
    .filter((subject): subject is VoiceGraphSubject => Boolean(subject));
}

/** 搜索: 名字(中文/原文)大小写不敏感包含匹配, 返回节点 id 列表(度数序)。 */
export function searchNodeIds(model: GraphModel, query: string): number[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [];
  const hits: number[] = [];
  for (const node of model.nodes) {
    const haystack = `${node.name || ""} ${node.name_original || ""}`.toLowerCase();
    if (haystack.includes(needle)) hits.push(Number(node.id));
  }
  return hits;
}

/** 展示名: 中文名缺失时回落原文。 */
export function displayName(node: VoiceGraphNode): string {
  return node.name || node.name_original || `#${node.id}`;
}
