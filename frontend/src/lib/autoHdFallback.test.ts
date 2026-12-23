import { expect, it } from "vitest";
import { activeLevelHeight, type HlsInstanceLike } from "./hlsAbr";
import { constrainedStartupProfile, startupProfile } from "./networkHint";
import { decideAutoDowngrade, initialProfileForMode, ladderForSource } from "./playbackPolicy";

it("an HD original does not jump straight to the lowest blurry profile", () => {
  expect(decideAutoDowngrade({ currentProfileId: null, sourceHeight: 1080, ladder: ladderForSource(1080),
    throughputKbps: null, bufferedAheadSeconds: 0, fragDownloadSeconds: null, fragMediaSeconds: null,
    recentStalls: 2, playbackRate: 1, cooldownActive: false })).toMatchObject({ action: "downgrade", toId: "p720" });
});

it("automatic HD stops at720 while explicit data-saver still permits360", () => {
  expect(decideAutoDowngrade({ currentProfileId: "p720", sourceHeight: 1080, ladder: ladderForSource(1080),
    throughputKbps: 600, bufferedAheadSeconds: 0, fragDownloadSeconds: 5, fragMediaSeconds: 2,
    recentStalls: 2, playbackRate: 1, cooldownActive: false })).toEqual({ action: "stay" });
  expect(initialProfileForMode("auto", ladderForSource(1080))?.id).toBe("p720");
  expect(startupProfile("auto", 1080, false, "p360")).toBe("p720");
  expect(startupProfile("data-saver", 1080, false, null)).toBe("p360");
});

it("a weak hint cannot choose sub-HD for an HD original or upscale a native480 source", () => {
  expect(constrainedStartupProfile(100_000_000, 100, 1080, 800)).toBe("p720");
  expect(startupProfile("auto", 1080, false, null, 900)).toBe("p720");
  expect(startupProfile("auto", 480, false, null, 5000)).toBe("p480");
});

it("actual playing level does not use the next requested level for display or decisions", () => {
  const hls = { levels: [{ height: 360 }, { height: 720 }, { height: 1080 }],
    currentLevel: 1, nextAutoLevel: 2, autoLevelEnabled: true } as HlsInstanceLike;
  expect(activeLevelHeight(hls)).toBe(720);
});
