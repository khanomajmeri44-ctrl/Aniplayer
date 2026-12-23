import { describe, expect, it } from "vitest";
import type { VoiceGraphPayload } from "../../types";
import { DEFAULT_VISIBLE_COUNT, buildGraphModel, edgeKey, searchNodeIds, sharedSubjectsOf, topWorksOf, visibleSlice } from "./model";

const payload: VoiceGraphPayload = {
  ok: true,
  state: "ready",
  subject_count: 2,
  library_subjects: 2,
  total_nodes: 3,
  nodes: [
    { id: 1, name: "声优甲", name_original: "Alice", avatar: "/api/v1/media/image?purpose=bangumi&url=x", works: 2, lead_roles: 1, top_works: [100] },
    { id: 2, name: "声优乙", name_original: "Bob", works: 2, lead_roles: 0, top_works: [100] },
    { id: 3, name: "声优丙", name_original: "Carol", works: 1, lead_roles: 0, top_works: [] },
  ],
  edges: [
    { a: 1, b: 2, weight: 2, subjects: [100, 200] },
    { a: 2, b: 3, weight: 1, subjects: [200] },
  ],
  subjects: {
    "100": { id: 100, title: "作品一", cover: "/api/v1/media/image?purpose=bangumi&url=c1" },
    "200": { id: 200, title: "作品二" },
  },
  cache: { hit: false, age_seconds: 0 },
};

describe("buildGraphModel", () => {
  it("indexes nodes, edges and neighbor lists by weight order", () => {
    const model = buildGraphModel(payload);
    expect(model.nodeById.size).toBe(3);
    expect(model.edges.length).toBe(2);
    expect(model.neighbors.get(2)).toEqual([1, 3]);
    expect(model.edgeByKey.get(edgeKey(1, 2))?.weight).toBe(2);
    expect(model.subjectCount).toBe(2);
    expect(model.state).toBe("ready");
  });

  it("drops dangling edges whose endpoints are missing", () => {
    const model = buildGraphModel({ ...payload, nodes: payload.nodes.slice(0, 2) });
    expect(model.edges.every((edge) => model.nodeById.has(edge.a) && model.nodeById.has(edge.b))).toBe(true);
  });
});

describe("visibleSlice", () => {
  it("keeps head nodes, their edges and referenced subjects only", () => {
    const model = buildGraphModel(payload);
    const slice = visibleSlice(model, 2);
    expect(slice.nodes.map((node) => node.id)).toEqual([1, 2]);
    expect(slice.edges.length).toBe(1);
    expect(Object.keys(slice.subjects).sort()).toEqual(["100", "200"]);
    expect(slice.totalNodes).toBe(3);
  });

  it("clamps to at least one node", () => {
    const model = buildGraphModel(payload);
    expect(visibleSlice(model, 0).nodes.length).toBe(1);
    expect(visibleSlice(model, DEFAULT_VISIBLE_COUNT * 3).nodes.length).toBe(3);
  });
});

describe("searchNodeIds", () => {
  it("matches chinese and original names case-insensitively in degree order", () => {
    const model = buildGraphModel(payload);
    expect(searchNodeIds(model, "声优")).toEqual([1, 2, 3]);
    expect(searchNodeIds(model, "bob")).toEqual([2]);
    expect(searchNodeIds(model, "")).toEqual([]);
  });
});

describe("sharedSubjectsOf / topWorksOf", () => {
  it("returns subject metadata for edge and node references", () => {
    const model = buildGraphModel(payload);
    expect(sharedSubjectsOf(model, 2, 1).map((subject) => subject.id)).toEqual([100, 200]);
    expect(sharedSubjectsOf(model, 1, 3)).toEqual([]);
    expect(topWorksOf(model, payload.nodes[0]).map((subject) => subject.id)).toEqual([100]);
  });
});
