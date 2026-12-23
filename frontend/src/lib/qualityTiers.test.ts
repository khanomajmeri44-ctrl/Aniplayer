import { describe, expect, it } from "vitest";
import { isTierSelected, qualityTiersForSource, tierHeightLabel } from "./qualityTiers";

describe("qualityTiersForSource", () => {
  it("2160 源: 原画4K + 4K/1080P/720P + 自动 (5 项)", () => {
    expect(qualityTiersForSource(2160).map((tier) => tier.label)).toEqual(["原画4K", "4K", "1080P", "720P", "自动"]);
  });

  it("1080 源: 原画1080P + 1080P/720P + 自动, 不出现 480P", () => {
    const tiers = qualityTiersForSource(1080);
    expect(tiers.map((tier) => tier.label)).toEqual(["原画1080P", "1080P", "720P", "自动"]);
    expect(tiers.some((tier) => tier.height === 480)).toBe(false);
  });

  it("720 源: 原画720P + 720P + 自动", () => {
    expect(qualityTiersForSource(720).map((tier) => tier.label)).toEqual(["原画720P", "720P", "自动"]);
  });

  it("480 源(低于720): 原画480P + 480P + 自动 —— 额外低清档只在此场景出现", () => {
    expect(qualityTiersForSource(480).map((tier) => tier.label)).toEqual(["原画480P", "480P", "自动"]);
    expect(qualityTiersForSource(360).map((tier) => tier.label)).toEqual(["原画360P", "360P", "自动"]);
  });

  it("未知源高度: 原画 + 1080P/720P + 自动, 不臆造 4K/低清档", () => {
    for (const input of [0, null, undefined, Number.NaN] as const) {
      const tiers = qualityTiersForSource(input);
      expect(tiers.map((tier) => tier.label)).toEqual(["原画", "1080P", "720P", "自动"]);
      expect(tiers[0].height).toBeNull();
    }
  });

  it("tier 档 height 均不超过源高度(不上采样)", () => {
    for (const source of [2160, 1440, 1080, 960, 720, 576, 480]) {
      for (const tier of qualityTiersForSource(source)) {
        if (tier.kind === "tier") expect(tier.height!).toBeLessThanOrEqual(source);
      }
    }
  });

  it("非标准高度(如 960)不产生 960 档, 只保留标准档", () => {
    // 960P 源: 960 不在 {2160,1080,720} 也不低于 720 → 档位 720P。
    expect(qualityTiersForSource(960).map((tier) => tier.label)).toEqual(["原画960P", "720P", "自动"]);
  });
});

describe("tierHeightLabel", () => {
  it("2160 显示 4K, 其余显示 {height}P", () => {
    expect(tierHeightLabel(2160)).toBe("4K");
    expect(tierHeightLabel(1080)).toBe("1080P");
    expect(tierHeightLabel(480)).toBe("480P");
  });
});

describe("isTierSelected", () => {
  const tiers = qualityTiersForSource(1080);
  it("模式与档位对应高亮", () => {
    expect(isTierSelected(tiers[0], { mode: "original", manualHeight: null, actualHeight: 1080 })).toBe(true);
    expect(isTierSelected(tiers[1], { mode: "manual", manualHeight: 1080, actualHeight: 1080 })).toBe(true);
    expect(isTierSelected(tiers[2], { mode: "manual", manualHeight: 720, actualHeight: 720 })).toBe(true);
    expect(isTierSelected(tiers[3], { mode: "auto", manualHeight: null, actualHeight: 720 })).toBe(true);
    expect(isTierSelected(tiers[1], { mode: "manual", manualHeight: 720, actualHeight: 720 })).toBe(false);
  });

  it("data-saver 属自动家族仍高亮「自动」(内部模式兼容)", () => {
    expect(isTierSelected(tiers[3], { mode: "data-saver", manualHeight: null, actualHeight: 480 })).toBe(true);
    expect(isTierSelected(tiers[0], { mode: "data-saver", manualHeight: null, actualHeight: 480 })).toBe(false);
  });
});
