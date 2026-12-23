import { describe, expect, it } from "vitest";
import { manualQualityKey, planManualStartup, readManualQuality, startupManualHeight, writeManualQuality } from "./manualQuality";

class MemoryStorage {
  map = new Map<string, string>();
  getItem(key: string) { return this.map.get(key) ?? null; }
  setItem(key: string, value: string) { this.map.set(key, value); }
}

describe("manual quality persistence", () => {
  it("round-trips a valid height through the account-scoped key", () => {
    const storage = new MemoryStorage();
    writeManualQuality("u1", 720, storage);
    expect(manualQualityKey("u1")).toBe("ab-player-quality:u1");
    expect(readManualQuality("u1", storage)).toBe(720);
    writeManualQuality("u1", null, storage);
    expect(readManualQuality("u1", storage)).toBe(720);
  });

  it("ignores corrupt or non-positive stored values", () => {
    const storage = new MemoryStorage();
    storage.setItem(manualQualityKey("u1"), "abc");
    expect(readManualQuality("u1", storage)).toBeNull();
    storage.setItem(manualQualityKey("u1"), "0");
    expect(readManualQuality("u1", storage)).toBeNull();
    writeManualQuality("u1", -1, storage);
    expect(readManualQuality("u1", storage)).toBeNull();
  });

  it("applies a stored height only when the new source can deliver it", () => {
    const options = [{ height: 1080 }, { height: 720 }, { height: 480 }];
    expect(startupManualHeight(720, 1080, options)).toBe(720);
    expect(startupManualHeight(1080, 1080, options)).toBe(1080);
    expect(startupManualHeight(900, 1080, options)).toBeNull();
    expect(startupManualHeight(1440, 1080, options)).toBeNull();
    expect(startupManualHeight(720, 1080, [])).toBe(720);
    expect(startupManualHeight(720, 0, options)).toBeNull();
  });

  it("plans a profile downgrade only when the stored height is lower", () => {
    const options = [{ height: 1080 }, { height: 720 }, { height: 480 }];
    expect(planManualStartup(720, 1080, options)).toEqual({ height: 720, profile: "p720", downgrade: true });
    expect(planManualStartup(1080, 1080, options)).toEqual({ height: 1080, profile: null, downgrade: false });
    expect(planManualStartup(900, 1080, options)).toEqual({ height: null, profile: null, downgrade: false });
  });
});
