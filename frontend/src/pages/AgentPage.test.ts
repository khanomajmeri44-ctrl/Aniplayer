import { describe, expect, it } from "vitest";
import { clientActionKey, formatAgentThreadTime, shouldRestoreRecentAgent } from "./AgentPage";
import { formatAgentTokenUsage, formatAgentUsageTooltip, mergeAgentMessages } from "../lib/agentChat";

describe("agent thread history", () => {
  it("formats relative times for history entries", () => {
    const now = Date.now() / 1000;
    expect(formatAgentThreadTime(now - 20)).toBe("刚刚");
    expect(formatAgentThreadTime(now - 20 * 60)).toBe("20 分钟前");
    expect(formatAgentThreadTime(now - 3 * 3600)).toBe("3 小时前");
    expect(formatAgentThreadTime(now - 2 * 86400)).toBe("2 天前");
    expect(formatAgentThreadTime(0)).toBe("");
  });

  it("creates an idempotency key when randomUUID is unavailable", () => {
    expect(clientActionKey()).toMatch(/^[a-zA-Z0-9-]{16,}$/);
  });

  it("does not restore an old agent run after the user starts a new conversation", () => {
    expect(shouldRestoreRecentAgent(true, "", 1)).toBe(true);
    expect(shouldRestoreRecentAgent(false, "", 1)).toBe(false);
    expect(shouldRestoreRecentAgent(true, "active-run", 1)).toBe(false);
  });

  it("formats GLM token usage summary, per-round tooltip, and preserves usage in mergeAgentMessages", () => {
    const usage = {
      prompt_tokens: 1820,
      completion_tokens: 640,
      total_tokens: 2460,
      cached_tokens: 1024,
      reasoning_tokens: 310,
      rounds: [
        { round: 1, prompt_tokens: 900, completion_tokens: 240, total_tokens: 1140, cached_tokens: 400 },
        { round: 2, prompt_tokens: 920, completion_tokens: 400, total_tokens: 1320, cached_tokens: 624, reasoning_tokens: 310 },
      ],
    };
    expect(formatAgentTokenUsage(usage)).toBe("Token 2,460（入 1,820 / 出 640） · 缓存 1,024 · 推理 310");
    const tooltip = formatAgentUsageTooltip(usage);
    expect(tooltip).toContain("第 1 轮：1,140");
    expect(tooltip).toContain("第 2 轮：1,320");
    expect(formatAgentTokenUsage(null)).toBe("");

    const merged = mergeAgentMessages([], {
      id: "run-1",
      thread_id: "t-1",
      job_id: "j-1",
      status: "completed",
      mode: "native_tools",
      query: "测试",
      result: { answer: "完成", usage, model_used: "glm-5.3-flash" },
      created_at: 1,
      updated_at: 2,
    });
    expect(merged[0]?.payload?.usage?.total_tokens).toBe(2460);
    expect(merged[0]?.payload?.model_used).toBe("glm-5.3-flash");
  });
});
