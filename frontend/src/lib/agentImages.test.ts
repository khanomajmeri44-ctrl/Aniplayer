import { describe, expect, it } from "vitest";
import { extractClipboardImages } from "./agentImages";
import { copyImageFromSrc } from "./clipboard";

describe("extractClipboardImages", () => {
  it("extracts image files from DataTransfer.items and ignores text items", () => {
    const png = new File(["png"], "shot.png", { type: "image/png" });
    const fakeTransfer = {
      items: [
        { kind: "string", type: "text/plain", getAsFile: () => null },
        { kind: "file", type: "image/png", getAsFile: () => png },
        { kind: "file", type: "application/pdf", getAsFile: () => new File(["pdf"], "a.pdf", { type: "application/pdf" }) },
      ],
      files: [],
    } as unknown as DataTransfer;

    const extracted = extractClipboardImages(fakeTransfer);
    expect(extracted).toEqual([png]);
  });

  it("falls back to DataTransfer.files when items is empty", () => {
    const jpg = new File(["jpg"], "cover.jpg", { type: "image/jpeg" });
    const txt = new File(["hi"], "note.txt", { type: "text/plain" });
    const fakeTransfer = {
      items: [],
      files: [txt, jpg],
    } as unknown as DataTransfer;

    expect(extractClipboardImages(fakeTransfer)).toEqual([jpg]);
    expect(extractClipboardImages(null)).toEqual([]);
  });
});

describe("copyImageFromSrc", () => {
  it("returns a helpful fallback message when ClipboardItem is unavailable", async () => {
    const res = await copyImageFromSrc("/api/v1/agent/images/img-1");
    expect(res.ok).toBe(false);
    expect(res.reason).toContain("右键图片");
  });
});
