import { describe, expect, it } from "vitest";
import { autoRetryableGiveUp } from "./hlsRecovery";

describe("give-up retry classification", () => {
  it("retries only network give-ups on tab focus", () => {
    expect(autoRetryableGiveUp("网络恢复播放失败，请点击重试继续播放")).toBe(true);
    expect(autoRetryableGiveUp("服务端限流等待时间过长，请稍后点击重试继续播放")).toBe(false);
    expect(autoRetryableGiveUp("视频解码出现异常，请点击重试继续播放")).toBe(false);
    expect(autoRetryableGiveUp("今日流量额度已用完，请联系管理员调整额度")).toBe(false);
  });
});
