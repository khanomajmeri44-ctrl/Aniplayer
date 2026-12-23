import { expect, it } from "vitest";
import { MeasuredSupplyPressure } from "./measuredSupplyPressure";
import type { InflightMediaLoad } from "./measuredLoadGuard";

const token = {};
function observation(now: number, loaded: number, patch: Partial<InflightMediaLoad> = {}) {
  return { load: { token, data: {}, level: 1, loaded, total: 2_000_000, mediaSeconds: 2, firstAt: 1000, ...patch },
    source: "blob:one", rate: 1, now, ahead: 1 };
}
function warmed() {
  const value = new MeasuredSupplyPressure();
  value.observe(observation(4000, 64_000));
  expect(value.observe(observation(5500, 80_000))).toBeNull();
  return value;
}

it("requires sustained unfinished-payload risk and returns only a provisional cost ceiling", () => {
  const value = warmed();
  //16,000 new bytes in1.5s =85.333kbps; 75% safety cap is64kbps.
  expect(value.observe(observation(7000, 96_000))).toBe(64);
});

it("does not repeatedly cancel loads during a15s recovery interval", () => {
  const value = warmed(); expect(value.observe(observation(7000, 96_000))).toBe(64);
  value.committed(7000); value.reset();
  for (let now = 8500; now < 22000; now += 1500) expect(value.observe(observation(now, 100_000 + now))).toBeNull();
  expect(value.observe(observation(22000, 122_000))).toBeNull();
  expect(value.observe(observation(23500, 123_500))).toBe(6);
});

it.each([
  { label: "source", mutate: (o: ReturnType<typeof observation>) => { o.source = "blob:two"; } },
  { label: "rate", mutate: (o: ReturnType<typeof observation>) => { o.rate = 2; } },
  { label: "loader", mutate: (o: ReturnType<typeof observation>) => { o.load.token = {}; } },
  { label: "byte regression", mutate: (o: ReturnType<typeof observation>) => { o.load.loaded = 30_000; } },
  { label: "long observation gap", mutate: (o: ReturnType<typeof observation>) => { o.now = 11000; } },
  { label: "backward time", mutate: (o: ReturnType<typeof observation>) => { o.now = 5000; } },
])("requires new evidence after $label", ({ mutate }) => {
  const value = warmed(), next = observation(7000, 96_000); mutate(next);
  expect(value.observe(next)).toBeNull();
});

it.each([
  { label: "buffer reserve", patch: { ahead: 1000 } },
  { label: "invalid buffer", patch: { ahead: Number.NaN } },
  { label: "negative buffer", patch: { ahead: -1 } },
  { label: "invalid rate", patch: { rate: 0 } },
  { label: "first byte only", patch: { load: { ...observation(7000, 1024).load } } },
  { label: "almost complete", patch: { load: { ...observation(7000, 1_990_000).load } } },
  { label: "no active request", patch: { load: null } },
])("does not propose a new ceiling for $label", ({ patch }) => {
  const value = warmed();
  expect(value.observe({ ...observation(7000, 96_000), ...patch })).toBeNull();
});

it("checks wall-clock demand at the actual playback rate", () => {
  const value = new MeasuredSupplyPressure();
  for (const [now, bytes] of [[4000, 640_000], [5500, 800_000]]) {
    expect(value.observe({ ...observation(now, bytes), rate: 2, ahead: 12 })).toBeNull();
  }
  expect(value.observe({ ...observation(7000, 960_000), rate: 2, ahead: 12 })).toBe(320);
});

it("lets fast progress erase earlier pressure instead of acting on an old slow interval", () => {
  const value = warmed();
  expect(value.observe({ ...observation(7000, 1_000_000), ahead: 30 })).toBeNull();
  expect(value.observe(observation(8500, 1_010_000))).toBeNull();
});
