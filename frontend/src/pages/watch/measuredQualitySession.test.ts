import { describe, expect, it } from "vitest";
import { MeasuredQualitySession, type MeasuredQualityInput } from "./measuredQualitySession";

const master = `https://player.test/api/transcode/hls/${"a".repeat(64)}/index.m3u8`;
function session(qualities = [38, 44], heights = [720, 1080], startedAt = -100_000) {
  return MeasuredQualitySession.attach({
    recipe: { status: "measured", recipe_id: "f".repeat(64), metric: "xpsnr-luma-7.1.5",
      comparison: "sampled-content", render_basis: "source", budget_basis: "delivered-kbps",
      source_height: 1080, coverage: [[0, 3]], renditions: [
        { id: "low", height: heights[0], measured_kbps: 1200, quality: qualities[0], playlist: "stream_low.m3u8" },
        { id: "high", height: heights[1], measured_kbps: 2400, quality: qualities[1], playlist: "stream_high.m3u8" }] },
    levels: [{ uri: "stream_high.m3u8", height: heights[1], bitrate: 2400000 }, { uri: "stream_low.m3u8", height: heights[0], bitrate: 1200000 }],
    manifestUrl: master, origin: "https://player.test", startedAt,
  })!;
}
function startupSession(qualities = [38, 44], heights = [720, 1080]) {
  return session(qualities, heights, 0);
}
function startupLadderSession(startedAt = 0) {
  return MeasuredQualitySession.attach({
    recipe: { status: "measured", recipe_id: "f".repeat(64), metric: "xpsnr-luma-7.1.5",
      comparison: "sampled-content", render_basis: "source", budget_basis: "delivered-kbps",
      source_height: 1080, coverage: [[0, 3]], renditions: [
        { id: "low", height: 720, measured_kbps: 1000, quality: 30, playlist: "stream_low.m3u8" },
        { id: "mid", height: 720, measured_kbps: 2000, quality: 40, playlist: "stream_mid.m3u8" },
        { id: "high", height: 1080, measured_kbps: 4000, quality: 50, playlist: "stream_high.m3u8" }] },
    levels: [{ uri: "stream_high.m3u8", height: 1080, bitrate: 4000000 },
      { uri: "stream_low.m3u8", height: 720, bitrate: 1000000 },
      { uri: "stream_mid.m3u8", height: 720, bitrate: 2000000 }],
    manifestUrl: master, origin: "https://player.test", startedAt,
  })!;
}
function input(at: number, id: string, overrides: Partial<MeasuredQualityInput> = {}): MeasuredQualityInput {
  return { source: "blob:one", rate: 1, now: at, throughputKbps: 4000, bufferedAhead: 16, stalls: 0,
    sample: { id, source: "blob:one", rate: 1, at }, ...overrides };
}
function promoted() {
  const value = session();
  value.evaluate(input(0, "a"));
  expect(value.evaluate(input(6000, "b")).index).toBe(0);
  return value;
}

describe("actual measured automatic selection session", () => {
  it("starts with the lowest measured delivery cost independently of height and manifest order", () => {
    expect(session().initialLevel).toBe(1);
    expect(session([44, 46], [1080, 720]).initialLevel).toBe(1);
  });

  it("keeps a dominating720 rendition even when bandwidth supports the worse1080 point", () => {
    const value = session([44, 40]);
    value.evaluate(input(0, "a"));
    expect(value.evaluate(input(6000, "b"))).toMatchObject({ index: 1, kind: "hold" });
  });

  it("promotes measured quality after two fresh proofs spanning6s and12s contiguous buffer", () => {
    const value = session();
    expect(value.evaluate(input(0, "a"))).toMatchObject({ index: 1, kind: "hold" });
    expect(value.evaluate(input(6000, "b", { bufferedAhead: 11 }))).toMatchObject({ index: 1, kind: "hold" });
    expect(value.evaluate(input(7000, "c", { bufferedAhead: 12 }))).toMatchObject({ index: 0, kind: "switch" });
  });

  it("never counts repeated timer evaluations as new throughput evidence", () => {
    const value = session();
    value.evaluate(input(0, "same"));
    expect(value.evaluate(input(6000, "same"))).toMatchObject({ index: 1, kind: "hold" });
    expect(value.evaluate(input(12000, "same"))).toMatchObject({ index: 1, kind: "hold" });
  });

  it("expires old proof even if evaluation was suspended while playback was paused", () => {
    const value = session();
    value.evaluate(input(0, "before-pause"));
    expect(value.evaluate(input(11000, "after-pause")).index).toBe(1);
    expect(value.evaluate(input(17000, "second-fresh")).index).toBe(0);
  });

  it("requires bounded sustained low-bandwidth proof before reducing quality", () => {
    const value = promoted();
    expect(value.evaluate(input(7000, "slow-a", { throughputKbps: 2000 }))).toMatchObject({ index: 0, kind: "hold" });
    expect(value.evaluate(input(13000, "slow-b", { throughputKbps: 2000 }))).toMatchObject({ index: 1, kind: "switch" });
  });

  it("allows an urgent measured downgrade after two actual stalls with fresh low-bandwidth evidence", () => {
    expect(promoted().evaluate(input(7000, "slow", { throughputKbps: 2000, stalls: 2 })))
      .toMatchObject({ index: 1, kind: "switch" });
  });

  it("does not mistake encoder waiting or stale evidence for a measured network downgrade", () => {
    const value = promoted();
    expect(value.evaluate(input(7000, "no-proof", { throughputKbps: null, sample: null, stalls: 2 }))).toMatchObject({ index: 0, kind: "hold" });
    expect(value.evaluate(input(20000, "stale", { throughputKbps: 500, sample: { id: "old", source: "blob:one", rate: 1, at: 7000 }, stalls: 2 })))
      .toMatchObject({ index: 0, kind: "hold" });
  });

  it("reports insufficient HD budget honestly while requesting the real lowest-cost HD point", () => {
    const decision = session().evaluate(input(0, "slow", { throughputKbps: 500 }));
    expect(decision).toMatchObject({ index: 1, kind: "insufficient", point: { height: 720, id: "low" } });
  });

  it("accounts for playback consumption rate instead of treating2x as1x", () => {
    const value = session();
    const fast = (at: number, id: string) => input(at, id, { rate: 2, sample: { id, source: "blob:one", rate: 2, at } });
    value.evaluate(fast(0, "a"));
    expect(value.evaluate(fast(6000, "b")).index).toBe(1);
  });

  it("drops old-source and seek evidence before considering a promotion", () => {
    const value = session();
    value.evaluate(input(0, "old"));
    const changed = input(6000, "new", { source: "blob:two", sample: { id: "new", source: "blob:two", rate: 1, at: 6000 } });
    expect(value.evaluate(changed).index).toBe(1);
    value.resetEvidence();
    expect(value.evaluate({ ...changed, now: 12000, sample: { ...changed.sample!, id: "after-seek", at: 12000 } }).index).toBe(1);
  });

  it("restores quality after recovery without a rapid down-up loop", () => {
    const value = promoted();
    value.evaluate(input(7000, "slow", { throughputKbps: 2000, stalls: 2 }));
    value.evaluate(input(8000, "recovered-a"));
    expect(value.evaluate(input(14000, "recovered-b")).index).toBe(1);
    expect(value.evaluate(input(23000, "recovered-c"))).toMatchObject({ index: 0, kind: "switch" });
  });

  it("publishes the playing fragment identity rather than a requested target", () => {
    const value = promoted();
    expect(value.confirmedRendition(1, 720)?.id).toBe("low");
    expect(value.confirmedRendition(0, 720)).toBeNull();
    expect(value.confirmedRendition(0, 1080)?.id).toBe("high");
    expect(value.confirmedRendition(99, 1080)).toBeNull();
  });

  it("keeps distinct bitrate identities when the decoder resolution is the same", () => {
    const value = session([38, 44], [720, 720]);
    expect(value.confirmedRendition(0, 720)?.measured_kbps).toBe(2400);
    expect(value.confirmedRendition(1, 720)?.measured_kbps).toBe(1200);
  });

  it("does not create a measured controller for absent or unmeasured output", () => {
    expect(MeasuredQualitySession.attach({ recipe: { status: "unmeasured" }, levels: [], manifestUrl: master,
      origin: "https://player.test", startedAt: 0 })).toBeNull();
  });
});

it("starts one frontier step at a time and consumes each startup sample once", () => {
  const value = startupLadderSession();
  const fast = (now: number, id: string) => input(now, id, { throughputKbps: 30_000,
    sample: { id, source: "blob:one", rate: 1, at: now, bytes: 200000, downloadSeconds: 0.02 } });
  expect(value.requestedLevel).toBe(1); // HLS index0 is high; the cheapest frontier point is low at index1.
  expect(value.evaluate(fast(0, "a"))).toMatchObject({ kind: "switch", index: 2, point: { id: "mid" } });
  expect(value.evaluate(fast(3000, "a"))).toMatchObject({ kind: "hold", index: 2 });
  expect(value.evaluate(fast(4000, "b"))).toMatchObject({ kind: "switch", index: 0, point: { id: "high" } });
});

it("requires an 8s startup buffer and uses the startup throughput budget", () => {
  const value = startupSession();
  const sample = (now: number, id: string, bufferedAhead: number) => input(now, id, { bufferedAhead });
  expect(value.evaluate(sample(0, "a", 7))).toMatchObject({ kind: "hold", index: 1 });
  expect(value.evaluate(sample(3000, "b", 8))).toMatchObject({ kind: "switch", index: 0 });
  const budgeted = startupLadderSession();
  expect(budgeted.evaluate(input(0, "a", { throughputKbps: 2500 }))).toMatchObject({ kind: "hold", index: 1 });
  expect(budgeted.evaluate(input(3000, "b", { throughputKbps: 3000 }))).toMatchObject({ kind: "switch", index: 2 });
});

it("keeps startup buffer thresholds in wall-clock seconds at2x playback", () => {
  const value = startupSession();
  const fast2 = (now: number, id: string, bufferedAhead: number) => input(now, id, { rate: 2,
    bufferedAhead, throughputKbps: 8000, sample: { id, source: "blob:one", rate: 2, at: now } });
  expect(value.evaluate(fast2(0, "a", 7))).toMatchObject({ kind: "hold", index: 1 });
  // 8 media seconds are only4 wall-clock seconds at2x.
  expect(value.evaluate(fast2(3000, "b", 8))).toMatchObject({ kind: "hold", index: 1 });
  expect(value.evaluate(fast2(6000, "c", 16))).toMatchObject({ kind: "switch", index: 0 });
});

it("clears startup proofs across resetEvidence so one new sample only steps one rung", () => {
  const value = startupLadderSession();
  expect(value.evaluate(input(1000, "old", { throughputKbps: 2000, bufferedAhead: 0 })))
    .toMatchObject({ kind: "hold", index: 1 });
  value.resetEvidence(2000);
  expect(value.evaluate(input(4000, "new", { throughputKbps: 10_000, bufferedAhead: 12 })))
    .toMatchObject({ kind: "switch", index: 2, point: { id: "mid" } });

  const control = startupLadderSession();
  control.resetEvidence(2000);
  expect(control.evaluate(input(4000, "new", { throughputKbps: 10_000, bufferedAhead: 12 })))
    .toMatchObject({ kind: "switch", index: 2, point: { id: "mid" } });
});

it("requires two fresh post-reset proofs before jumping to the final target", () => {
  const value = startupLadderSession();
  value.evaluate(input(1000, "old", { throughputKbps: 2000, bufferedAhead: 0 }));
  value.resetEvidence(2000);
  expect(value.evaluate(input(4000, "new-a", { throughputKbps: 10_000, bufferedAhead: 12 })))
    .toMatchObject({ kind: "switch", index: 2, point: { id: "mid" } });
  expect(value.evaluate(input(10_000, "new-b", { throughputKbps: 10_000, bufferedAhead: 16 })))
    .toMatchObject({ kind: "switch", index: 0, point: { id: "high" } });
});

it("does not count a repeated post-reset sample as a second proof", () => {
  const value = startupLadderSession();
  value.evaluate(input(1000, "old", { throughputKbps: 2000, bufferedAhead: 0 }));
  value.resetEvidence(2000);
  expect(value.evaluate(input(4000, "new", { throughputKbps: 10_000, bufferedAhead: 12 })))
    .toMatchObject({ kind: "switch", index: 2 });
  expect(value.evaluate(input(10_000, "new", { throughputKbps: 10_000, bufferedAhead: 16 })))
    .toMatchObject({ kind: "hold", index: 2 });
});

it("leaves startup after the target is held for4s with12s buffer", () => {
  const value = startupLadderSession();
  const fast = (now: number, id: string) => input(now, id, { throughputKbps: 30_000 });
  value.evaluate(fast(0, "a"));
  value.evaluate(fast(1000, "b"));
  value.evaluate(fast(2000, "c"));
  expect(value.requestedLevel).toBe(0);
  value.evaluate(fast(6000, "d"));
  expect(value.stage).toBe("startup");
  value.evaluate(fast(10000, "e"));
  expect(value.stage).toBe("steady");
});

it("keeps the full sustained-proof rule for recovery after a previous measured switch", () => {
  const value = promoted();
  value.evaluate(input(7000, "slow", { throughputKbps: 2000, stalls: 2 }));
  for (const [now, id] of [[23000, "fast-a"], [23100, "fast-b"]] as const) {
    expect(value.evaluate(input(now, id, { throughputKbps: 30000,
      sample: { id, source: "blob:one", rate: 1, at: now, bytes: 200000, downloadSeconds: 0.02 } })).index).toBe(1);
  }
});



function hintedSession(budget: number, lowKbps = 1200) {
  const recipe = session([38, 44], [1080, 720]).recipe;
  return MeasuredQualitySession.attach({ recipe: { ...recipe, renditions: recipe.renditions.map(point =>
    point.id === "low" ? { ...point, measured_kbps: lowKbps } : point) },
    levels: [{ uri: "stream_high.m3u8", height: 720, bitrate: 2400000 }, { uri: "stream_low.m3u8", height: 1080, bitrate: lowKbps * 1000 }],
    manifestUrl: master, origin: "https://player.test", startedAt: -100_000, initialBudgetKbps: budget })!;
}

it("starts at the best measured quality under a real-origin initial budget instead of preferring height", () => {
  expect(hintedSession(2600).initialLevel).toBe(0); //Better720 costs2400.
  expect(hintedSession(1500).initialLevel).toBe(1); //Cheaper1080 costs1200.
  for (const invalid of [0, -1, Number.NaN, Number.POSITIVE_INFINITY, 500]) {
    expect(hintedSession(invalid).initialLevel).toBe(1);
  }
});

it("requires normal downgrade proof from a hinted high initial point, despite fast delivery of a cheaper point", () => {
  const value = hintedSession(2600, 300);
  const sample = (now: number, id: string) => input(now, id, { throughputKbps: 2000,
    sample: { id, source: "blob:one", rate: 1, at: now, bytes: 200000, downloadSeconds: 0.02 } });
  expect(value.evaluate(sample(0, "a")).index).toBe(0);
  expect(value.evaluate(sample(100, "b")).index).toBe(0);
  expect(value.evaluate(sample(6100, "c"))).toMatchObject({ index: 1, kind: "switch" });
});

it("downshifts a starving stream on one substantial completed slow payload before a second stall", () => {
  const value = hintedSession(2600);
  const at = 7000;
  expect(value.evaluate(input(at, "first-slow", { throughputKbps: 1600, bufferedAhead: 0.5,
    sample: { id: "first-slow", source: "blob:one", rate: 1, at,
      bytes: 1_000_000, downloadSeconds: 5, mediaSeconds: 2 } })))
    .toMatchObject({ kind: "switch", index: 1, point: { id: "low", measured_kbps: 1200 } });
});

it.each([
  { bufferedAhead: 2.01 }, { bufferedAhead: Number.NaN }, { bufferedAhead: -1 },
  { bytes: 32767 }, { bytes: Number.POSITIVE_INFINITY }, { bytes: undefined },
  { downloadSeconds: 0.99 }, { downloadSeconds: Number.NaN },
  { mediaSeconds: 4.01 }, { mediaSeconds: 0 }, { mediaSeconds: undefined },
  { age: 1501 },
])("retains normal downgrade proof when starvation evidence is incomplete: %j", (patch) => {
  const value = hintedSession(2600);
  const { bufferedAhead = 0.5, age = 0, ...payload } = patch;
  expect(value.evaluate(input(7000 + age, "incomplete", { throughputKbps: 1600, bufferedAhead,
    sample: { id: "incomplete", source: "blob:one", rate: 1, at: 7000,
      bytes: 1_000_000, downloadSeconds: 5, mediaSeconds: 2, ...payload } })))
    .toMatchObject({ kind: "hold", index: 0 });
});

it("uses wall-clock buffer and delivery demand at a non-unit playback rate", () => {
  const value = hintedSession(2600);
  // Four media seconds are only1.33s of buffer at3x, and1.1s delivery
  // of two media seconds cannot keep up even though it is fast enough at1x.
  expect(value.evaluate(input(7000, "fast-playback", { rate: 3, throughputKbps: 4800, bufferedAhead: 4,
    sample: { id: "fast-playback", source: "blob:one", rate: 3, at: 7000,
      bytes: 660_000, downloadSeconds: 1.1, mediaSeconds: 2 } })))
    .toMatchObject({ kind: "switch", index: 1, budgetKbps: 1200 });
});

it("does not turn a starvation correction into an immediate low-high oscillation", () => {
  const value = hintedSession(2600);
  value.evaluate(input(7000, "slow", { throughputKbps: 1600, bufferedAhead: 0,
    sample: { id: "slow", source: "blob:one", rate: 1, at: 7000,
      bytes: 1_000_000, downloadSeconds: 5, mediaSeconds: 2 } }));
  expect(value.requestedLevel).toBe(1);
  value.evaluate(input(8000, "recovered-a"));
  expect(value.evaluate(input(14000, "recovered-b")).index).toBe(1);
  expect(value.evaluate(input(23000, "recovered-c"))).toMatchObject({ kind: "switch", index: 0 });
});

it("reports an unsustainable HD budget and chooses its real minimum cost without inventing a lower rung", () => {
  const value = hintedSession(2600);
  expect(value.evaluate(input(7000, "too-slow", { throughputKbps: 800, bufferedAhead: 0,
    sample: { id: "too-slow", source: "blob:one", rate: 1, at: 7000,
      bytes: 500_000, downloadSeconds: 5, mediaSeconds: 2 } })))
    .toMatchObject({ kind: "insufficient", point: { id: "low", height: 1080, measured_kbps: 1200 } });
});

it("uses the best affordable Pareto point rather than simply the smallest or highest-resolution rung", () => {
  const points = [
    { id: "expensive", height: 1080, measured_kbps: 2200, quality: 45 },
    { id: "dominated", height: 1080, measured_kbps: 1200, quality: 39 },
    { id: "cheapest", height: 720, measured_kbps: 400, quality: 30 },
    { id: "best", height: 720, measured_kbps: 1000, quality: 40 },
  ].map(point => ({ ...point, playlist: `stream_${point.id}.m3u8` }));
  const value = MeasuredQualitySession.attach({ recipe: { ...session().recipe, renditions: points },
    levels: points.map(point => ({ uri: point.playlist, height: point.height })), manifestUrl: master,
    origin: "https://player.test", startedAt: 0, initialBudgetKbps: 3000 })!;
  expect(value.initialLevel).toBe(0);
  expect(value.evaluate(input(7000, "constrained", { throughputKbps: 1600, bufferedAhead: 0.5,
    sample: { id: "constrained", source: "blob:one", rate: 1, at: 7000,
      bytes: 1_000_000, downloadSeconds: 5, mediaSeconds: 2 } })))
    .toMatchObject({ kind: "switch", index: 3, point: { id: "best", measured_kbps: 1000, quality: 40 } });
});

it("includes the exact starvation guard boundaries without requiring an extra stall", () => {
  const value = hintedSession(2600, 100);
  expect(value.evaluate(input(8500, "boundary", { throughputKbps: 32768 * 8 / 1000, bufferedAhead: 2,
    sample: { id: "boundary", source: "blob:one", rate: 1, at: 7000,
      bytes: 32768, downloadSeconds: 1, mediaSeconds: 0.8 } })))
    .toMatchObject({ kind: "switch", index: 1, point: { measured_kbps: 100 } });
});

it("honors an emergency delivery-cost ceiling without creating throughput proof", () => {
  const value = hintedSession(2600);
  expect(value.emergencyCeiling({ source: "blob:one", rate: 1, now: 7000, level: 1 }))
    .toMatchObject({ kind: "switch", index: 1, budgetKbps: null });
  expect(value.evaluate(input(8000, "old-fast", { sample: { id: "old-fast", source: "blob:one", rate: 1, at: 6000 } })).index).toBe(1);
  expect(value.evaluate(input(14000, "only-fast")).index).toBe(1);
  expect(value.emergencyCeiling({ source: "blob:one", rate: 1, now: 15000, level: 0 })).toBeNull();
  value.evaluate(input(16000, "another-fast"));
  expect(value.evaluate(input(23000, "recovered"))).toMatchObject({ kind: "switch", index: 0 });
});

it("uses a provisional delivery ceiling only to lower real cost while saving remaining bytes", () => {
  const value = hintedSession(2600);
  expect(value.supplyCeiling({ source: "blob:one", rate: 1, now: 7000, level: 0,
    ceilingKbps: 1400, remainingBytes: 1_000_000, mediaSeconds: 2 }))
    .toMatchObject({ kind: "switch", index: 1, point: { id: "low", height: 1080 }, budgetKbps: null });
  expect(value.evaluate(input(8000, "fast-a")).index).toBe(1);
  expect(value.evaluate(input(14000, "fast-b")).index).toBe(1);
  expect(value.evaluate(input(23000, "fast-c")).index).toBe(0);
});

it.each([
  { ceilingKbps: Number.NaN }, { ceilingKbps: -1 },
  { remainingBytes: 100_000 }, { remainingBytes: Number.POSITIVE_INFINITY },
  { mediaSeconds: 0 }, { mediaSeconds: Number.NaN }, { level: 1 },
])("keeps a load when a provisional switch lacks a substantial saving: %j", (patch) => {
  const value = hintedSession(2600);
  expect(value.supplyCeiling({ source: "blob:one", rate: 1, now: 7000, level: 0,
    ceilingKbps: 1400, remainingBytes: 1_000_000, mediaSeconds: 2, ...patch })).toBeNull();
  expect(value.requestedLevel).toBe(0);
});

it("uses the cheapest measured candidate when no HD budget is sustainable, without treating it as affordable proof", () => {
  const value = hintedSession(2600);
  expect(value.supplyCeiling({ source: "blob:one", rate: 1, now: 7000, level: 0,
    ceilingKbps: 0, remainingBytes: 1_000_000, mediaSeconds: 2 }))
    .toMatchObject({ index: 1, budgetKbps: null });
});

it("selects the best point satisfying both delivery budget and remaining-byte savings", () => {
  const points = [
    { id: "low", height: 1080, measured_kbps: 1000, quality: 30, playlist: "stream_low.m3u8" },
    { id: "medium", height: 720, measured_kbps: 1800, quality: 40, playlist: "stream_medium.m3u8" },
    { id: "high", height: 1080, measured_kbps: 3000, quality: 45, playlist: "stream_high.m3u8" },
  ];
  const value = MeasuredQualitySession.attach({ recipe: { ...session().recipe, renditions: points },
    levels: points.map(p => ({ uri: p.playlist, height: p.height, bitrate: p.measured_kbps * 1000 })), manifestUrl: master,
    origin: "https://player.test", startedAt: 0, initialBudgetKbps: 4000 })!;
  expect(value.supplyCeiling({ source: "blob:one", rate: 1, now: 7000, level: 2,
    ceilingKbps: 2000, remainingBytes: 500000, mediaSeconds: 2 }))
    .toMatchObject({ kind: "switch", index: 0, point: { measured_kbps: 1000, quality: 30 }, budgetKbps: null });
});

it("retains an almost-paid VBR request when the advertised replacement peak erases the projected saving", () => {
  const recipe = session([38, 44], [1080, 720]).recipe;
  const value = MeasuredQualitySession.attach({ recipe,
    levels: [{ uri: "stream_high.m3u8", height: 720, maxBitrate: 5_000_000 },
      { uri: "stream_low.m3u8", height: 1080, maxBitrate: 2_400_000 }],
    manifestUrl: master, origin: "https://player.test", startedAt: 0, initialBudgetKbps: 2600 })!;
  expect(value.supplyCeiling({ source: "blob:one", rate: 1, now: 7000, level: 0,
    ceilingKbps: 1400, remainingBytes: 500000, mediaSeconds: 2 })).toBeNull();
  expect(value.requestedLevel).toBe(0);
});

it("does not cancel a partial transfer without an advertised replacement byte bound", () => {
  const value = MeasuredQualitySession.attach({ recipe: session().recipe,
    levels: [{ uri: "stream_high.m3u8" }, { uri: "stream_low.m3u8" }], manifestUrl: master,
    origin: "https://player.test", startedAt: 0, initialBudgetKbps: 2600 })!;
  expect(value.supplyCeiling({ source: "blob:one", rate: 1, now: 7000, level: 0,
    ceilingKbps: 1400, remainingBytes: 1000000, mediaSeconds: 2 })).toBeNull();
});

function lowDefSession(initialBudgetKbps?: number) {
  const points = [
    { id: "hd-high", height: 1080, measured_kbps: 3000, quality: 50, playlist: "stream_hd-high.m3u8" },
    { id: "hd-low", height: 720, measured_kbps: 1500, quality: 42, playlist: "stream_hd-low.m3u8" },
    { id: "low", height: 360, measured_kbps: 300, quality: 30, playlist: "stream_low.m3u8" },
  ];
  return MeasuredQualitySession.attach({ recipe: { ...session().recipe, min_height: 360, renditions: points },
    levels: points.map(point => ({ uri: point.playlist, height: point.height, bitrate: point.measured_kbps * 1000 })),
    manifestUrl: master, origin: "https://player.test", startedAt: -100_000, initialBudgetKbps })!;
}
function fresh(at: number, id: string, throughputKbps: number, overrides: Partial<MeasuredQualityInput> = {}) {
  return input(at, id, { throughputKbps, bufferedAhead: 16,
    sample: { id, source: "blob:one", rate: 1, at }, ...overrides });
}

it("cold-starts in the cheapest HD rendition even when a v2 ladder includes360P", () => {
  expect(lowDefSession().requestedRendition).toMatchObject({ id: "hd-low", height: 720 });
  expect(lowDefSession(1600).requestedRendition).toMatchObject({ id: "hd-low", height: 720 });
  expect(lowDefSession(800).requestedRendition).toMatchObject({ id: "low", height: 360 });
});

it("never selects low-def while the measured budget covers the HD floor", () => {
  const value = lowDefSession(1600);
  expect(value.evaluate(fresh(7000, "a", 2400))).toMatchObject({ kind: "hold", index: 1 });
  expect(value.evaluate(fresh(13000, "b", 2400))).toMatchObject({ kind: "hold", index: 1 });
});

it("admits low-def after HD budget loss and restores HD after two proofs,8s wall and10s dwell", () => {
  const value = lowDefSession(1600);
  expect(value.evaluate(fresh(7000, "low-a", 500, { bufferedAhead: 1, stalls: 2 })))
    .toMatchObject({ kind: "switch", index: 2, point: { id: "low", height: 360 } });
  expect(value.evaluate(fresh(8000, "fast-a", 30_000))).toMatchObject({ kind: "hold", index: 2 });
  expect(value.evaluate(fresh(14000, "fast-b", 30_000))).toMatchObject({ kind: "hold", index: 2 });
  expect(value.evaluate(fresh(17500, "fast-c", 30_000)))
    .toMatchObject({ kind: "switch", index: 0, point: { id: "hd-high", height: 1080 } });
});

it("can retain a globally dominated encode when its smaller peak is the best eligible replacement", () => {
  const points = [
    { id: "spiky", height: 1080, measured_kbps: 1000, quality: 40, playlist: "stream_spiky.m3u8" },
    { id: "steady", height: 720, measured_kbps: 1200, quality: 39, playlist: "stream_steady.m3u8" },
    { id: "high", height: 1080, measured_kbps: 3000, quality: 45, playlist: "stream_high.m3u8" },
  ];
  const value = MeasuredQualitySession.attach({ recipe: { ...session().recipe, renditions: points },
    levels: points.map((p, i) => ({ uri: p.playlist, height: p.height, maxBitrate: [5000000, 1400000, 6000000][i] })),
    manifestUrl: master, origin: "https://player.test", startedAt: 0, initialBudgetKbps: 4000 })!;
  expect(value.supplyCeiling({ source: "blob:one", rate: 1, now: 7000, level: 2,
    ceilingKbps: 1600, remainingBytes: 600000, mediaSeconds: 2 }))
    .toMatchObject({ index: 1, point: { id: "steady", quality: 39 }, budgetKbps: null });
});

it("upgrades to the best consistently affordable point when throughput crosses the higher rung repeatedly", () => {
  const value = startupLadderSession(-100_000);
  value.evaluate(input(0, "high-a", { throughputKbps: 6000 }));
  value.evaluate(input(3000, "mid", { throughputKbps: 3400 }));
  expect(value.evaluate(input(6000, "high-b", { throughputKbps: 6000 })))
    .toMatchObject({ kind: "switch", point: { id: "mid" } });
});

it("drops earlier upgrade proof when real delivery can no longer carry the candidate", () => {
  const value = startupLadderSession(-100_000);
  value.evaluate(input(0, "high-a", { throughputKbps: 6000 }));
  value.evaluate(input(3000, "low", { throughputKbps: 1500 }));
  expect(value.evaluate(input(6000, "high-b", { throughputKbps: 6000 })))
    .toMatchObject({ kind: "hold", point: { id: "low" } });
});

it("downshifts before the second slow payload pattern drains the remaining buffer", () => {
  const value = hintedSession(2600);
  const slow = (now: number, id: string) => input(now, id, { throughputKbps: 1600, bufferedAhead: 5,
    sample: { id, source: "blob:one", rate: 1, at: now,
      bytes: 800_000, downloadSeconds: 4, mediaSeconds: 2 } });
  expect(value.evaluate(slow(0, "slow-a"))).toMatchObject({ kind: "hold", index: 0 });
  expect(value.evaluate(slow(4000, "slow-b"))).toMatchObject({ kind: "switch", index: 1 });
  expect(hintedSession(2600).evaluate(slow(4000, "slow-b"))).toMatchObject({ kind: "hold", index: 0 });
});

it("allows one startup step when the previous payload could not carry the top point", () => {
  const value = startupLadderSession();
  expect(value.evaluate(input(0, "slower", { throughputKbps: 1800 })))
    .toMatchObject({ kind: "hold", point: { id: "low" } });
  expect(value.evaluate(input(3000, "burst", { throughputKbps: 6000 })))
    .toMatchObject({ kind: "switch", point: { id: "mid" } });
});

it("recovers earlier when a healthy reservoir and four substantial payloads prove bandwidth recovery", () => {
  const value = lowDefSession(800);
  const sample = (at: number, id: string) => input(at, id, {
    throughputKbps: 9000, bufferedAhead: 20,
    sample: { id, source: "blob:one", rate: 1, at, bytes: 140_000, mediaSeconds: 2, downloadSeconds: 0.13 },
  });
  for (let index = 0; index < 3; index++) {
    expect(value.evaluate(sample(30_000 + index * 300, String(index))).kind).toBe("hold");
  }
  expect(value.evaluate(sample(30_900, "3")))
    .toMatchObject({ kind: "switch", point: { id: "hd-high" } });
});

it.each([8, 15.99])("keeps the ordinary proof requirement with only %s seconds of buffer", bufferedAhead => {
  const value = lowDefSession(800);
  for (let index = 0; index < 4; index++) {
    const at = 30_000 + index * 300;
    expect(value.evaluate(input(at, String(index), { throughputKbps: 9000, bufferedAhead,
      sample: { id: String(index), source: "blob:one", rate: 1, at,
        bytes: 140_000, mediaSeconds: 2, downloadSeconds: 0.13 } })).kind).toBe("hold");
  }
});
