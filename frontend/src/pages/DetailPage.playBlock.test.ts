import { describe, expect, it } from "vitest";
import { playBlockReason } from "./DetailPage";

describe("playBlockReason", () => {
  it("explains nothing when playback is available", () => {
    expect(playBlockReason({ hasTarget: true, completeEpisodes: 14, mediaLoading: false, mediaError: false })).toBe("");
  });

  it("explains nothing when no completed episodes exist", () => {
    expect(playBlockReason({ hasTarget: false, completeEpisodes: 0, mediaLoading: true, mediaError: false })).toBe("");
  });

  it("reports loading while the episode list is being confirmed", () => {
    const reason = playBlockReason({ hasTarget: false, completeEpisodes: 14, mediaLoading: true, mediaError: false });
    expect(reason).toContain("正在确认");
  });

  it("reports the read failure distinctly", () => {
    const reason = playBlockReason({ hasTarget: false, completeEpisodes: 14, mediaLoading: false, mediaError: true });
    expect(reason).toContain("读取失败");
  });

  it("surfaces landed-but-unplayable episodes instead of a silent disabled button", () => {
    // 回归：天降之物 14/14 完成却只有一个无解释的灰色按钮——用户无从得知
    // 是文件未解析（数据侧修复中）。前端必须把状态说出来。
    const reason = playBlockReason({ hasTarget: false, completeEpisodes: 14, mediaLoading: false, mediaError: false });
    expect(reason).toContain("14 集");
    expect(reason).toContain("可播放");
  });
});
