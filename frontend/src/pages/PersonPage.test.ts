import { describe, expect, it } from "vitest";
import { voiceActorWorkDestination } from "./PersonPage";

describe("voiceActorWorkDestination", () => {
  it("opens an existing local title directly", () => {
    expect(voiceActorWorkDestination({
      subject_id: 100,
      title: "本地作品",
      local_bangumi_id: 8,
    })).toBe("/library/8?view=installment");
  });

  it("opens discovery with enough context for manual or AI subscription", () => {
    const destination = voiceActorWorkDestination({
      subject_id: 200,
      title: "尚未入库的作品",
      local_bangumi_id: null,
    });
    expect(destination).toContain("/discover?");
    expect(new URLSearchParams(destination.split("?")[1]).get("subject")).toBe("200");
    expect(new URLSearchParams(destination.split("?")[1]).get("q")).toBe("尚未入库的作品");
  });
});
