// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type { User } from "../types";
import AgentPage from "./AgentPage";

vi.mock("../lib/agentImages", async importOriginal => ({
  ...await importOriginal<typeof import("../lib/agentImages")>(),
  compressAgentImage: (file: File) => Promise.resolve("data:image/png;base64," + file.name),
}));

it("isolates users and drafts, and retries only the identical image request", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const posts: { images: string[]; client_action_key: string }[] = [];
  const thread = { id: "chat", title: "私有会话", updated_at: 1 };
  let account = "first";
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("fetch", async (url: string, options?: RequestInit) => {
    await Promise.resolve();
    if (url === "/api/v1/discover/ai-search" && typeof options?.body === "string") {
      posts.push(JSON.parse(options.body));
      return Response.json({ detail: "失败" }, { status: 400 });
    }
    if (account !== "first") return Response.json({ threads: [], messages: [], runs: [], jobs: [] });
    return Response.json({ ok: true, thread, threads: [thread], messages: [], capable: true, jobs: [],
      runs: [{ id: "other", thread_id: "parallel", status: "planning" }], remaining: 777, used: 33 });
  });
  async function step(action: () => void) {
    await act(async () => { action(); await new Promise(resolve => setTimeout(resolve, 10)); });
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  }
  function render() {
    const user: User = { id: account, username: account, role: "user", enabled: true, permissions: ["agent.use"], is_admin: false };
    root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/agent?thread=chat"]}>
      <AgentPage user={user} onPreferences={() => {}} />
    </MemoryRouter></QueryClientProvider>);
  }
  function attach(name: string) {
    const input = host.querySelector<HTMLInputElement>('input[type="file"]')!;
    Object.defineProperty(input, "files", { configurable: true, value: [new File(["a"], name, { type: "image/png" })] });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const send = () => host.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  try {
    await step(render);
    expect(host.textContent).toContain("777");
    await step(() => attach("AAAA"));
    await step(send);
    await step(send);
    expect(posts).toHaveLength(2);
    expect(posts[1]).toEqual(posts[0]);
    await step(() => host.querySelector<HTMLButtonElement>(".agent-image-chip button")!.click());
    await step(() => attach("BBBB"));
    await step(send);
    expect(posts[2].images).toEqual(["data:image/png;base64,BBBB"]);
    expect(posts[2].client_action_key).not.toBe(posts[1].client_action_key);
    await step(() => host.querySelector<HTMLButtonElement>('button[aria-label="新对话"]')!.click());
    expect(host.querySelector(".agent-image-chip")).toBeNull();
    expect(host.textContent).toContain("私有会话");
    account = "second";
    await step(render);
    expect(host.textContent).not.toContain("私有会话");
    expect(host.textContent).not.toContain("777");
  } finally {
    await act(async () => { root.unmount(); await Promise.resolve(); });
    client.clear();
    host.remove();
    vi.unstubAllGlobals();
  }
});
