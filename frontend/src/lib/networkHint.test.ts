import { afterEach, describe, expect, it, vi } from "vitest";
import { clearNetworkHint, constrainedStartupProfile, readNetworkHint, saveNetworkHint, startupProfile } from "./networkHint";

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });
describe("起播网络提示", () => {
  it("不降级足够快的直传，不改变未知源；受限链路选择可承受档位", () => {
    expect(constrainedStartupProfile(100_000_000, 100, 1080, 20_000)).toBeNull();
    expect(constrainedStartupProfile(100_000_000, 0, 1080, 800)).toBeNull();
    expect(constrainedStartupProfile(100_000_000, 100, 1080, 800)).toBe("p720");
    expect(constrainedStartupProfile(100_000_000, 100, 1080, 3_000)).toBe("p720");
  });
  it("缓存过期或网络变化后不沿用旧吞吐", () => {
    const values = new Map<string, string>();
    vi.stubGlobal("localStorage", { getItem: (k: string) => values.get(k) ?? null, setItem: (k: string, v: string) => values.set(k, v), removeItem: (k: string) => values.delete(k) });
    const connection = { effectiveType: "4g", downlink: 10 };
    vi.stubGlobal("navigator", { connection });
    vi.useFakeTimers(); vi.setSystemTime(1_700_000_000_000);
    saveNetworkHint(800);
    expect(readNetworkHint()).toBe(800);
    vi.advanceTimersByTime(15 * 60_000);
    expect(readNetworkHint()).toBeNull();
    saveNetworkHint(800); connection.downlink = 5;
    expect(readNetworkHint()).toBeNull();
    clearNetworkHint(); expect(values.size).toBe(0);
  });
});

it("keeps a multivariant master when a bandwidth hint requests a lower starting tier", () => {
  for (const tier of [null, "p360", "p480", "p720"]) {
    expect(startupProfile("auto", 1080, true, tier)).toBe("auto");
  }
  expect(startupProfile("auto", 1080, false, "p360")).toBe("p720");
  expect(startupProfile("data-saver", 1080, true, "p720")).toBe("p360");
  expect(startupProfile("original", 1080, true, "p360")).toBeNull();
  expect(startupProfile("manual", 1080, true, "p360")).toBeNull();
});

 it("chooses the affordable initial fixed tier without a second promotion encode", () => {
  expect(startupProfile("auto", 1080, false, null, 22000)).toBe("p1080");
  expect(startupProfile("auto", 1080, false, null, 3000)).toBe("p720");
  expect(startupProfile("auto", 1080, false, null, 900)).toBe("p720");
  expect(startupProfile("auto", 1080, false, null)).toBe("p1080");
  expect(startupProfile("data-saver", 1080, false, null, 22000)).toBe("p360");
  expect(startupProfile("auto", 1080, true, null, 22000)).toBe("auto");
 });
