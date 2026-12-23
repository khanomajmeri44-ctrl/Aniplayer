import { describe, expect, it } from "vitest";
import { activateSelectedSubtitleTrack, lateDefaultSubtitle, lateDefaultSubtitleWithMode, normalizeSubtitleCandidates, normalizeSubtitleRenderMode, preferredSubtitle, subtitleTrackLoadState } from "./subtitleMode";

describe("subtitle render mode compatibility", () => {
  it.each(["track", "vtt", undefined, null, "unknown"])("maps %s to a browser text track", (value) => {
    expect(normalizeSubtitleRenderMode(value)).toBe("track");
  });

  it("keeps image and complex subtitles in burn-in mode", () => {
    expect(normalizeSubtitleRenderMode("burn")).toBe("burn");
  });

  it("settles cached subtitle tracks even when the load event was missed", () => {
    expect(subtitleTrackLoadState(0, false)).toBe("pending");
    expect(subtitleTrackLoadState(1, false)).toBe("pending");
    expect(subtitleTrackLoadState(2, false)).toBe("loaded");
    expect(subtitleTrackLoadState(1, true)).toBe("loaded");
    expect(subtitleTrackLoadState(3, false)).toBe("failed");
  });

  it("keeps the selected subtitle visible while another overlay is active", () => {
    const oldTrack = { mode: "showing" as TextTrackMode };
    const selectedTrack = { mode: "disabled" as TextTrackMode };
    activateSelectedSubtitleTrack([oldTrack, selectedTrack], selectedTrack, true);
    expect(oldTrack.mode).toBe("disabled");
    expect(selectedTrack.mode).toBe("showing");
  });

  it("disables every native track when subtitles are turned off", () => {
    const first = { mode: "showing" as TextTrackMode };
    const second = { mode: "hidden" as TextTrackMode };
    activateSelectedSubtitleTrack([first, second], undefined, false);
    expect([first.mode, second.mode]).toEqual(["disabled", "disabled"]);
  });

  it("automatically prefers a related high-fidelity simplified Chinese subtitle", () => {
    const selected = preferredSubtitle([
      { id: "tc", language: "中文 - 繁体", render_mode: "track", related: true },
      { id: "unrelated", language: "中文 - 简体", render_mode: "track", related: false },
      { id: "sc-burn", name: "JPSC", render_mode: "burn", related: true },
      { id: "sc-track", name: "CHS", render_mode: "vtt", related: true },
    ]);
    expect(selected?.id).toBe("sc-burn");
  });

  it("falls back to another related subtitle when Chinese is unavailable", () => {
    expect(preferredSubtitle([{ id: "jp", language: "Japanese", related: true }])?.id).toBe("jp");
    expect(preferredSubtitle([{ id: "orphan", language: "中文 - 简体", related: false }])).toBeUndefined();
  });

  it("removes invalid, unrelated and supplemental duplicate tracks", () => {
    const normalized = normalizeSubtitleCandidates([
      { id: "a".repeat(24), language: "中文 - 繁体", name: "繁体中文", related: true },
      { id: "b".repeat(24), language: "中文 - 繁体", name: "繁体中文 (Annotation)", role: "supplemental", related: true },
      { id: "c".repeat(24), language: "中文 - 简体", name: "损坏字幕", usable: false, related: true },
      { id: "d".repeat(24), language: "中文 - 简体", name: "其他剧集", related: false },
      { id: "", language: "中文", name: "无效 ID", related: true },
    ]);
    expect(normalized.map((item) => item.id)).toEqual(["a".repeat(24)]);
  });

  it("keeps a supplemental track when it is the only option for that language", () => {
    const item = { id: "e".repeat(24), language: "Japanese", name: "Signs & Songs", role: "supplemental", related: true };
    expect(normalizeSubtitleCandidates([item])).toEqual([item]);
  });
});

it("attaches a late soft subtitle without overriding a user selection or starting burn-in", () => {
  const items = [{ id: "burn", language: "简体", render_mode: "burn" }, { id: "soft", language: "简体", render_mode: "track" }];
  expect(lateDefaultSubtitle(items, false)?.id).toBe("soft");
  expect(lateDefaultSubtitle(items, true)).toBeUndefined();
  // burn-only 晚到：仍返回候选，但固定 track 渲染（VTT 软挂，绝不重启转码烧录）。
  expect(lateDefaultSubtitle(items.slice(0, 1), false)?.id).toBe("burn");
});

it("late burn-only subtitles soft-attach via VTT instead of staying missing", () => {
  const items = [{ id: "chi", language: "中文 - 简体", render_mode: "burn" }, { id: "cht", language: "中文 - 繁体", render_mode: "burn" }];
  const selection = lateDefaultSubtitleWithMode(items, false);
  expect(selection?.item.id).toBe("chi");
  expect(selection?.renderMode).toBe("track");
  expect(lateDefaultSubtitleWithMode(items, true)).toBeUndefined();
});
