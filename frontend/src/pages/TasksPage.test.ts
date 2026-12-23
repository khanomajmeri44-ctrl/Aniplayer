import { describe, expect, it } from "vitest";
import { agentTraceAvailable, backfillJob, backfillNoticeLink, matchesTaskFilter } from "./TasksPage";

describe("task attention filters", () => {
  it("keeps failed jobs and decisions visible in needs attention", () => {
    expect(matchesTaskFilter({ status: "failed" }, "attention")).toBe(true);
    expect(matchesTaskFilter({ status: "waiting_input" }, "attention")).toBe(true);
    expect(matchesTaskFilter({ status: "succeeded" }, "attention")).toBe(false);
  });
  it("does not classify cancellation in progress as finished", () => {
    expect(matchesTaskFilter({ status: "canceling" }, "active")).toBe(true);
    expect(matchesTaskFilter({ status: "canceling" }, "finished")).toBe(false);
    expect(matchesTaskFilter({ status: "canceled" }, "finished")).toBe(true);
    expect(matchesTaskFilter({ status: "waiting_input" }, "all")).toBe(true);
  });
});

describe("backfill notice link", () => {
  it("links waiting/failed backfill cards to their exact installment", () => {
    expect(backfillNoticeLink({ type: "backfill_notice", status: "waiting_input", mikan_bangumi_id: 53 })).toBe("/library/53?view=installment");
    expect(backfillNoticeLink({
      type: "agent_search", status: "failed", mikan_bangumi_id: 7,
      backfill: { bangumi_id: 7 },
    })).toBe("/library/7?view=installment");
    expect(backfillNoticeLink({
      type: "agent_search", status: "failed",
      backfill: { bangumi_id: 9 },
    })).toBe("/library/9?view=installment");
    // 非等待/失败态、非补全卡、缺番剧 id 一律不给入口。
    expect(backfillNoticeLink({ type: "backfill_notice", status: "succeeded", mikan_bangumi_id: 53 })).toBe("");
    expect(backfillNoticeLink({ type: "download", status: "waiting_input", mikan_bangumi_id: 53 })).toBe("");
    expect(backfillNoticeLink({ type: "agent_search", status: "succeeded", mikan_bangumi_id: 7, backfill: { bangumi_id: 7 } })).toBe("");
    expect(backfillNoticeLink({ type: "backfill_notice", status: "waiting_input" })).toBe("");
  });
});

describe("backfill detail", () => {
  it("shows backfill details for notice cards and hidden-agent search tasks", () => {
    expect(backfillJob({ type: "backfill_notice", backfill: null })).toBe(true);
    expect(backfillJob({ type: "agent_search", backfill: { reason: "no_source" } })).toBe(true);
    expect(backfillJob({ type: "agent_search", backfill: null })).toBe(false);
    expect(backfillJob({ type: "subscribe", backfill: null })).toBe(false);
  });
});

describe("agent trace entry", () => {
  it("offers the AI process trace for agent download and search jobs only", () => {
    expect(agentTraceAvailable({ type: "agent_download" })).toBe(true);
    expect(agentTraceAvailable({ type: "agent_search" })).toBe(true);
    // 订阅/网盘取回/媒体扫描等没有 agent run 可回溯, 不给入口。
    expect(agentTraceAvailable({ type: "subscribe" })).toBe(false);
    expect(agentTraceAvailable({ type: "quark_fetch" })).toBe(false);
    expect(agentTraceAvailable({ type: "media_scan" })).toBe(false);
    expect(agentTraceAvailable({ type: "backfill_notice" })).toBe(false);
  });
});
