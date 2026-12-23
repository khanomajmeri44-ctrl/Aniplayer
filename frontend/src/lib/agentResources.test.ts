import { describe, expect, it } from "vitest";
import { extractCopyableResources } from "./agentResources";

describe("extractCopyableResources", () => {
  it("extracts magnet links from code blocks and plain text and decodes dn", () => {
    const magnet1 = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=%5BLoliHouse%5D+Show+01-12";
    const magnet2 = "magnet:?xt=urn:btih:fedcba9876543210fedcba9876543210fedcba98";
    const text = [
      "可走夸克离线转存：",
      "```",
      magnet1,
      "```",
      `备用源：${magnet2}。`,
    ].join("\n");
    const items = extractCopyableResources(text);
    expect(items).toHaveLength(2);
    expect(items[0]).toMatchObject({
      kind: "magnet",
      value: magnet1,
      label: "复制磁力链接 #1",
      detail: "[LoliHouse] Show 01-12",
    });
    expect(items[1]).toMatchObject({
      kind: "magnet",
      value: magnet2,
      label: "复制磁力链接 #2",
    });
  });

  it("deduplicates same magnet btih hash and supports torrent/quark/ed2k", () => {
    const hash = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const text = [
      `主磁力：magnet:?xt=urn:btih:${hash}`,
      `重复带 dn：magnet:?xt=urn:btih:${hash.toUpperCase()}&dn=Dup`,
      "种子：https://example.org/files/show-batch.torrent?token=1",
      "网盘：https://pan.quark.cn/s/abc123XYZ",
    ].join("\n");
    const items = extractCopyableResources(text);
    expect(items.map((x) => x.kind)).toEqual(["magnet", "torrent", "quark"]);
    expect(items[0].label).toBe("复制磁力链接");
    expect(items[1].label).toBe("复制种子链接");
    expect(items[2].label).toBe("复制夸克链接");
  });

  it("returns empty array for ordinary replies", () => {
    expect(extractCopyableResources("推荐《辉夜大小姐想让我告白》，共三季已完结。")).toEqual([]);
  });
});
