import { describe, expect, it } from "vitest";
import {
  applySubtitlePreset,
  DEFAULT_OP_STYLE,
  DEFAULT_SUBTITLE_STYLE,
  normalizeSubtitleStyle,
  resetSongStyle,
  resolveSongStyle,
  songStyleCssVars,
  subtitleStyleCssVars,
  subtitleTextShadow,
  updateSongStyleField,
  updateSubtitleStyleField,
} from "./subtitleStyle";

describe("subtitleStyle", () => {
  it("normalizes missing, out-of-range, and invalid values safely", () => {
    expect(normalizeSubtitleStyle(null)).toEqual(DEFAULT_SUBTITLE_STYLE);
    const normalized = normalizeSubtitleStyle({
      preset: "unknown",
      font_preset: "comic",
      font_id: "../../etc/passwd",
      size_percent: 999,
      line_percent: 2,
      font_weight: "heavy",
      text_color: "ffe89e",
      text_opacity: 0.1,
      edge_style: "glow",
      edge_color: "not-a-hex",
      edge_opacity: 5,
      edge_width: 9,
      bg_color: "#112233",
      bg_opacity: 1.5,
      letter_spacing: 2,
      line_height: 0.4,
    });
    expect(normalized.preset).toBe("classic");
    expect(normalized.font_preset).toBe("default");
    expect(normalized.font_id).toBe("");
    expect(normalized.size_percent).toBe(200);
    expect(normalized.line_percent).toBe(10);
    expect(normalized.font_weight).toBe("medium");
    expect(normalized.text_color).toBe("#FFE89E");
    expect(normalized.text_opacity).toBe(0.35);
    expect(normalized.edge_style).toBe("outline");
    expect(normalized.edge_color).toBe("#0A0C10");
    expect(normalized.edge_opacity).toBe(1);
    expect(normalized.edge_width).toBe(4);
    expect(normalized.bg_color).toBe("#112233");
    expect(normalized.bg_opacity).toBe(0.9);
    expect(normalized.letter_spacing).toBe(0.25);
    expect(normalized.line_height).toBe(1.1);
  });

  it("applies curated presets while preserving user layout and font choices", () => {
    const base = normalizeSubtitleStyle({
      ...DEFAULT_SUBTITLE_STYLE,
      font_preset: "serif",
      size_percent: 130,
      line_percent: 82,
    });
    const warm = applySubtitlePreset(base, "warm_gold");
    expect(warm.preset).toBe("warm_gold");
    expect(warm.text_color).toBe("#FFE89E");
    expect(warm.font_preset).toBe("serif");
    expect(warm.size_percent).toBe(130);
    expect(warm.line_percent).toBe(82);

    // Individual visual tweak flips preset to "custom"
    const tweaked = updateSubtitleStyleField(warm, { text_color: "#D8F3FF" });
    expect(tweaked.preset).toBe("custom");
    expect(tweaked.text_color).toBe("#D8F3FF");

    // Pure layout tweak preserves current preset
    const resized = updateSubtitleStyleField(warm, { size_percent: 145 });
    expect(resized.preset).toBe("warm_gold");
    expect(resized.size_percent).toBe(145);
  });

  it("produces complete CSS variables and edge shadow styles for all edge modes", () => {
    const styled = normalizeSubtitleStyle({
      ...DEFAULT_SUBTITLE_STYLE,
      text_color: "#FFE89E",
      text_opacity: 0.9,
      font_weight: "bold",
      edge_style: "raised",
      edge_color: "#1876B2",
      edge_opacity: 0.8,
      edge_width: 2.5,
      bg_color: "#0E1E36",
      bg_opacity: 0.5,
      size_percent: 120,
      letter_spacing: 0.08,
      line_height: 1.5,
    });
    const vars = subtitleStyleCssVars(styled, "AniSubtitleFont_abc");
    expect(vars["--subtitle-size"]).toBe("120%");
    expect(vars["--subtitle-font-family"]).toContain('"AniSubtitleFont_abc"');
    expect(vars["--subtitle-font-weight"]).toBe("700");
    expect(vars["--subtitle-color"]).toBe("rgba(255, 232, 158, 0.9)");
    expect(vars["--subtitle-bg"]).toBe("rgba(14, 30, 54, 0.5)");
    expect(vars["--subtitle-text-shadow"]).toContain("rgba(24, 118, 178, 0.8)");
    expect(vars["--subtitle-letter-spacing"]).toBe("0.08em");
    expect(vars["--subtitle-line-height"]).toBe("1.5");

    expect(subtitleTextShadow({ ...styled, edge_style: "none" })).toBe("none");
    expect(subtitleTextShadow({ ...styled, edge_style: "shadow" })).toContain("rgba(24, 118, 178, 0.8)");
    expect(subtitleTextShadow({ ...styled, edge_style: "depressed" })).toContain("-2.5px");
  });

  it("supports separate OP/ED/lyric customization, clamping, reset, and CSS vars", () => {
    const updated = updateSongStyleField(DEFAULT_SUBTITLE_STYLE, "op_style", {
      position: "bottom",
      text_color: "#FFE89E",
      edge_color: "#8A4A16",
      size_scale: 9.0,
      bg_opacity: 0.99,
      italic: false,
      fade: false,
    });
    const op = resolveSongStyle(updated, "op_style");
    expect(op.position).toBe("bottom");
    expect(op.text_color).toBe("#FFE89E");
    expect(op.size_scale).toBe(1.5);
    expect(op.bg_opacity).toBe(0.85);
    expect(op.italic).toBe(false);
    expect(op.fade).toBe(false);
    // ED and lyric remain untouched defaults
    expect(resolveSongStyle(updated, "ed_style").edge_color).toBe("#6B3658");
    expect(resolveSongStyle(updated, "lyric_style").edge_color).toBe("#286B5C");

    const vars = songStyleCssVars(op, updated);
    expect(vars["--song-color"]).toBe("rgba(255, 232, 158, 1)");
    expect(vars["--song-text-shadow"]).toContain("rgba(138, 74, 22, 0.96)");

    const restored = resetSongStyle(updated, "op_style");
    expect(resolveSongStyle(restored, "op_style")).toEqual(DEFAULT_OP_STYLE);
  });

  it("supports italic toggle and clamped horizontal offset on dialogue and song tracks", () => {
    const styled = normalizeSubtitleStyle({
      ...DEFAULT_SUBTITLE_STYLE,
      italic: true,
      offset_x: 75,
    });
    expect(styled.italic).toBe(true);
    expect(styled.offset_x).toBe(40);
    const vars = subtitleStyleCssVars(styled);
    expect(vars["--subtitle-font-style"]).toBe("oblique 12deg");

    const normalVars = subtitleStyleCssVars({ ...styled, italic: false });
    expect(normalVars["--subtitle-font-style"]).toBe("normal");

    const shiftedSong = updateSongStyleField(styled, "lyric_style", { offset_x: -60 });
    expect(resolveSongStyle(shiftedSong, "lyric_style").offset_x).toBe(-40);
  });

  it("supports all 7 OP/ED/lyric positions, line_spacing, italic_translation, and per-role cue vars", () => {
    const positions = ["top", "top-left", "top-right", "left-vertical", "right", "right-vertical", "bottom"] as const;
    for (const position of positions) {
      const next = updateSongStyleField(DEFAULT_SUBTITLE_STYLE, "op_style", {
        position,
        line_spacing: 1.75,
        italic: false,
        italic_translation: true,
      });
      const op = resolveSongStyle(next, "op_style");
      expect(op.position).toBe(position);
      expect(op.line_spacing).toBe(1.75);
      expect(op.italic).toBe(false);
      expect(op.italic_translation).toBe(true);
      const vars = subtitleStyleCssVars(next);
      expect(vars["--subtitle-op-line-height"]).toBe("1.75");
      expect(vars["--subtitle-op-zh-style"]).toBe("oblique 12deg");
      expect(vars["--subtitle-op-src-style"]).toBe("normal");
    }
    const clamped = updateSongStyleField(DEFAULT_SUBTITLE_STYLE, "ed_style", { line_spacing: 9 });
    expect(resolveSongStyle(clamped, "ed_style").line_spacing).toBe(2.2);
  });
});
