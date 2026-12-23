import { describe, expect, it } from "vitest";
import { applySearchParam } from "./searchParams";

describe("applySearchParam", () => {
  it("writes, overwrites and removes the q param", () => {
    const params = new URLSearchParams();
    applySearchParam(params, "日常");
    expect(params.get("q")).toBe("日常");
    applySearchParam(params, "city");
    expect(params.get("q")).toBe("city");
    applySearchParam(params, "");
    expect(params.has("q")).toBe(false);
  });

  it("keeps unrelated params and round-trips unicode", () => {
    const params = new URLSearchParams("sort=default&theme=dark");
    applySearchParam(params, "葬送的芙莉莲");
    expect(params.get("sort")).toBe("default");
    expect(params.get("theme")).toBe("dark");
    const restored = new URLSearchParams(params.toString());
    expect(restored.get("q")).toBe("葬送的芙莉莲");
  });
});
