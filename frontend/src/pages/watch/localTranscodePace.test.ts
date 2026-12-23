import { describe, expect, it } from "vitest";
import { LocalTranscodePace, shouldLoadSoftwareCodec } from "./localTranscodePace";

describe("local transcode pacing", () => {
  it("keeps converting on a single slow fragment or with enough forward buffer", () => {
    const pace = new LocalTranscodePace();
    expect(pace.observe(4, 5, 3, 1)).toBe(false);
    expect(pace.observe(4, 5, 9, 1)).toBe(false);
    expect(pace.observe(4, 5, 3, 1)).toBe(true);
  });

  it("uses the selected playback speed and forgets a recovered slowdown", () => {
    const pace = new LocalTranscodePace();
    expect(pace.observe(4, 3, 3, 2)).toBe(false);
    expect(pace.observe(4, 1, 3, 2)).toBe(false);
    expect(pace.observe(4, 3, 3, 2)).toBe(false);
    expect(pace.observe(4, 3, 3, 2)).toBe(true);
  });

  it("avoids a cold software download on very constrained connections", () => {
    expect(shouldLoadSoftwareCodec(false, { effectiveType: "2g" })).toBe(false);
    expect(shouldLoadSoftwareCodec(true, { saveData: true })).toBe(true);
    expect(shouldLoadSoftwareCodec(false, undefined)).toBe(true);
  });
});
