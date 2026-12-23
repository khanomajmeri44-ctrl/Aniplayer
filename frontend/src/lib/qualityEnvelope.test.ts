import { describe, expect, it } from "vitest";
import { bindMeasuredLevels, chooseMeasuredRendition, measuredFrontier, parseMeasuredRecipe } from "./qualityEnvelope";

const point = (id: string, height: number, rate: number, quality: number) =>
  ({ id, height, measured_kbps: rate, quality, playlist: `stream_${id}.m3u8` });
function recipe(renditions = [point("hd", 720, 1200, 40), point("full", 1080, 2400, 44)]) {
  return { status: "measured", recipe_id: "f".repeat(64), metric: "xpsnr-luma-7.1.5",
    comparison: "sampled-content", render_basis: "source", budget_basis: "delivered-kbps",
    source_height: 1080, coverage: [[0, 3], [300, 3], [600, 3]], renditions };
}
const master = `https://player.test/api/transcode/hls/${"a".repeat(64)}/index.m3u8`;

describe("measured discrete quality envelope", () => {
  it("chooses opposite resolutions for opposite measured content ordering", () => {
    const first = parseMeasuredRecipe(recipe([point("hd", 720, 1500, 44), point("full", 1080, 2200, 40)]))!;
    const second = parseMeasuredRecipe(recipe([point("hd", 720, 1500, 38), point("full", 1080, 2200, 43)]))!;
    expect(chooseMeasuredRendition(first, 2500)?.id).toBe("hd");
    expect(chooseMeasuredRendition(second, 2500)?.id).toBe("full");
  });

  it("retains an actual budget-optimal point below a convex-hull guide", () => {
    const value = parseMeasuredRecipe(recipe([point("a", 720, 1000, 30), point("b", 720, 1800, 31), point("c", 1080, 2000, 40)]))!;
    expect(measuredFrontier(value.renditions).map(p => p.id)).toEqual(["a", "b", "c"]);
    expect(chooseMeasuredRendition(value, 1800)?.id).toBe("b");
  });

  it("uses complete delivered rates and keeps same-height versions distinct", () => {
    const value = parseMeasuredRecipe(recipe([point("low", 720, 1400, 36), point("better", 720, 2100, 41)]))!;
    expect(chooseMeasuredRendition(value, 2099)?.id).toBe("low");
    expect(chooseMeasuredRendition(value, 2100)?.id).toBe("better");
    expect(chooseMeasuredRendition(value, 1399)).toBeNull();
  });

  it("breaks equal measured ties deterministically without preferring height", () => {
    for (const heights of [[720, 1080], [1080, 720]]) {
      const rows = [point("z", heights[0], 1400, 40), point("a", heights[1], 1400, 40)];
      expect(chooseMeasuredRendition(parseMeasuredRecipe(recipe(rows))!, 1400)?.id).toBe("a");
      expect(chooseMeasuredRendition(parseMeasuredRecipe(recipe([...rows].reverse()))!, 1400)?.id).toBe("a");
    }
  });

  it.each([0, -1, Number.NaN, Number.POSITIVE_INFINITY])("rejects unavailable or invalid budget %s", budget => {
    expect(chooseMeasuredRendition(parseMeasuredRecipe(recipe())!, budget)).toBeNull();
  });

  it("copies the validated recipe so late payload mutation cannot change selection", () => {
    const raw = recipe(), parsed = parseMeasuredRecipe(raw)!;
    raw.renditions[0].quality = 900;
    raw.coverage[0][1] = 800;
    expect(parsed.renditions[0].quality).toBe(40);
    expect(parsed.coverage[0]).toEqual([0, 3]);
  });
});

describe("measured recipe boundaries", () => {
  it.each([
    { status: "unmeasured" }, { recipe_id: "old" }, { metric: "vmaf" },
    { comparison: "whole-title" }, { render_basis: "burn" }, { budget_basis: "video-kbps" },
    { source_height: 0 }, { source_height: Number.NaN }, { coverage: [] },
    { coverage: [[0, 3], [2, 3]] }, { coverage: [[0, -1]] },
    { renditions: [] }, { renditions: [point("bad", 360, 1000, 40)] },
    { renditions: [point("bad", 2160, 1000, 40)] },
    { renditions: [point("bad", 720, 0, 40)] },
    { renditions: [point("bad", 720, 1000, Number.POSITIVE_INFINITY)] },
    { renditions: [point("same", 720, 1000, 40), point("same", 1080, 2000, 44)] },
    { renditions: [{ ...point("bad", 720, 1000, 40), playlist: "../stream_bad.m3u8" }] },
    { renditions: [{ ...point("bad", 720, 1000, 40), metric: "ssim" }] },
  ])("rejects incomparable, stale or malformed measurements: %j", overrides => {
    expect(parseMeasuredRecipe({ ...recipe(), ...overrides })).toBeNull();
  });

  it("accepts a v2 low-resolution minimum without accepting below it", () => {
    const low = { ...recipe([point("sd", 360, 600, 38), point("hd", 720, 1200, 40)]),
      min_height: 360, ladder_version: 2 };
    expect(parseMeasuredRecipe(low, 1080)!.renditions.map(row => row.id)).toEqual(["sd", "hd"]);
    expect(parseMeasuredRecipe({ ...low, renditions: [point("bad", 300, 500, 30)] })).toBeNull();
  });

  it("binds source height when known and never upscales low native sources", () => {
    expect(parseMeasuredRecipe(recipe(), 720)).toBeNull();
    const low = { ...recipe([point("native", 360, 600, 41)]), source_height: 360 };
    expect(chooseMeasuredRendition(parseMeasuredRecipe(low, 360)!, 1000)?.height).toBe(360);
    expect(parseMeasuredRecipe({ ...low, renditions: [point("upscaled", 720, 1000, 44)] })).toBeNull();
  });

  it("requires numeric measurements rather than coerced strings", () => {
    expect(parseMeasuredRecipe({ ...recipe(), renditions: [{ ...point("bad", 720, 1000, 40), measured_kbps: "1000" }] })).toBeNull();
  });
});

describe("actual HLS variant identity", () => {
  it("maps reordered actual playlist URLs rather than height or array position", () => {
    const value = parseMeasuredRecipe(recipe())!;
    const bound = bindMeasuredLevels(value, [
      { height: 1080, uri: new URL("stream_full.m3u8", master).href },
      { height: 720, url: [new URL("stream_hd.m3u8", master).href] },
    ], master, "https://player.test")!;
    expect(bound.get(0)?.id).toBe("full");
    expect(bound.get(1)?.id).toBe("hd");
  });

  it("keeps same-resolution versions associated with their own rate", () => {
    const value = parseMeasuredRecipe(recipe([point("one", 720, 1200, 39), point("two", 720, 2000, 42)]))!;
    const bound = bindMeasuredLevels(value, [{ uri: "stream_two.m3u8" }, { uri: "stream_one.m3u8" }], master, "https://player.test")!;
    expect(bound.get(0)?.measured_kbps).toBe(2000);
    expect(bound.get(1)?.measured_kbps).toBe(1200);
  });

  it.each([
    [{ uri: "stream_hd.m3u8" }],
    [{ uri: "stream_hd.m3u8" }, { uri: "stream_hd.m3u8" }],
    [{ uri: "stream_hd.m3u8" }, { uri: "https://other.test/stream_full.m3u8" }],
    [{ uri: "stream_hd.m3u8" }, { uri: "../wrong/stream_full.m3u8" }],
    [{ uri: "stream_hd.m3u8" }, { uri: "stream_unknown.m3u8" }],
    [{ uri: "stream_hd.m3u8", height: 1080 }, { uri: "stream_full.m3u8" }],
  ].map(levels => ({ levels })))("rejects incomplete, foreign, mismatched or unmeasured level sets: %j", ({ levels }) => {
    expect(bindMeasuredLevels(parseMeasuredRecipe(recipe())!, levels, master, "https://player.test")).toBeNull();
  });
});

describe("generation-bound HLS playlists", () => {
  const generation = "a103".repeat(8);
  const query = "?generation=" + generation;
  const value = parseMeasuredRecipe(recipe())!;
  const origin = "https://player.test";
  const full = "stream_full.m3u8" + query;

  it.each([master, new URL(master).pathname])("binds only the master's generation for %s", url => {
    const bound = bindMeasuredLevels(value, [
      { uri: full, url: [new URL(full, master).href] },
      { url: new URL("stream_hd.m3u8" + query, master).href },
    ], url + query + "&client=web", origin);
    expect(bound?.get(0)?.id).toBe("full");
    expect(bound?.get(1)?.id).toBe("hd");
  });

  it.each([
    "", "?generation=", "?generation=" + "b".repeat(32), query + "&generation=" + generation,
    query + "&extra=1", query + "#other",
  ])("rejects missing, stale or ambiguous level versions %s", suffix => {
    expect(bindMeasuredLevels(value, [{ uri: full }, { uri: "stream_hd.m3u8" + suffix }],
      master + query, origin)).toBeNull();
  });

  it.each(["", "0".repeat(31), "a".repeat(33), "G".repeat(32), generation + "&generation=" + generation])(
    "fails closed even when the unversioned levels match a malformed master %s", version => {
      expect(bindMeasuredLevels(value, [{ uri: "stream_full.m3u8" }, { uri: "stream_hd.m3u8" }],
        master + "?generation=" + version, origin)).toBeNull();
    });

  it("rejects disagreement among a level's alternate URLs and versioned variants under a legacy master", () => {
    const variants = [{ uri: full }, { uri: "stream_hd.m3u8" + query }];
    expect(bindMeasuredLevels(value, variants, master, origin)).toBeNull();
    expect(bindMeasuredLevels(value, [{ uri: full, url: ["stream_full.m3u8"] }, variants[1]],
      master + query, origin)).toBeNull();
  });
});
