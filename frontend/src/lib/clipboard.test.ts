import { afterEach, describe, expect, it, vi } from "vitest";

import { copyText } from "./clipboard";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("copyText", () => {
  it("rejects empty text without touching the browser", async () => {
    await expect(copyText("   ")).resolves.toEqual({ ok: false, reason: "没有可复制的内容" });
  });

  it("uses the Clipboard API when the browser allows it", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    await expect(copyText("magnet:?xt=urn:btih:test")).resolves.toEqual({ ok: true, method: "clipboard" });
    expect(writeText).toHaveBeenCalledWith("magnet:?xt=urn:btih:test");
  });

  it("falls back to selection copy on an insecure HTTP page", async () => {
    const textarea = {
      value: "",
      readOnly: false,
      style: {} as Record<string, string>,
      setAttribute: vi.fn(),
      focus: vi.fn(),
      select: vi.fn(),
      setSelectionRange: vi.fn(),
      remove: vi.fn(),
    };
    const documentStub = {
      body: { appendChild: vi.fn() },
      createElement: vi.fn(() => textarea),
      execCommand: vi.fn(() => true),
    };
    vi.stubGlobal("navigator", {});
    vi.stubGlobal("document", documentStub);
    await expect(copyText("magnet:?xt=urn:btih:fallback")).resolves.toEqual({ ok: true, method: "selection" });
    expect(documentStub.execCommand).toHaveBeenCalledWith("copy");
    expect(textarea.remove).toHaveBeenCalled();
  });
});
