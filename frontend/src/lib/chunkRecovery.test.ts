import { afterEach, describe, expect, it, vi } from "vitest";
import { recoverChunk } from "./chunkRecovery";

const key = "ab-chunk-reload-at";

function trigger(): boolean {
  const event = new Event("vite:preloadError", { cancelable: true });
  recoverChunk(event);
  return event.defaultPrevented;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("chunk recovery", () => {
  it.each([null, "invalid", "900000", "-1"])("allows one reload per window from %s", initial => {
    const reload = vi.fn();
    let value = initial;
    const sessionStorage = {
      getItem: (name: string) => name === key ? value : null,
      setItem: (name: string, stored: string) => { if (name === key) value = stored; },
    };
    vi.stubGlobal("window", { sessionStorage, location: { reload } });
    const clock = vi.spyOn(Date, "now").mockReturnValue(100000);
    expect(trigger()).toBe(true);
    expect(value).toBe("100000");
    expect(trigger()).toBe(false);
    clock.mockReturnValue(160000);
    expect(trigger()).toBe(false);
    clock.mockReturnValue(160001);
    expect(trigger()).toBe(true);
    expect(reload).toHaveBeenCalledTimes(2);
  });

  it("does not reload over an existing media session", () => {
    const reload = vi.fn();
    let value: string | null = null;
    vi.stubGlobal("window", {
      document: { querySelector: () => ({ currentSrc: "blob:example" }) },
      location: { reload },
      sessionStorage: { getItem: () => value, setItem: (_: string, x: string) => { value = x; } },
    });
    expect(trigger()).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });

  it.each(["storage", "read", "write", "ignored", "navigation"])("keeps the import failure visible if blocked at %s", fault => {
    let value: string | null = null;
    const block = () => { throw new DOMException("access denied", "SecurityError"); };
    const reload = vi.fn(() => { if (fault === "navigation") block(); });
    vi.stubGlobal("window", {
      location: { reload },
      get sessionStorage() {
        if (fault === "storage") block();
        return {
          getItem: () => fault === "read" ? block() : value,
          setItem: (_: string, data: string) => {
            if (fault === "write") block();
            if (fault !== "ignored") value = data;
          },
        };
      },
    });
    expect(trigger()).toBe(false);
    expect(reload).toHaveBeenCalledTimes(fault === "navigation" ? 1 : 0);
  });
});
