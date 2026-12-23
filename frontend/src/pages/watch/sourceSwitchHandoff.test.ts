import { describe, expect, it } from "vitest";
import { boundedSourceSwitchStart, SourceSwitchHandoffStore } from "./sourceSwitchHandoff";

describe("SourceSwitchHandoffStore", () => {
  it("preserves exact live position and outgoing transcode lease across a source switch", () => {
    let now = 1_000;
    const store = new SourceSwitchHandoffStore(() => now);
    store.begin({
      bangumiId: 77,
      episode: 21,
      episodeKind: "tv",
      toFile: 1,
      toSourceId: "src-1",
      position: 720.5,
      duration: 1420,
      autoplay: true,
      replaceLeaseKey: "lease-old",
    });

    const consumed = store.consume(77, 21, "tv", 1);
    expect(consumed).toMatchObject({
      toFile: 1,
      toSourceId: "src-1",
      position: 720.5,
      duration: 1420,
      autoplay: true,
      replaceLeaseKey: "lease-old",
    });
    // Consumed once only
    expect(store.consume(77, 21, "tv", 1)).toBeNull();
    now += 500;
  });

  it("carries original position and lease across rapid A -> B -> C switches while B is still loading", () => {
    let now = 1_000;
    const store = new SourceSwitchHandoffStore(() => now);
    store.begin({
      bangumiId: 77,
      episode: 21,
      episodeKind: "tv",
      toFile: 1,
      toSourceId: "src-1",
      position: 420,
      duration: 1420,
      autoplay: true,
      replaceLeaseKey: "lease-a",
    });
    now += 200;
    // User clicks source 2 while source 1 is still loading (position=0, no lease yet)
    store.begin({
      bangumiId: 77,
      episode: 21,
      episodeKind: "tv",
      toFile: 2,
      toSourceId: "src-2",
      position: 0,
      duration: 0,
      autoplay: false,
      replaceLeaseKey: null,
    });
    const consumed = store.consume(77, 21, "tv", 2);
    expect(consumed).toMatchObject({
      toFile: 2,
      toSourceId: "src-2",
      position: 420,
      duration: 1420,
      autoplay: true,
      replaceLeaseKey: "lease-a",
    });
  });

  it("expires stale handoffs and clears when navigating to a different episode", () => {
    let now = 1_000;
    const store = new SourceSwitchHandoffStore(() => now);
    store.begin({
      bangumiId: 77,
      episode: 21,
      episodeKind: "tv",
      toFile: 1,
      toSourceId: "src-1",
      position: 300,
      duration: 1420,
      autoplay: true,
      replaceLeaseKey: null,
    });
    expect(store.consume(77, 22, "tv", 0)).toBeNull();
    expect(store.consume(77, 21, "tv", 1)).toBeNull();

    store.begin({
      bangumiId: 77,
      episode: 21,
      episodeKind: "tv",
      toFile: 1,
      toSourceId: "src-1",
      position: 300,
      duration: 1420,
      autoplay: true,
      replaceLeaseKey: null,
    });
    now += 31_000;
    expect(store.consume(77, 21, "tv", 1)).toBeNull();
  });

  it("clamps switch position safely to target duration without rewinding positions <= 5s", () => {
    expect(boundedSourceSwitchStart(3.4, 1420)).toBeCloseTo(3.4, 3);
    expect(boundedSourceSwitchStart(1435, 1420)).toBeCloseTo(1419, 3);
    expect(boundedSourceSwitchStart(720, 0)).toBe(720);
    expect(boundedSourceSwitchStart(-5, 1420)).toBe(0);
  });
});
