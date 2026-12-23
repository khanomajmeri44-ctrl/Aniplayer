// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { usePreferencePatches } from "../lib/preferencePatch";
import type { User } from "../types";
import AgentPage from "./AgentPage";

async function withAgent(path: string, verify: (host: HTMLElement, received: unknown[]) => Promise<void>) {
  const user: User = {
    id: "u1", username: "viewer", role: "user", enabled: true, permissions: ["agent.use"], is_admin: false,
  };
  const thread = { id: "chat", title: "主题示例", state: "active", created_at: 1, updated_at: 1 };
  const messages = [
    {
      id: "theme", thread_id: thread.id, role: "assistant", created_at: 1, citations: [],
      content: '{"name":"星夜","primary":"#6e7be2","font":"yozai"}',
    },
    {
      id: "magnet-msg", thread_id: thread.id, role: "assistant", created_at: 2, citations: [],
      content: "试种无做种，可复制磁力走夸克离线：\n```\nmagnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Show+01-12\n```",
      payload: {
        stages: [{ text: "已核验全季合集范围" }, { text: "已完成多源试种" }],
        log: [{ kind: "search", text: "搜索全季资源" }],
        model_used: "gpt-test",
      },
    },
  ];
  const received: unknown[] = [];
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("fetch", (url: string, options?: RequestInit) => {
    if (url === "/api/v1/preferences" && options?.method === "PATCH" && typeof options.body === "string") {
      received.push(JSON.parse(options.body));
    }
    const payload = url === "/api/v1/agent/threads/chat" ? { thread, messages }
      : { threads: [thread], runs: [], jobs: [], preferences: { ui_font: "yozai" } };
    return Promise.resolve(new Response(JSON.stringify({ ok: true, ...payload }), {
      headers: { "Content-Type": "application/json" },
    }));
  });
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  function Page() {
    const { updatePrefs } = usePreferencePatches(user.id);
    return <AgentPage user={user} onPreferences={updatePrefs} />;
  }
  try {
    await act(async () => {
      root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}>
        <Page />
      </MemoryRouter></QueryClientProvider>);
      await Promise.resolve();
    });
    await act(async () => {
      await new Promise<void>((resolve) => window.setTimeout(resolve, 10));
    });
    await verify(host, received);
  } finally {
    await act(async () => { root.unmount(); await Promise.resolve(); });
    client.clear();
    host.remove();
    localStorage.clear();
    vi.unstubAllGlobals();
  }
}

it("saves a chat theme's UI font for the signed-in account", async () => {
  await withAgent("/agent?thread=chat", async (host, received) => {
    const apply = host.querySelector<HTMLButtonElement>(".chat-theme-apply button");
    expect(apply?.textContent).toBe("应用主题");
    await act(async () => { apply?.click(); await Promise.resolve(); });
    expect(received).toEqual([{ ui_font: "yozai", expected_user_id: "u1" }]);
    expect(host.querySelector(".chat-theme-done")?.textContent).toBe("主题已应用");
  });
});

it("contains focus in mobile history and restores it after clearing a search and closing", async () => {
  await withAgent("/agent", async (host) => {
    const open = host.querySelector<HTMLButtonElement>(".agent-history-button");
    await act(async () => { open?.click(); await Promise.resolve(); });
    const drawer = host.querySelector('[role="dialog"][aria-label="历史会话"]');
    expect(drawer?.getAttribute("aria-modal")).toBe("true");
    expect(host.querySelector(".agent-chat-main")?.hasAttribute("inert")).toBe(true);

    const search = drawer?.querySelector<HTMLInputElement>('input[type="search"]');
    expect(search).toBeTruthy();
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(search, "没有这个会话");
      search?.dispatchEvent(new Event("input", { bubbles: true }));
      await Promise.resolve();
    });
    expect(drawer?.textContent).toContain("没有匹配的会话");
    const clear = drawer?.querySelector<HTMLButtonElement>('[aria-label="清除搜索"]');
    await act(async () => { clear?.click(); await Promise.resolve(); });
    expect(document.activeElement).toBe(search);
    expect(drawer?.textContent).toContain("主题示例");

    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
      await Promise.resolve();
    });
    expect(host.querySelector(".agent-chat-main")?.hasAttribute("inert")).toBe(false);
    expect(open?.getAttribute("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(open);
  });
});

it("renders magnet quick-copy button and compact collapsed stage/process pills in meta bar", async () => {
  await withAgent("/agent?thread=chat", async (host) => {
    const resourceBtn = host.querySelector<HTMLButtonElement>(".chat-resource-copy-btn");
    expect(resourceBtn?.textContent).toContain("复制磁力链接");
    expect(resourceBtn?.textContent).toContain("Show 01-12");

    const codeCopy = host.querySelector<HTMLButtonElement>(".agent-code-copy");
    expect(codeCopy?.textContent).toContain("复制磁力");

    const metaBar = host.querySelector(".agent-meta-bar");
    expect(metaBar).toBeTruthy();
    const pills = [...host.querySelectorAll<HTMLDetailsElement>(".agent-meta-bar .agent-process-pill")];
    expect(pills).toHaveLength(2);
    expect(pills.every((el) => !el.open)).toBe(true);
    expect(pills[0].querySelector("summary")?.textContent).toBe("阶段结论 · 2");
    expect(pills[1].querySelector("summary")?.textContent).toBe("检索过程");

    await act(async () => {
      pills[0].querySelector("summary")?.click();
      await Promise.resolve();
    });
    expect(pills[0].open).toBe(true);
  });
});

it("allows mid-run steering interjection and displays live stage outcomes", async () => {
  const user: User = {
    id: "u1", username: "viewer", role: "user", enabled: true, permissions: ["agent.use"], is_admin: false,
  };
  const thread = { id: "live-chat", title: "找番", state: "active", created_at: 1, updated_at: 1 };
  const liveRun = {
    id: "run-live",
    thread_id: thread.id,
    status: "researching",
    mode: "autonomous",
    query: "推荐恋爱番",
    created_at: 1,
    updated_at: 2,
    result: {
      log: [
        { kind: "stage", text: "阶段 1 · 已筛出《跃动青春》《堀与宫村》，继续核对片库。" },
      ],
    },
  };
  const interjectCalls: { url: string; body: unknown }[] = [];
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("fetch", (url: string, options?: RequestInit) => {
    if (url.endsWith("/interject") && options?.method === "POST") {
      const body = JSON.parse(typeof options.body === "string" ? options.body : "{}") as { content: string };
      interjectCalls.push({ url, body });
      return Promise.resolve(new Response(JSON.stringify({
        ok: true,
        message: { id: "m-steer", thread_id: thread.id, role: "user", content: body.content, created_at: 3, citations: [] },
        run: {
          ...liveRun,
          result: {
            log: [
              ...liveRun.result.log,
              { kind: "steering", text: `收到插话，准备调整方向：${body.content}` },
            ],
          },
        },
      }), { headers: { "Content-Type": "application/json" } }));
    }
    const payload = url === `/api/v1/agent/threads/${thread.id}`
      ? { thread, messages: [], latest_run: liveRun }
      : url === `/api/v1/agent/runs/${liveRun.id}`
        ? { run: liveRun }
        : { threads: [thread], runs: [liveRun], jobs: [], preferences: {} };
    return Promise.resolve(new Response(JSON.stringify({ ok: true, ...payload }), {
      headers: { "Content-Type": "application/json" },
    }));
  });
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  try {
    await act(async () => {
      root.render(
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={[`/agent?thread=${thread.id}`]}>
            <AgentPage user={user} onPreferences={() => {}} />
          </MemoryRouter>
        </QueryClientProvider>,
      );
      await Promise.resolve();
    });
    await act(async () => {
      await new Promise<void>((resolve) => window.setTimeout(resolve, 15));
    });

    const stageList = host.querySelector(".agent-live-stages");
    expect(stageList?.textContent).toContain("已筛出《跃动青春》");

    const textarea = host.querySelector<HTMLTextAreaElement>('textarea[aria-label="发送给小寻"]');
    expect(textarea?.disabled).toBe(false);
    expect(textarea?.placeholder).toContain("插话");

    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set?.call(textarea, "只要已完结的");
      textarea?.dispatchEvent(new Event("input", { bubbles: true }));
      await Promise.resolve();
    });

    const steerBtn = host.querySelector<HTMLButtonElement>('button[aria-label="插话调整方向"]');
    expect(steerBtn).toBeTruthy();
    await act(async () => {
      steerBtn?.click();
      await Promise.resolve();
    });
    await act(async () => {
      await new Promise<void>((resolve) => window.setTimeout(resolve, 10));
    });

    expect(interjectCalls).toEqual([
      { url: "/api/v1/agent/runs/run-live/interject", body: { content: "只要已完结的" } },
    ]);
  } finally {
    await act(async () => { root.unmount(); await Promise.resolve(); });
    client.clear();
    host.remove();
    localStorage.clear();
    vi.unstubAllGlobals();
  }
});
