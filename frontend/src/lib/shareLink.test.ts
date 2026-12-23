import { describe, expect, it } from "vitest";
import { withTimeParam } from "./shareLink";

describe("withTimeParam 精准空降链接", () => {
  it("写入 t= 秒(取整)并保留既有参数", () => {
    expect(withTimeParam("http://x/watch?bangumi_id=7&episode=2&file=0", 83.7))
      .toBe("http://x/watch?bangumi_id=7&episode=2&file=0&t=83");
  });

  it("覆盖已有 t=; 非法/零/负值清除 t=", () => {
    expect(withTimeParam("http://x/watch?t=1", 42)).toBe("http://x/watch?t=42");
    expect(withTimeParam("http://x/watch?t=1", 0)).toBe("http://x/watch");
    expect(withTimeParam("http://x/watch?t=1", Number.NaN)).toBe("http://x/watch");
    expect(withTimeParam("http://x/watch?t=1", null)).toBe("http://x/watch");
  });
});
