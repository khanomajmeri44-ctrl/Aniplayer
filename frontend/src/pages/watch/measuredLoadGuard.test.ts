import { expect, it } from "vitest";
import { MeasuredLoadGuard, type LoadContext } from "./measuredLoadGuard";

const context = (now = 200): LoadContext => ({ source: "blob:one", rate: 1, now, timeOrigin: 0 });
function request(level = 1) {
  const stats = { loaded: 1024, aborted: false, loading: { start: 110, first: 120, end: 0 } };
  return { frag: { sn: 1, level, type: "main", duration: 2 }, part: null, stats };
}

it("accepts only the current main request and fences duplicate/old abort events", () => {
  const guard = new MeasuredLoadGuard(100), first = request();
  guard.loading(first, context());
  expect(guard.emergency({ ...first, stats: { ...first.stats } }, context())).toBe(false);
  expect(guard.emergency(first, context())).toBe(true);
  expect(guard.pending(context())).toBe(true);
  expect(guard.emergency(first, context())).toBe(false);
  const second = request(); second.stats.loading.start = 210;
  guard.loading(second, context(220));
  expect(guard.complete(first, context(230))).toBe(false);
  second.stats.loading.end = 240;
  expect(guard.complete(second, context(250))).toBe(true);
  expect(guard.pending(context(250))).toBe(false);
});

it("drops old requests after seek/source changes and ignores audio/init requests", () => {
  for (const type of ["audio", "subtitle", "initSegment"]) {
    const guard = new MeasuredLoadGuard(100), value = request(); value.frag.type = type;
    guard.loading(value, context());
    expect(guard.emergency(value, context())).toBe(false);
  }
  const guard = new MeasuredLoadGuard(100), value = request();
  guard.loading(value, context()); guard.reset(210);
  expect(guard.emergency(value, context(220))).toBe(false);
  guard.loading(value, context(220)); //The old load clock predates the seek epoch.
  expect(guard.emergency(value, context(230))).toBe(false);
  value.stats.loading.start = 240;
  guard.loading(value, context(250));
  expect(guard.emergency(value, { ...context(260), source: "blob:two" })).toBe(false);
});

it("binds a part to its exact stats and honors a current native decision after a rate change", () => {
  const guard = new MeasuredLoadGuard(100), value = { ...request(), part: { index: 0, duration: 0.5 } };
  guard.loading(value, context());
  expect(guard.emergency({ ...value, part: { ...value.part } }, context())).toBe(false);
  expect(guard.emergency(value, { ...context(), rate: 2 })).toBe(true);
});

it("waits for successful replacement completion instead of clearing on a partial/aborted transfer", () => {
  const guard = new MeasuredLoadGuard(100), value = request();
  guard.loading(value, context()); expect(guard.emergency(value, context())).toBe(true);
  const replacement = request(); replacement.stats.loading.start = 210;
  guard.loading(replacement, context(220));
  expect(guard.complete(replacement, context(230))).toBe(false);
  replacement.stats.loading.end = 240; replacement.stats.aborted = true;
  expect(guard.complete(replacement, context(250))).toBe(false);
  expect(guard.pending(context(250))).toBe(true);
});

it("uses the loader's current public stats after a deferred encrypted load starts", () => {
  const guard = new MeasuredLoadGuard(100), first = request();
  first.stats.loading.start = 0;
  const frag = { ...first.frag, stats: first.stats };
  guard.loading({ ...first, frag }, context());
  const current = { ...request().stats, loading: { start: 210, first: 220, end: 0 } };
  frag.stats = current; //hls.js assigns loader.stats after the key promise resolves.
  expect(guard.emergency({ frag, stats: first.stats }, context(230))).toBe(false);
  expect(guard.emergency({ frag, stats: current }, context(230))).toBe(true);
});

it.each([Number.NaN, Number.POSITIVE_INFINITY, 0, -1])("does not clear an emergency on invalid replacement bytes %s", (loaded) => {
  const guard = new MeasuredLoadGuard(100), first = request();
  guard.loading(first, context()); guard.emergency(first, context());
  const second = request(); second.stats.loading = { start: 210, first: 220, end: 230 }; second.stats.loaded = loaded;
  guard.loading(second, context(240));
  expect(guard.complete(second, context(240))).toBe(false);
  expect(guard.pending(context(240))).toBe(true);
});

it.each([
  { source: "" }, { rate: 0 }, { rate: Number.NaN }, { timeOrigin: -1 },
  { timeOrigin: Number.POSITIVE_INFINITY }, { now: 99 }, { now: Number.NaN },
])("rejects invalid load contexts %j", (patch) => {
  const guard = new MeasuredLoadGuard(100), value = request();
  guard.loading(value, context());
  expect(guard.emergency(value, { ...context(), ...patch })).toBe(false);
  expect(guard.emergency(value, context())).toBe(true);
});

it("rejects future clocks, pre-seek retries and completed late aborts", () => {
  const guard = new MeasuredLoadGuard(100), value = request();
  value.stats.loading.start = 206;
  guard.loading(value, context());
  expect(guard.emergency(value, context())).toBe(false);
  value.stats.loading = { start: 210, first: 220, end: 230 };
  guard.loading(value, context(240));
  expect(guard.complete(value, context(240))).toBe(true);
  expect(guard.emergency(value, context(240))).toBe(false);
  guard.reset(250);
  expect(guard.emergency(value, context(260))).toBe(false);
});

it("exposes only the current unfinished main payload with known remaining size", () => {
  const guard = new MeasuredLoadGuard(100), value = { ...request(), stats: { ...request().stats, total: 5000 } };
  guard.loading(value, context());
  expect(guard.inflight(context())).toMatchObject({ token: value.stats, level: 1, loaded: 1024, total: 5000, firstAt: 120, mediaSeconds: 2 });
  value.stats.loading.end = 190;
  expect(guard.inflight(context())).toBeNull();
  value.stats.loading.end = 0; value.stats.aborted = true;
  expect(guard.inflight(context())).toBeNull();
});

it.each([0, 100, 1024, Number.NaN, Number.POSITIVE_INFINITY])("ignores unknown, complete or invalid remaining size %s", (total) => {
  const guard = new MeasuredLoadGuard(100), value = { ...request(), stats: { ...request().stats, total } };
  guard.loading(value, context()); expect(guard.inflight(context())).toBeNull();
});

it("does not expose a previous position's in-flight proof", () => {
  const guard = new MeasuredLoadGuard(100), value = { ...request(), stats: { ...request().stats, total: 5000 } };
  guard.loading(value, context()); guard.reset(210);
  expect(guard.inflight(context(220))).toBeNull();
});

it("checks the request start rather than its late completion against the current evidence epoch", () => {
  const guard = new MeasuredLoadGuard(100), value = request(); value.stats.loading.end = 230;
  expect(guard.acceptsProofStart(value, context(240))).toBe(true);
  guard.reset(210);
  expect(guard.acceptsProofStart(value, context(240))).toBe(false);
  value.stats.loading = { start: 220, first: 225, end: 230 };
  expect(guard.acceptsProofStart(value, context(240))).toBe(true);
  expect(guard.acceptsProofStart(value, { ...context(250), source: "blob:two" })).toBe(false);
  value.stats.loading = { start: 260, first: 270, end: 280 };
  expect(guard.acceptsProofStart(value, { ...context(290), source: "blob:two" })).toBe(true);
});
