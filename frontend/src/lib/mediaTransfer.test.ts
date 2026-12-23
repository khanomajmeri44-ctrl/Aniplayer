import { describe, expect, it } from "vitest";
import { fragmentTransfer, MediaResourceLog } from "./mediaTransfer";

const resource = { name: "https://media.example/seg.ts", startTime: 100, responseStart: 4100, responseEnd: 4300, transferSize: 1_000_300, encodedBodySize: 1_000_000 };
const data = { frag: { sn: 2, level: 0, cc: 0, duration: 2, type: "main", url: resource.name }, stats: {
  loaded: 1_000_000, loading: { start: 100, first: 4100, end: 4300 },
} };

describe("actual media payload transfer", () => {
  it("separates four seconds of server wait from 200ms of actual transfer", () => {
    const sample = fragmentTransfer(data, resource, { source: "source-A", rate: 1, at: 15000, timeOrigin: 10000 });
    expect(sample).toMatchObject({ bytes: 1_000_000, downloadSeconds: 0.2, waitSeconds: 4, mediaSeconds: 2 });
    expect(sample?.source).toBe("source-A");
  });
  it("requires proof of a completed uncached current request", () => {
    const context = { source: "A", rate: 1, at: 15000, timeOrigin: 10000 };
    expect(fragmentTransfer(data, undefined, context)).toBeNull();
    expect(fragmentTransfer(data, { ...resource, transferSize: 0 }, context)).toBeNull();
    expect(fragmentTransfer(data, { ...resource, transferSize: 300 }, context)).toBeNull();
    expect(fragmentTransfer(data, { ...resource, responseStatus: 304 }, context)).toBeNull();
    expect(fragmentTransfer(data, { ...resource, startTime: 4000 }, context)).toBeNull();
    expect(fragmentTransfer({ ...data, stats: { ...data.stats, aborted: true } }, resource, context)).toBeNull();
  });
  it("does not turn init/audio, incomplete counters or impossible clocks into capacity", () => {
    for (const change of [{ sn: "initSegment" }, { type: "audio" }, { duration: 0 }]) {
      expect(fragmentTransfer({ ...data, frag: { ...data.frag, ...change } }, resource, { source: "A", rate: 1, at: 15000, timeOrigin: 10000 })).toBeNull();
    }
    expect(fragmentTransfer({ ...data, stats: { ...data.stats, loaded: 0 } }, resource, { source: "A", rate: 1, at: 15000, timeOrigin: 10000 })).toBeNull();
    expect(fragmentTransfer({ ...data, stats: { ...data.stats, loading: { start: 100, first: 4400, end: 4300 } } }, resource, { source: "A", rate: 1, at: 15000, timeOrigin: 10000 })).toBeNull();
  });
  it("uses network completion, not a delayed HLS callback, for speed and freshness", () => {
    const delayed = { ...data, stats: { ...data.stats, loading: { start: 100, first: 4100, end: 24300 } } };
    const sample = fragmentTransfer(delayed, resource, { source: "A", rate: 1, at: 35000, timeOrigin: 10000 });
    expect(sample).toMatchObject({ downloadSeconds: 0.2, waitSeconds: 4, at: 14300 });
  });
  it("rejects missing, redacted, reversed and future network clocks", () => {
    for (const clocks of [{ responseStart: 0 }, { responseEnd: undefined }, { responseEnd: 4000 }, { responseEnd: 6000 }]) {
      expect(fragmentTransfer(data, { ...resource, ...clocks }, { source: "A", rate: 1, at: 15000, timeOrigin: 10000 })).toBeNull();
    }
  });
  it("tolerates fractional epoch rounding without publishing a future sample", () => {
    expect(fragmentTransfer(data, resource, { source: "A", rate: 1, at: 15000, timeOrigin: 10700.6 })?.at).toBe(15000);
    expect(fragmentTransfer(data, resource, { source: "A", rate: 1, at: 15000, timeOrigin: 10706 })).toBeNull();
  });
  it("keeps bounded recent resource evidence and matches the actual load attempt", () => {
    const log = new MediaResourceLog(2);
    log.add([resource, { ...resource, name: "other.ts", startTime: 200 }, { ...resource, name: "new.ts", startTime: 300 }]);
    expect(log.find(resource.name, 100)).toBeUndefined();
    expect(log.find("other.ts", 200)?.startTime).toBe(200);
    expect(log.find("other.ts", 5000)).toBeUndefined();
    log.clear();
    expect(log.find("new.ts", 300)).toBeUndefined();
  });
});

it("keeps newer observer evidence when a full global resource buffer replays an old URL", () => {
  const log = new MediaResourceLog(2);
  const current = { ...resource, startTime: 20000, responseStart: 20100, responseEnd: 25000 };
  log.add([current]); //Observer still receives entries after the browser's global250-entry buffer fills.
  log.add([resource]); //getEntriesByName keeps returning the first load of this URL.
  expect(log.find(resource.name, 20000)).toEqual(current);
  expect(log.find(resource.name, 100)).toBeUndefined();
  log.add([{ ...resource, name: "next.ts", startTime: 26000 }]);
  expect(log.find(resource.name, 20000)).toEqual(current);
});
