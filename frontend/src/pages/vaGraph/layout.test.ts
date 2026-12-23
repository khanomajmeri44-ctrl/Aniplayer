import { describe, expect, it } from "vitest";
import type { VoiceGraphEdge, VoiceGraphNode } from "../../types";
import { createLayoutNodes, mulberry32, nodeRadius, runForceLayout, stepForceLayout, toLayoutEdges } from "./layout";

const nodes: VoiceGraphNode[] = [
  { id: 1, name: "A", works: 6, lead_roles: 1, top_works: [] },
  { id: 2, name: "B", works: 3, lead_roles: 0, top_works: [] },
  { id: 3, name: "C", works: 1, lead_roles: 0, top_works: [] },
  { id: 4, name: "D", works: 2, lead_roles: 0, top_works: [] },
];
const edges: VoiceGraphEdge[] = [
  { a: 1, b: 2, weight: 3, subjects: [1] },
  { a: 2, b: 3, weight: 1, subjects: [1] },
];
const bounds = { width: 800, height: 600 };

describe("mulberry32", () => {
  it("is deterministic per seed", () => {
    const a = mulberry32(42);
    const b = mulberry32(42);
    expect([a(), a(), a()]).toEqual([b(), b(), b()]);
  });
});

describe("nodeRadius", () => {
  it("grows with works and is capped", () => {
    expect(nodeRadius({ id: 1, name: "x", works: 0, lead_roles: 0 })).toBe(17);
    expect(nodeRadius({ id: 1, name: "x", works: 100, lead_roles: 0 })).toBe(32);
  });
});

describe("runForceLayout", () => {
  it("is deterministic: same input, same output", () => {
    const first = runForceLayout(nodes, edges, { ...bounds, seed: 7 });
    const second = runForceLayout(nodes, edges, { ...bounds, seed: 7 });
    expect([...first.keys()]).toEqual([...second.keys()]);
    for (const [id, pos] of first) {
      expect(second.get(id)!.x).toBeCloseTo(pos.x, 6);
      expect(second.get(id)!.y).toBeCloseTo(pos.y, 6);
    }
  });

  it("settles without NaN and keeps every node inside bounds", () => {
    const layout = runForceLayout(nodes, edges, { ...bounds });
    for (const pos of layout.values()) {
      expect(Number.isFinite(pos.x)).toBe(true);
      expect(Number.isFinite(pos.y)).toBe(true);
      expect(pos.x).toBeGreaterThanOrEqual(0);
      expect(pos.x).toBeLessThanOrEqual(bounds.width);
      expect(pos.y).toBeGreaterThanOrEqual(0);
      expect(pos.y).toBeLessThanOrEqual(bounds.height);
    }
  });

  it("holds connected pairs near the spring rest length and keeps lone pairs apart", () => {
    const pair = [{ id: 1, name: "A", works: 2, lead_roles: 0, top_works: [] }, { id: 2, name: "B", works: 2, lead_roles: 0, top_works: [] }];
    const connected = runForceLayout(pair, [{ a: 1, b: 2, weight: 1, subjects: [1] }], { ...bounds, seed: 5, iterations: 560 });
    const apart = runForceLayout(pair, [], { ...bounds, seed: 5, iterations: 560 });
    const dConnected = Math.hypot(connected.get(1)!.x - connected.get(2)!.x, connected.get(1)!.y - connected.get(2)!.y);
    const dApart = Math.hypot(apart.get(1)!.x - apart.get(2)!.x, apart.get(1)!.y - apart.get(2)!.y);
    // weight=1 的 rest = rA + rB + 92 = 126; 弹簧应把直连对固定在其附近。
    expect(Math.abs(dConnected - 126)).toBeLessThanOrEqual(14);
    // 无边的一对不重叠(斥力至少撑开一个可读距离)。
    expect(dApart).toBeGreaterThan(60);
  });

  it("steps reduce energy in aggregate", () => {
    const layout = createLayoutNodes(nodes, bounds, 3);
    const simEdges = toLayoutEdges(edges);
    const first = stepForceLayout(layout, simEdges, bounds, 1);
    let last = first;
    let alpha = 1;
    for (let i = 0; i < 60; i += 1) {
      last = stepForceLayout(layout, simEdges, bounds, alpha);
      alpha = Math.max(0.02, alpha * 0.92);
    }
    expect(last).toBeLessThan(first);
  });
});
