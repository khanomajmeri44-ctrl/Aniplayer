import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import type { Job } from "../types";
import { AgentJobProgress } from "./AgentJobProgress";

const base: Job = {
  id: "job-1",
  type: "ai_subtitle_batch",
  status: "running",
  percent: 42,
  title: "AI 字幕 · 天降之物 全集",
  message: "正在翻译 3/10 集",
};

function render(jobs: Job[], references = [{ job_id: "job-1", title: "AI 字幕 · 天降之物 全集" }]) {
  return renderToStaticMarkup(
    <MemoryRouter><AgentJobProgress jobs={references} tasks={jobs} /></MemoryRouter>,
  );
}

describe("AgentJobProgress", () => {
  it("renders live progress, message and task deep link without blocking chat", () => {
    const html = render([base]);
    expect(html).toContain("AI 字幕 · 天降之物 全集");
    expect(html).toContain("进行中");
    expect(html).toContain('role="progressbar"');
    expect(html).toContain('aria-valuenow="42"');
    expect(html).toContain("正在翻译 3/10 集");
    expect(html).toContain("/tasks?job=job-1");
  });

  it("renders batch episode counts and terminal success", () => {
    const html = render([{ ...base, status: "succeeded", percent: 100, result_message: "10 集字幕已全部生成", aisubs_batch: { total_episodes: 10, completed_episodes: 10 } }]);
    expect(html).toContain("已完成");
    expect(html).toContain("10/10 集");
    expect(html).toContain("10 集字幕已全部生成");
  });

  it("renders failure reason", () => {
    const html = render([{ ...base, status: "failed", percent: 100, error: "语音识别服务不可用" }]);
    expect(html).toContain("失败");
    expect(html).toContain("语音识别服务不可用");
  });

  it("shows a stable submitted state before the job appears in the shared cache", () => {
    const html = render([]);
    expect(html).toContain("已提交，等待任务状态");
  });

  it("renders nothing without job references", () => {
    expect(render([base], [])).toBe("");
  });
});
