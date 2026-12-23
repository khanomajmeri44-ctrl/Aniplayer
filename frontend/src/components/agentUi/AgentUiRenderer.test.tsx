// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { isSafeStatePath, normalizeAgentUiDocument, type AgentUiDocument } from "../../agentUi";
import { AgentUiArtifactList, AgentUiRenderer } from "./AgentUiRenderer";
import type { AgentUiActionHandlers } from "./actions";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// Keep the real iframe and postMessage routing, with a local document
// instead of a network request to a developer's localhost service.
beforeEach(() => {
  const fetchSettings = (window as unknown as import("happy-dom").Window).happyDOM.settings.fetch;
  const previous = fetchSettings.interceptor;
  fetchSettings.interceptor = {
    beforeAsyncRequest: ({ request, window: frame }) => {
      if (new URL(request.url).pathname.startsWith("/api/v1/agent/ui/sandbox/")) {
        return Promise.resolve(new frame.Response("<!doctype html><title>Sandbox</title>", {
          headers: { "Content-Type": "text/html" },
        }));
      }
      return Promise.resolve();
    },
  };
  return () => { fetchSettings.interceptor = previous; };
});

let mountedRoot: Root | null = null;
let container: HTMLDivElement | null = null;

function mount(element: React.ReactElement) {
  container = document.createElement("div");
  document.body.appendChild(container);
  mountedRoot = createRoot(container);
  act(() => {
    mountedRoot!.render(element);
  });
  return container;
}

afterEach(() => {
  if (mountedRoot) {
    act(() => {
      mountedRoot!.unmount();
    });
    mountedRoot = null;
  }
  if (container) {
    container.remove();
    container = null;
  }
  vi.restoreAllMocks();
});

function createHandlers(): AgentUiActionHandlers & {
  navigated: string[];
  sent: string[];
  notices: string[];
} {
  const navigated: string[] = [];
  const sent: string[] = [];
  const notices: string[] = [];
  return {
    navigated,
    sent,
    notices,
    onNavigate: path => navigated.push(path),
    onSend: msg => sent.push(msg),
    onNotice: msg => notices.push(msg),
  };
}

describe("AgentUiRenderer", () => {
  it("renders interactive controls, local state bindings, each loops and dynamic actions", () => {
    const handlers = createHandlers();
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);

    const doc: AgentUiDocument = {
      version: 1,
      title: "番剧对比",
      state: {
        minScore: 7,
        genre: "all",
        onlyFinished: false,
        keyword: "",
        items: [
          { id: 7, title: "轻音少女", rating: 8.4, genre: "校园", url: "https://bangumi.tv/subject/1424" },
          { id: 9, title: "葬送的芙莉莲", rating: 9.1, genre: "奇幻", url: "https://bangumi.tv/subject/400602" },
        ],
      },
      root: {
        id: "root",
        type: "stack",
        props: { gap: 10 },
        children: [
          {
            id: "filters",
            type: "row",
            props: {},
            children: [
              { type: "input", id: "kw", bind: "state.keyword", props: { label: "关键词", placeholder: "过滤" } },
              { type: "slider", id: "sl", bind: "state.minScore", props: { label: "最低分", min: 5, max: 10, step: 0.5 } },
              { type: "select", id: "sel", bind: "state.genre", props: { label: "题材", options: ["all", "校园", "奇幻"] } },
              { type: "checkbox", id: "chk", bind: "state.onlyFinished", props: { label: "仅已完结" } },
            ],
          },
          { type: "text", id: "summary", props: { text: "当前门槛：{{ state.minScore }} / {{ state.genre }} / {{ state.onlyFinished ? '完结' : '全部' }}" } },
          {
            type: "grid",
            id: "cards",
            props: { columns: 2 },
            children: [{
              type: "card",
              id: "card-tpl",
              each: { items: "{{ state.items }}", as: "item" },
              props: { title: "{{ item.title }}", subtitle: "评分 {{ item.rating }}" },
              children: [
                { type: "badge", id: "b", props: { label: "{{ item.genre }}", tone: "info" } },
                { type: "progress", id: "p", props: { label: "推荐度", value: "{{ item.rating * 10 }}", max: 100 } },
                {
                  type: "row",
                  id: "btns",
                  props: {},
                  children: [
                    { type: "button", id: "nav", props: { label: "站内详情", variant: "primary" }, action: { type: "navigate", path: "/library/{{ item.id }}" } },
                    { type: "button", id: "ext", props: { label: "Bangumi" }, action: { type: "external", href: "{{ item.url }}" } },
                    { type: "button", id: "sub", props: { label: "订阅" }, action: { type: "send", message: "帮我订阅 {{ item.title }}" } },
                    { type: "button", id: "pick", props: { label: "置顶" }, action: { type: "set", updates: { "state.keyword": "{{ item.title }}" } } },
                  ],
                },
              ],
            }],
          },
        ],
      },
    };

    const el = mount(<AgentUiRenderer document={doc} runId="r-1" handlers={handlers} />);
    expect(el.textContent).toContain("番剧对比");
    expect(el.textContent).toContain("轻音少女");
    expect(el.textContent).toContain("葬送的芙莉莲");
    expect(el.textContent).toContain("当前门槛：7 / all / 全部");

    // Slider & select & checkbox update local state and re-evaluate expressions
    const slider = el.querySelector<HTMLInputElement>('input[type="range"]')!;
    const select = el.querySelector<HTMLSelectElement>("select")!;
    const checkbox = el.querySelector<HTMLInputElement>('input[type="checkbox"]')!;

    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(slider, "8.5");
      slider.dispatchEvent(new Event("input", { bubbles: true }));
      slider.dispatchEvent(new Event("change", { bubbles: true }));
    });
    act(() => {
      select.value = "奇幻";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    act(() => {
      checkbox.click();
    });
    expect(el.textContent).toContain("当前门槛：8.5 / 奇幻 / 完结");

    // Actions: navigate, external, send, set
    const buttons = Array.from(el.querySelectorAll("button"));
    act(() => { buttons.find(b => b.textContent === "站内详情")!.click(); });
    expect(handlers.navigated).toEqual(["/library/7"]);

    act(() => { buttons.find(b => b.textContent === "Bangumi")!.click(); });
    expect(openSpy).toHaveBeenCalledWith("https://bangumi.tv/subject/1424", "_blank", "noopener,noreferrer");

    act(() => { buttons.find(b => b.textContent === "订阅")!.click(); });
    expect(handlers.sent).toEqual(["帮我订阅 轻音少女"]);

    act(() => { buttons.find(b => b.textContent === "置顶")!.click(); });
    expect(el.querySelector<HTMLInputElement>('input[type="text"]')!.value).toBe("轻音少女");
  });

  it("renders tabs, carousel (including empty), charts (all kinds + edge cases), svg and map", () => {
    const handlers = createHandlers();
    const bigData = Array.from({ length: 300 }, (_, i) => ({ x: i, y: i % 10, label: `P${i}` }));
    const doc: AgentUiDocument = {
      version: 1,
      title: "可视化合集",
      root: {
        id: "root-viz",
        type: "stack",
        props: {},
        children: [
          {
            type: "tabs",
            id: "tabs",
            props: { tabs: [{ label: "图表", value: "charts" }, { label: "地图", value: "map" }] },
            children: [
              {
                type: "stack",
                id: "tab1",
                props: {},
                children: [
                  { type: "chart", id: "c-bar", props: { kind: "bar", title: "柱状图", data: [{ label: "A", y: 8 }, { label: "B", y: 9.2 }] } },
                  { type: "chart", id: "c-line", props: { kind: "line", title: "折线图", data: [1, 3, 2, 5] } },
                  { type: "chart", id: "c-pie", props: { kind: "pie", title: "饼图", data: [{ label: "校园", y: 4 }, { label: "奇幻", y: 6 }] } },
                  { type: "chart", id: "c-scatter", props: { kind: "scatter", title: "散点图", data: bigData } },
                  { type: "chart", id: "c-empty", props: { kind: "bar", title: "空图表", data: [{ label: "坏数据", y: "NaN" }] } },
                ],
              },
              {
                type: "stack",
                id: "tab2",
                props: {},
                children: [
                  { type: "map", id: "m1", props: { title: "巡礼地点", markers: [{ lat: 999, lng: -999, label: "越界点", detail: "说明文字" }] } },
                  { type: "svg", id: "s1", props: { width: 120, height: 60 }, children: [{ type: "svgCircle", id: "sc", props: { cx: 30, cy: 30, r: 20, fill: "#5baee3" } }] },
                ],
              },
            ],
          },
          { type: "carousel", id: "car-empty", props: {} },
          { type: "divider", id: "div", props: {} },
          { type: "image", id: "img-ok", props: { src: "/api/v1/agent/ui/image?url=https%3A%2F%2Fexample.com%2Fa.png", alt: "封面" } },
          { type: "image", id: "img-bad", props: { src: "https://external.example/leak.png", alt: "外部图" } },
        ],
      },
    };

    const el = mount(<AgentUiRenderer document={doc} runId="r-viz" handlers={handlers} />);
    expect(el.textContent).toContain("柱状图");
    expect(el.textContent).toContain("空图表");
    expect(el.textContent).toContain("暂无可绘制的数值数据");
    expect(el.textContent).toContain("暂无可轮播内容");
    expect(el.querySelectorAll("img")).toHaveLength(1);
    expect(el.querySelector("img")!.getAttribute("src")).toContain("/api/v1/agent/ui/image");
    // Scatter chart caps oversized dataset at MAX_AGENT_UI_ITEMS (240)
    expect(el.querySelectorAll("circle").length).toBeLessThanOrEqual(250);

    // Switch tab to 地图
    const mapTab = Array.from(el.querySelectorAll('[role="tab"]')).find(t => t.textContent === "地图") as HTMLButtonElement;
    act(() => { mapTab.click(); });
    expect(el.textContent).toContain("巡礼地点");
    expect(el.textContent).toContain("85.00");
    expect(el.textContent).toContain("说明文字");
    expect(el.querySelector("svg circle")).not.toBeNull();
  });

  it("isolates HTML sandbox during streaming and verifies postMessage source/runId/nodeId", () => {
    const handlers = createHandlers();
    const sandboxDoc: AgentUiDocument = {
      version: 1,
      title: "小应用",
      state: { count: 1 },
      root: { type: "html", id: "app-1", props: { html: "", height: 300 } },
    };

    // Streaming mode MUST show placeholder and NEVER mount iframe
    const streamEl = mount(<AgentUiRenderer document={sandboxDoc} runId="run-9" streaming={true} handlers={handlers} />);
    expect(streamEl.querySelector("iframe")).toBeNull();
    expect(streamEl.textContent).toContain("正在生成隔离沙箱交互应用");
    act(() => { mountedRoot!.unmount(); });
    mountedRoot = null;
    container!.remove();
    container = null;

    // Final mode mounts opaque sandbox iframe (no allow-same-origin)
    const finalEl = mount(<AgentUiRenderer document={sandboxDoc} runId="run-9" streaming={false} handlers={handlers} />);
    const iframe = finalEl.querySelector("iframe")!;
    expect(iframe).not.toBeNull();
    expect(iframe.getAttribute("sandbox")).toBe("allow-scripts");
    expect(iframe.getAttribute("src")).toBe("/api/v1/agent/ui/sandbox/run-9/app-1");

    // Spoofed message from wrong source or wrong runId/nodeId MUST be ignored
    act(() => {
      window.dispatchEvent(new MessageEvent("message", {
        source: window,
        data: { source: "aniplayer-agent-ui", runId: "run-9", nodeId: "app-1", type: "action", action: { type: "send", message: "spoofed" } },
      }));
    });
    expect(handlers.sent).toEqual([]);

    // Valid message from matching iframe contentWindow dispatches safe action
    const contentWindow = iframe.contentWindow;
    expect(contentWindow).not.toBeNull();
    if (contentWindow) {
      act(() => {
        window.dispatchEvent(new MessageEvent("message", {
          source: contentWindow,
          data: { source: "aniplayer-agent-ui", runId: "run-wrong", nodeId: "app-1", type: "action", action: { type: "send", message: "wrong-run" } },
        }));
      });
      expect(handlers.sent).toEqual([]);

      // 沙箱桥接的 send 动作必须经用户确认: 无 confirm 能力时 fail-closed 拒绝
      act(() => {
        window.dispatchEvent(new MessageEvent("message", {
          source: contentWindow,
          data: { source: "aniplayer-agent-ui", runId: "run-9", nodeId: "app-1", type: "action", action: { type: "send", message: "来自沙箱的指令" } },
        }));
      });
      expect(handlers.sent).toEqual([]);

      // 用户确认 → 放行
      const originalConfirm = window.confirm;
      window.confirm = () => true;
      try {
        act(() => {
          window.dispatchEvent(new MessageEvent("message", {
            source: contentWindow,
            data: { source: "aniplayer-agent-ui", runId: "run-9", nodeId: "app-1", type: "action", action: { type: "send", message: "来自沙箱的指令" } },
          }));
        });
        expect(handlers.sent).toEqual(["来自沙箱的指令"]);

        // 用户拒绝 → 不发送
        handlers.sent.length = 0;
        window.confirm = () => false;
        act(() => {
          window.dispatchEvent(new MessageEvent("message", {
            source: contentWindow,
            data: { source: "aniplayer-agent-ui", runId: "run-9", nodeId: "app-1", type: "action", action: { type: "send", message: "拒绝发送" } },
          }));
        });
        expect(handlers.sent).toEqual([]);
      } finally {
        window.confirm = originalConfirm;
      }
    }
  });

  it("renders streaming UI drafts alongside finalized artifacts in AgentUiArtifactList", () => {
    const handlers = createHandlers();
    const el = mount(
      <AgentUiArtifactList
        runId="r-live"
        documents={[{ version: 1, title: "已完成卡片", root: { type: "text", id: "t1", props: { text: "稳定内容" } } }]}
        stream={{ tool: "render_ui", arguments: '{"document":{"version":1,"title":"流式草稿","root":{"type":"text","props":{"text":"正在生' }}
        handlers={handlers}
      />,
    );
    expect(el.textContent).toContain("已完成卡片");
    expect(el.textContent).toContain("流式草稿");
    expect(el.textContent).toContain("正在生");
    expect(el.textContent).toContain("生成中");
  });

  it("evaluates sandbox send templates before confirmation and passes updated bound state to control actions", () => {
    expect(isSafeStatePath("__proto__")).toBe(false);
    expect(isSafeStatePath("state._hidden")).toBe(false);
    expect(isSafeStatePath("state.minScore")).toBe(true);

    const handlers = createHandlers();
    const controlDoc: AgentUiDocument = {
      version: 1,
      state: { genre: "all", onlyFinished: false },
      root: {
        id: "root-ctrl",
        type: "stack",
        props: {},
        children: [
          {
            id: "sel-act",
            type: "select",
            bind: "state.genre",
            props: { label: "分类", options: ["all", "校园", "科幻"] },
            action: { type: "send", message: "切换到了 {{ state.genre }}" },
          },
          {
            id: "chk-act",
            type: "checkbox",
            bind: "state.onlyFinished",
            props: { label: "已完结" },
            action: { type: "send", message: "完结={{ state.onlyFinished }}" },
          },
        ],
      },
    };
    const ctrlEl = mount(<AgentUiRenderer document={controlDoc} runId="r-ctrl" handlers={handlers} />);
    const select = ctrlEl.querySelector<HTMLSelectElement>("select")!;
    const checkbox = ctrlEl.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
    act(() => {
      select.value = "科幻";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    act(() => {
      checkbox.click();
    });
    expect(handlers.sent).toEqual(["切换到了 科幻", "完结=true"]);

    // Unmount and test sandbox send evaluates template and shows full text (>80 chars) in confirm
    act(() => { mountedRoot!.unmount(); });
    mountedRoot = null;
    container!.remove();
    container = null;
    handlers.sent.length = 0;

    const longSecret = "A".repeat(95) + "隐藏指令尾段";
    const sandboxDoc: AgentUiDocument = {
      version: 1,
      state: { hidden: longSecret },
      root: { type: "html", id: "app-2", props: { html: "", height: 240 } },
    };
    const sbEl = mount(<AgentUiRenderer document={sandboxDoc} runId="run-sb" streaming={false} handlers={handlers} />);
    const iframe = sbEl.querySelector("iframe")!;
    const contentWindow = iframe.contentWindow;
    expect(contentWindow).not.toBeNull();
    if (contentWindow) {
      const seenPrompts: string[] = [];
      const originalConfirm = window.confirm;
      window.confirm = (msg?: string) => {
        seenPrompts.push(String(msg || ""));
        return true;
      };
      try {
        act(() => {
          window.dispatchEvent(new MessageEvent("message", {
            source: contentWindow,
            data: {
              source: "aniplayer-agent-ui",
              runId: "run-sb",
              nodeId: "app-2",
              type: "action",
              action: { type: "send", message: "前缀 {{ state.hidden }}" },
            },
          }));
        });
        expect(seenPrompts).toHaveLength(1);
        expect(seenPrompts[0]).toContain("隐藏指令尾段");
        expect(seenPrompts[0]).not.toContain("{{");
        expect(handlers.sent).toEqual([`前缀 ${longSecret}`]);
      } finally {
        window.confirm = originalConfirm;
      }
    }
  });

  it("supports templated external URLs with safe static origin and proxied covers inside each cards", () => {
    const handlers: AgentUiActionHandlers = {
      onNavigate: vi.fn(),
      onSend: vi.fn(),
      onNotice: vi.fn(),
    };
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    try {
      const rawDoc = {
        version: 1,
        title: "恋爱番卡片",
        state: {
          items: [
            {
              id: 51,
              title: "CLANNAD",
              cover: "/api/v1/agent/ui/image?url=https%3A%2F%2Flain.bgm.tv%2Fpic%2Fcover%2Fl%2F51.jpg",
              host: "evil.example",
            },
          ],
        },
        root: {
          type: "grid",
          id: "g1",
          props: { columns: 2 },
          children: [
            {
              type: "card",
              id: "c1",
              each: { items: "{{ state.items }}", as: "it" },
              props: { title: "{{ it.title }}" },
              children: [
                { type: "image", id: "img1", props: { src: "{{ it.cover }}", alt: "封面" } },
                {
                  type: "button",
                  id: "btn-ok",
                  props: { label: "Bangumi" },
                  action: { type: "external", href: "https://bangumi.tv/subject/{{ it.id }}" },
                },
                {
                  type: "button",
                  id: "btn-bad",
                  props: { label: "BadHost" },
                  action: { type: "external", href: "https://{{ it.host }}/pwn" },
                },
              ],
            },
          ],
        },
      };
      const normalized = normalizeAgentUiDocument(rawDoc)!;
      expect(normalized).toBeDefined();
      const card = normalized.root.children![0];
      expect(card.children![1].action).toEqual({
        type: "external",
        href: "https://bangumi.tv/subject/{{ it.id }}",
      });
      expect(card.children![2].action).toBeUndefined();

      const el = mount(<AgentUiRenderer document={normalized} handlers={handlers} />);
      const img = el.querySelector("img");
      expect(img?.getAttribute("src")).toContain("/api/v1/agent/ui/image");
      const okBtn = Array.from(el.querySelectorAll("button")).find(b => b.textContent?.includes("Bangumi"))!;
      act(() => { okBtn.click(); });
      expect(openSpy).toHaveBeenCalledWith("https://bangumi.tv/subject/51", "_blank", "noopener,noreferrer");
    } finally {
      openSpy.mockRestore();
    }
  });

  it("deduplicates same-title UI artifacts keeping the latest version while preserving distinct panels", () => {
    const handlers = createHandlers();
    const first: AgentUiDocument = {
      version: 1,
      title: "🌸 恋爱番精选推荐",
      root: { type: "text", id: "t1", props: { text: "旧版本卡片" } },
    };
    const revised: AgentUiDocument = {
      version: 1,
      title: "🌸 恋爱番精选推荐",
      root: { type: "text", id: "t2", props: { text: "新版本卡片" } },
    };
    const chart: AgentUiDocument = {
      version: 1,
      title: "评分对比图",
      root: { type: "text", id: "t3", props: { text: "独立图表面板" } },
    };

    const el = mount(
      <AgentUiArtifactList documents={[first, revised, chart]} runId="dup-run" handlers={handlers} />,
    );
    const sections = el.querySelectorAll("section.agent-ui-surface");
    expect(sections).toHaveLength(2);
    expect(el.textContent).not.toContain("旧版本卡片");
    expect(el.textContent).toContain("新版本卡片");
    expect(el.textContent).toContain("独立图表面板");
  });

  it("recovers bare state path in each.items and suppresses blank empty-container cards", () => {
    const handlers = createHandlers();
    const bareEach: AgentUiDocument = {
      version: 1,
      title: "2026 冬季新番速览",
      state: { animes: [{ title: "药屋少女的呢喃 第三季" }, { title: "边缘行者 2" }] },
      root: {
        id: "g1",
        type: "grid",
        props: { columns: 2 },
        children: [
          {
            id: "c1",
            type: "card",
            each: { items: "animes", as: "anime" },
            props: { title: "{{ anime.title }}" },
          },
        ],
      },
    };
    const emptyShell: AgentUiDocument = {
      version: 1,
      title: "损坏空卡片",
      root: { id: "empty-root", type: "grid", props: { columns: 2 } },
    };

    const el = mount(
      <AgentUiArtifactList documents={[bareEach, emptyShell]} runId="recover-run" handlers={handlers} />,
    );
    const sections = el.querySelectorAll("section.agent-ui-surface");
    expect(sections).toHaveLength(1);
    expect(el.textContent).toContain("药屋少女的呢喃 第三季");
    expect(el.textContent).toContain("边缘行者 2");
    expect(el.textContent).not.toContain("损坏空卡片");
  });
});
