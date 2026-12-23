import type Hls from "hls.js";
import { describe, expect, it } from "vitest";
import { connectAdaptiveHls, type AdaptiveHlsCallbacks } from "./connectAdaptiveHls";

const events = { MANIFEST_PARSED: "manifest", LEVEL_SWITCHED: "level", FRAG_LOADED: "loaded",
  FRAG_LOADING: "loading", FRAG_LOAD_EMERGENCY_ABORTED: "emergency",
  FRAG_BUFFERED: "buffered", FRAG_CHANGED: "playing", DESTROYING: "destroy" } as unknown as typeof Hls.Events;
type Handler = (event: string, data: unknown) => void;
class Engine {
  config = { autoStartLoad: true };
  starts: number[] = [];
  listeners = new Map<string, Set<Handler>>();
  on(event: string, handler: Handler) {
    if (!this.listeners.has(event)) this.listeners.set(event, new Set());
    this.listeners.get(event)!.add(handler);
  }
  off(event: string, handler: Handler) { this.listeners.get(event)?.delete(handler); }
  startLoad(at: number) { this.starts.push(at); }
  emit(event: string, data: unknown = {}) { for (const callback of [...(this.listeners.get(event) ?? [])]) callback(event, data); }
}
function setup(deferred = false) {
  const engine = new Engine(); engine.config.autoStartLoad = !deferred;
  const hls = engine as unknown as Hls;
  const calls: string[] = [], rendered: number[] = [], renderedData: unknown[] = [], transfers: unknown[] = [];
  let active = true;
  const callbacks: AdaptiveHlsCallbacks = {
    configure: (_hls, attachment) => { calls.push(`configure:${attachment.profileId}`); },
    levelSwitched: (_hls, index) => { calls.push(`level:${index}`); },
    fragmentLoading: () => {},
    fragmentEmergencyAborted: () => {},
    fragmentLoaded: (_hls, data) => { transfers.push(data); },
    fragmentBuffered: () => { calls.push("quality-buffered"); },
    fragmentChanged: (_hls, index, data) => { rendered.push(index); renderedData.push(data); },
    detach: () => { calls.push("detached"); },
  };
  const connect = () => connectAdaptiveHls(hls, events, callbacks, {
    attachment: { profileId: "auto", attempt: 2, measuredRecipe: { status: "measured" } },
    manifestUrl: "https://player.test/index.m3u8", startPosition: 12,
    isCurrent: () => active, onBuffered: () => { calls.push("presentation-buffered"); },
  });
  return { engine, calls, rendered, renderedData, transfers, callbacks, connect, supersede: () => { active = false; } };
}

describe("request-owned automatic quality HLS events", () => {
  it("configures before a deferred first load and preserves the source start offset", () => {
    const owner = setup(true); owner.connect(); owner.engine.emit(events.MANIFEST_PARSED);
    expect(owner.calls).toEqual(["configure:auto"]);
    expect(owner.engine.starts).toEqual([12]);
  });

  it("does not restart an ordinary automatically started source", () => {
    const owner = setup(); owner.connect(); owner.engine.emit(events.MANIFEST_PARSED);
    expect(owner.calls).toEqual(["configure:auto"]);
    expect(owner.engine.starts).toEqual([]);
  });

  it("does not start a stale source when configuration supersedes its prepare", () => {
    const owner = setup(true);
    owner.callbacks.configure = () => { owner.supersede(); };
    owner.connect(); owner.engine.emit(events.MANIFEST_PARSED);
    expect(owner.engine.starts).toEqual([]);
  });

  it("keeps downloaded level notifications separate from the playing video fragment", () => {
    const owner = setup(); owner.connect(); owner.engine.emit(events.LEVEL_SWITCHED, { level: 2 });
    expect(owner.rendered).toEqual([]);
    owner.engine.emit(events.FRAG_CHANGED, { frag: { type: "audio", level: 2 } });
    owner.engine.emit(events.FRAG_CHANGED, { frag: { type: "main", level: 1, sn: 4 } });
    expect(owner.rendered).toEqual([1]);
    expect(owner.renderedData).toEqual([{ frag: { type: "main", level: 1, sn: 4 } }]);
  });

  it("normalizes genuine fragment and part load stats before buffer completion", () => {
    const owner = setup(); owner.connect();
    const stats = { loaded: 1000, loading: { start: 10, first: 20, end: 100 } };
    const frag = { type: "main", sn: 1, level: 0, duration: 2, stats };
    owner.engine.emit(events.FRAG_LOADED, { frag, part: null });
    expect(owner.transfers).toEqual([{ frag, part: null, stats }]);
    const part = { index: 0, duration: 0.5, stats: { ...stats, loaded: 250 } };
    owner.engine.emit(events.FRAG_LOADED, { frag, part });
    expect(owner.transfers.at(-1)).toEqual({ frag, part, stats: part.stats });
  });

  it("updates the quality policy before the existing presentation buffer gate", () => {
    const owner = setup(); owner.connect(); owner.engine.emit(events.FRAG_BUFFERED);
    expect(owner.calls).toEqual(["quality-buffered", "presentation-buffered"]);
  });

  it("drops every old-owner callback after cancellation or replacement", () => {
    const owner = setup(true); owner.connect(); owner.supersede();
    owner.engine.emit(events.MANIFEST_PARSED);
    owner.engine.emit(events.LEVEL_SWITCHED, { level: 2 });
    owner.engine.emit(events.FRAG_LOADED, { frag: { type: "main" } });
    owner.engine.emit(events.FRAG_BUFFERED);
    owner.engine.emit(events.FRAG_CHANGED, { frag: { type: "main", level: 2 } });
    expect(owner.calls).toEqual([]); expect(owner.transfers).toEqual([]);
    expect(owner.rendered).toEqual([]); expect(owner.engine.starts).toEqual([]);
  });

  it("removes all event handlers and releases policy ownership once on destruction", () => {
    const owner = setup(); const disconnect = owner.connect();
    owner.engine.emit(events.DESTROYING); disconnect();
    owner.engine.emit(events.MANIFEST_PARSED); owner.engine.emit(events.FRAG_BUFFERED);
    expect(owner.calls).toEqual(["detached"]);
    expect([...owner.engine.listeners.values()].every(list => list.size === 0)).toBe(true);
  });
});


it("forwards only current main loading and emergency-abort events and removes both listeners", () => {
  const owner = setup();
  const observations: unknown[] = [];
  Object.assign(owner.callbacks, {
    fragmentLoading: (_hls: Hls, data: unknown) => observations.push(data),
    fragmentEmergencyAborted: (_hls: Hls, data: unknown) => observations.push(data),
  });
  const disconnect = owner.connect();
  const stats = { loaded: 1000, loading: { start: 10, first: 20, end: 0 } };
  const frag = { type: "main", sn: 1, level: 1, duration: 2, stats };
  owner.engine.emit(events.FRAG_LOADING, { frag });
  owner.engine.emit(events.FRAG_LOAD_EMERGENCY_ABORTED, { frag, part: null, stats });
  expect(observations).toEqual([{ frag, part: undefined, stats }, { frag, part: null, stats }]);
  owner.engine.emit(events.FRAG_LOADING, { frag: { ...frag, type: "audio" } });
  owner.supersede();
  owner.engine.emit(events.FRAG_LOAD_EMERGENCY_ABORTED, { frag, part: null, stats });
  expect(observations).toHaveLength(2);
  disconnect();
  expect([...owner.engine.listeners.values()].every(list => list.size === 0)).toBe(true);
});
