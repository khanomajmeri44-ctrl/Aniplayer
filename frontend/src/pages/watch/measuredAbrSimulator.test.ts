import { expect, it } from "vitest";
import { simulateAbr, type SimRendition } from "./measuredAbrSimulator";

const renditions: SimRendition[] = [
  { id: "1m", kbps: 1000, quality: 30 },
  { id: "2m", kbps: 2000, quality: 40 },
  { id: "4m", kbps: 4000, quality: 50 },
];
const highestAffordable = (factor = 0.75) => (state: { throughputKbps: number | null; lastLevel: number }) => {
  const budget = (state.throughputKbps ?? 8000) * factor;
  let index = -1;
  for (let row = 0; row < renditions.length; row += 1) {
    if (renditions[row].kbps <= budget) index = row;
  }
  return index < 0 ? 0 : index;
};

it("simulates a constant network without reusing an observed buffer curve", () => {
  const result = simulateAbr({ renditions, segments: 10, segmentSeconds: 2,
    network: [{ atMs: 0, kbps: 16_000 }], decide: () => 2,
    startBufferSeconds: 2, maxBufferSeconds: 30 });
  expect(result.segments).toBe(10);
  expect(result.stallSeconds).toBe(0);
  expect(result.switches).toBe(0);
  expect(result.meanQuality).toBe(50);
  expect(result.firstLevelBufferedMs["4m"]).toBeGreaterThan(0);
  expect(result.finishTimeMs).toBeLessThan(20_000);
});

it("steps down quality when the simulated link drops", () => {
  const result = simulateAbr({ renditions, segments: 12, segmentSeconds: 2,
    network: [{ atMs: 0, kbps: 16_000 }, { atMs: 3000, kbps: 2200 }],
    decide: state => highestAffordable()({ throughputKbps: state.throughputKbps, lastLevel: state.lastLevel }),
    startBufferSeconds: 4, maxBufferSeconds: 30 });
  expect(result.switches).toBeGreaterThan(0);
  expect(result.meanQuality).toBeLessThan(50);
  expect(result.records.some(record => record.level < 2)).toBe(true);
});

it("honors the forward buffer cap before requesting again", () => {
  const result = simulateAbr({ renditions: [renditions[0]], segments: 3, segmentSeconds: 2,
    network: [{ atMs: 0, kbps: 16_000 }], decide: () => 0,
    startBufferSeconds: 60, maxBufferSeconds: 24 });
  expect(result.segments).toBe(3);
  expect(result.records[0].bufferedAtMs).toBeGreaterThanOrEqual(36_000);
});

it("shows the bounded prefetch reducing the low-quality queue before the target plays", () => {
  const low = { id: "low", kbps: 1000, quality: 30 };
  const high = { id: "high", kbps: 4000, quality: 50 };
  const run = (maxBufferSeconds: number) => simulateAbr({ renditions: [low, high], segments: 40,
    segmentSeconds: 2, network: [{ atMs: 0, kbps: 16_000 }],
    decide: state => state.segmentIndex < 30 ? 0 : 1,
    startBufferSeconds: 0, maxBufferSeconds });
  const bounded = run(24);
  const large = run(60);
  // Playback reaches segment30 at the same media offset in both runs, but the
  // bounded prefetch keeps the low-quality queue shorter before buffering it.
  expect(bounded.bufferEndSeconds).toBeLessThanOrEqual(24 + 2);
  expect(large.bufferEndSeconds).toBeGreaterThan(24);
  expect(bounded.firstLevelBufferedMs.high).toBeGreaterThan(large.firstLevelBufferedMs.high);
});

it("integrates a bandwidth drop that happens in the middle of one fragment download", () => {
  const result = simulateAbr({ renditions: [{ id: "8m", kbps: 8000, quality: 50, fragmentBytes: [3_000_000] }],
    segments: 1, segmentSeconds: 2, network: [{ atMs: 0, kbps: 16_000 }, { atMs: 1000, kbps: 1000 }],
    decide: () => 0, startBufferSeconds: 10, maxBufferSeconds: 30 });
  // 2 MB complete in the first second; the remaining1 MB needs another8s.
  expect(result.finishTimeMs).toBeGreaterThanOrEqual(8900);
  expect(result.finishTimeMs).toBeLessThan(9500);
});

it("waits for EVENT fragment availability before requesting", () => {
  const result = simulateAbr({ renditions: [renditions[1]], segments: 2, segmentSeconds: 2,
    network: [{ atMs: 0, kbps: 16_000 }], decide: () => 0,
    startBufferSeconds: 0, maxBufferSeconds: 30, availabilityMs: index => index === 0 ? 5000 : 0 });
  expect(result.stallSeconds).toBeGreaterThanOrEqual(4.9);
  expect(result.records[0].bufferedAtMs).toBeGreaterThanOrEqual(5000);
});

it("records playedAtMs on the real playback clock across a rebuffer stall", () => {
  const result = simulateAbr({ renditions: [renditions[0]], segments: 2, segmentSeconds: 2,
    network: [{ atMs: 0, kbps: 1000 }], decide: () => 0,
    startBufferSeconds: 0, maxBufferSeconds: 30 });
  expect(result.stallSeconds).toBeGreaterThanOrEqual(1.9);
  expect(result.records[0].playedAtMs).toBeCloseTo(2000, -2);
  expect(result.records[1].playedAtMs).toBeCloseTo(4000, -2);
});

it("uses explicit fragment bytes instead of a constant bitrate assumption", () => {
  const result = simulateAbr({ renditions: [{ ...renditions[2], fragmentBytes: [4_000_000] }],
    segments: 1, segmentSeconds: 2, network: [{ atMs: 0, kbps: 8000 }], decide: () => 0,
    startBufferSeconds: 10, maxBufferSeconds: 30 });
  expect(result.finishTimeMs).toBeCloseTo(4000, -2);
  expect(result.records[0].bufferedAtMs).toBeGreaterThanOrEqual(4000);
});
