import { describe, expect, it } from "vitest";
import { shouldPrefetchIdleRoutes } from "./prefetch";

describe("shouldPrefetchIdleRoutes", () => {
  it("prefetches when the connection hint is missing", () => {
    expect(shouldPrefetchIdleRoutes(undefined)).toBe(true);
  });

  it("skips prefetching in data-saver mode and on 2G/3G networks", () => {
    expect(shouldPrefetchIdleRoutes({ saveData: true })).toBe(false);
    expect(shouldPrefetchIdleRoutes({ effectiveType: "2g" })).toBe(false);
    expect(shouldPrefetchIdleRoutes({ effectiveType: "slow-2g" })).toBe(false);
    expect(shouldPrefetchIdleRoutes({ effectiveType: "3g" })).toBe(false);
  });

  it("prefetches on fast connections", () => {
    expect(shouldPrefetchIdleRoutes({ saveData: false, effectiveType: "4g" })).toBe(true);
    expect(shouldPrefetchIdleRoutes({ effectiveType: "4g" })).toBe(true);
  });
});
