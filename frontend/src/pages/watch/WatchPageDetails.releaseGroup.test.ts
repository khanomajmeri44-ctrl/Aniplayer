import { describe, expect, it } from "vitest";
import { releaseGroupFromName } from "./WatchPageDetails";

describe("releaseGroupFromName", () => {
  it("parses leading bracket group tags from release file names", () => {
    expect(releaseGroupFromName("[LoliHouse] Dark Summoner to Dekiteiru - 01 [WebRip 1080p HEVC-10bit AAC].mkv")).toBe("LoliHouse");
    expect(releaseGroupFromName("【喵萌奶茶屋】某番 - 02 [1080p].mkv")).toBe("喵萌奶茶屋");
  });

  it("returns empty for names without a leading group tag", () => {
    expect(releaseGroupFromName("plain episode file.mkv")).toBe("");
    expect(releaseGroupFromName("Show - 03 [Group].mkv")).toBe("");
    expect(releaseGroupFromName("")).toBe("");
    expect(releaseGroupFromName(undefined)).toBe("");
  });
});
