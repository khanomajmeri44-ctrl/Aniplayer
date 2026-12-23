import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import AgentMarkdown from "../components/AgentMarkdown";
import { AgentApprovals } from "../components/AgentParts";
import { agentResourceHost, agentRunActive, mergeAgentMessages, safeAgentLink } from "./agentChat";
import type { AgentApproval, AgentMessage, AgentRun } from "../types";
const run: AgentRun = {id:"r2",thread_id:"t",job_id:"j",status:"completed",mode:"json_plan",query:"继续",created_at:2,updated_at:3,result:{answer:"好的",items:[]}};
const message: AgentMessage = {id:"m1",thread_id:"t",role:"assistant",content:"好的",citations:[],created_at:1,payload:{run_id:"r1"}};
describe("Agent conversation reconciliation", () => {
  it("keeps identical answers from separate turns, and deduplicates by run", () => {
    const merged = mergeAgentMessages([message],run);
    expect(merged).toHaveLength(2);
    expect(mergeAgentMessages(merged,run)).toHaveLength(2);
    expect(merged[1].payload?.run_id).toBe("r2");
  });
  it("upgrades a legacy latest answer without duplicating it", () => {
    const merged = mergeAgentMessages([{...message,payload:undefined}],run);
    expect(merged).toHaveLength(1);
    expect(merged[0].payload?.run_id).toBe("r2");
  });
  it("does not append partial answers", () => {
    expect(mergeAgentMessages([],{...run,status:"researching"})).toEqual([]);
    expect(agentRunActive({...run,status:"composing"})).toBe(true);
    expect(agentRunActive(run)).toBe(false);
  });
  it("preserves background job references and UI artifacts in synthetic completed messages", () => {
    const uiDoc = { version: 1 as const, title: "测试卡片", root: { id: "r", type: "text", props: { text: "ok" } } };
    const merged = mergeAgentMessages([], {
      ...run,
      result: { answer: "已开始", jobs: [{ job_id: "j1", title: "AI 字幕" }], ui: [uiDoc] },
    });
    expect(merged[0].payload?.jobs).toEqual([{ job_id: "j1", title: "AI 字幕" }]);
    expect(merged[0].payload?.ui).toEqual([uiDoc]);
  });
  it("renders HTML as text and accepts only safe links", () => {
    for (const value of ["javascript:alert(1)","data:text/html,test","https://user:secret@example.com","/relative"]) expect(safeAgentLink(value)).toBeUndefined();
    expect(safeAgentLink("https://bangumi.tv/subject/1")).toBe("https://bangumi.tv/subject/1");
    const html = renderToStaticMarkup(createElement(AgentMarkdown,{content:'**作品**\n\n<img src=x onerror=alert(1)>\n\n[来源](https://bangumi.tv/subject/1)'}));
    expect(html).toContain("<strong>作品</strong>");
    expect(html).not.toContain("<img");
    expect(html).toContain("&lt;img");
    expect(html).toContain('rel="noreferrer"');
  });
  it("carries pending file approvals into the synthetic message and renders them", () => {
    const approval: AgentApproval = {
      title: "删除 /anime/E01.mkv",
      operation: "delete",
      source: "/anime/E01.mkv",
      destination: "",
      recursive: true,
      reason: "发布组错误",
      action: { id: "p-file", type: "quark_file_operation", label: "确认删除", source_label: "网盘", state: "ready" as const },
    };
    const merged = mergeAgentMessages([], { ...run, result: { ...run.result, approvals: [approval] } });
    expect(merged[0].payload?.approvals?.[0].action?.id).toBe("p-file");
    const html = renderToStaticMarkup(createElement(AgentApprovals, {
      approvals: merged[0].payload?.approvals || [],
      runId: "r2",
      confirmPending: false,
      confirmedActions: [],
      onConfirm: () => undefined,
    }));
    expect(html).toContain("小寻操作待确认");
    expect(html).toContain("确认删除");
    expect(html).toContain("/anime/E01.mkv");
    expect(html).toContain("网盘");

    const downloadApproval: AgentApproval = {
      title: "删除下载任务「Show F - 01」（保留文件）",
      operation: "delete_download",
      source: "qB 任务 abcdef123456… · Show F - 01",
      destination: "",
      recursive: false,
      action: {
        id: "p-download",
        type: "download_delete",
        label: "确认移除任务",
        source_label: "qB 下载任务 · 只移除任务记录，已下载文件保留",
        state: "ready",
      },
    };
    const downloadHtml = renderToStaticMarkup(createElement(AgentApprovals, {
      approvals: [downloadApproval],
      runId: "r3",
      confirmPending: false,
      confirmedActions: [],
      onConfirm: () => undefined,
    }));
    expect(downloadHtml).toContain("小寻操作待确认");
    expect(downloadHtml).toContain("确认移除任务");
    expect(downloadHtml).toContain("只移除任务记录");
  });
  it("extracts resource hostnames without throwing on model output", () => {
    expect(agentResourceHost("magnet:?xt=urn:btih:abc")).toBe("");
    expect(agentResourceHost("https://acg.rip/t/123")).toBe("acg.rip");
    // 无效 URL 必须降级为空串，而不是在渲染期抛异常炸掉整个会话页。
    for (const value of ["", "not a url", "://bad", "C:\\downloads\\file.torrent"]) {
      expect(agentResourceHost(value)).toBe("");
    }
  });
});

it("keeps the answer before subsequent download receipts sharing the same run", () => {
  const receipt: AgentMessage = { ...message, id: "job", content: "已提交", payload: { kind: "download_status", run_id: run.id } };
  const merged = mergeAgentMessages([message, receipt], run);
  expect(merged.map(item => item.content)).toEqual([message.content, run.result?.answer, receipt.content]);
  expect(mergeAgentMessages(merged, run)).toEqual(merged);
});
