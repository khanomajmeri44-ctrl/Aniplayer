// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { endpoints } from "../lib/api";
import McpSettingsPanel from "./McpSettingsPanel";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let mountedRoot: Root | null = null;
let container: HTMLDivElement | null = null;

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

describe("McpSettingsPanel", () => {
  it("renders built-in GLM Coding Plan MCP card, custom server list, and add/import forms", async () => {
    vi.spyOn(endpoints, "mcpServers").mockResolvedValue({
      ok: true,
      builtin: {
        id: "glm_web_search",
        name: "GLM Coding Plan 联网搜索",
        transport: "streamable_http",
        url: "https://open.bigmodel.cn/api/mcp/web_search_prime/mcp",
        enabled: true,
        builtin: true,
        auth_token_set: false,
        has_effective_token: true,
        using_inherited_ai_key: true,
        region: "cn",
        headers: {},
        use_proxy: false,
        timeout_seconds: 25,
        effect: "read",
        allowed_tools: [],
        denied_tools: [],
        cached_tools: [{ name: "webSearchPrime", description: "GLM 联网搜索" }],
      },
      servers: [
        {
          id: "docs_mcp",
          name: "文档服务",
          transport: "sse",
          url: "https://docs.example.com/sse",
          enabled: true,
          builtin: false,
          auth_token_set: true,
          has_effective_token: true,
          using_inherited_ai_key: false,
          headers: {},
          use_proxy: false,
          timeout_seconds: 25,
          effect: "read",
          allowed_tools: [],
          denied_tools: [],
          cached_tools: [{ name: "search_docs", description: "检索文档" }],
        },
      ],
    });

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    container = document.createElement("div");
    document.body.appendChild(container);
    mountedRoot = createRoot(container);

    act(() => {
      mountedRoot!.render(
        <QueryClientProvider client={queryClient}>
          <McpSettingsPanel />
        </QueryClientProvider>,
      );
    });
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ["admin-mcp-servers"] });
      await new Promise(resolve => setTimeout(resolve, 0));
    });

    expect(container.textContent).toContain("GLM Coding Plan 联网搜索（内置 MCP）");
    expect(container.textContent).toContain("复用 AI 模型 Key");
    expect(container.textContent).toContain("文档服务");
    expect(container.textContent).toContain("search_docs");

    // Open Add MCP form and JSON import panel
    const buttons = Array.from(container.querySelectorAll("button"));
    act(() => {
      buttons.find(b => b.textContent?.includes("添加 MCP"))!.click();
    });
    expect(container.textContent).toContain("添加自定义 MCP 服务器");

    act(() => {
      buttons.find(b => b.textContent?.includes("导入 JSON"))!.click();
    });
    expect(container.textContent).toContain("导入 mcpServers JSON");
  });
});
