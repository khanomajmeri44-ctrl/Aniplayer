// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { endpoints } from "../lib/api";
import { AgentMemoryModal } from "./AgentMemoryModal";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let mountedRoot: Root | null = null;
let container: HTMLDivElement | null = null;

function setNativeValue(element: HTMLInputElement | HTMLSelectElement, value: string) {
  const proto = element instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  const desc = Object.getOwnPropertyDescriptor(proto, "value");
  const setter = desc ? (Reflect.get(desc, "set") as ((this: Element, next: string) => void) | undefined) : undefined;
  if (typeof setter === "function") {
    Reflect.apply(setter, element, [value]);
  } else {
    element.value = value;
  }
}

async function flushUi() {
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 0));
  });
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

describe("AgentMemoryModal", () => {
  it("lists, creates, deletes, and clears per-user cross-session memories", async () => {
    const initialEntry = {
      id: "mem_0001",
      category: "preference",
      content: "优先简体中文字幕与 1080p 片源",
      created_at: 1700000000,
      updated_at: 1700000000,
    };
    const addedEntry = {
      id: "mem_0002",
      category: "taste",
      content: "偏爱慢节奏治愈系与校园日常",
      created_at: 1700000100,
      updated_at: 1700000100,
    };

    vi.spyOn(endpoints, "agentUserMemory").mockResolvedValue({
      ok: true,
      entries: [initialEntry],
      limit: 40,
      max_content_chars: 180,
      categories: { preference: "偏好", taste: "口味", goal: "追番计划", fact: "个人约定", context: "跨会话结论" },
    });
    const addSpy = vi.spyOn(endpoints, "addAgentUserMemory").mockResolvedValue({
      ok: true,
      entry: addedEntry,
      entries: [addedEntry, initialEntry],
      limit: 40,
      max_content_chars: 180,
    });
    const deleteSpy = vi.spyOn(endpoints, "deleteAgentUserMemory").mockResolvedValue({
      ok: true,
      entries: [addedEntry],
      limit: 40,
      max_content_chars: 180,
    });
    const clearSpy = vi.spyOn(endpoints, "clearAgentUserMemory").mockResolvedValue({
      ok: true,
      entries: [],
      limit: 40,
      max_content_chars: 180,
    });

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    container = document.createElement("div");
    document.body.appendChild(container);
    mountedRoot = createRoot(container);

    act(() => {
      mountedRoot!.render(
        <QueryClientProvider client={queryClient}>
          <AgentMemoryModal open={true} onClose={() => undefined} />
        </QueryClientProvider>,
      );
    });
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ["agent-user-memory"] });
    });
    await flushUi();

    expect(container.textContent).toContain("我的跨会话记忆");
    expect(container.textContent).toContain("1 / 40");
    expect(container.textContent).toContain(initialEntry.content);

    // Add a new memory via form.
    const select = container.querySelector("select")!;
    const input = container.querySelector("input")!;
    const form = container.querySelector("form")!;
    act(() => {
      setNativeValue(select, "taste");
      select.dispatchEvent(new Event("change", { bubbles: true }));
      setNativeValue(input, addedEntry.content);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    act(() => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await flushUi();

    expect(addSpy).toHaveBeenCalledWith({ content: addedEntry.content, category: "taste" });
    expect(container.textContent).toContain("2 / 40");
    expect(container.textContent).toContain(addedEntry.content);

    // Delete initial memory entry.
    const deleteBtn = container.querySelector(`button[aria-label="删除记忆：${initialEntry.content}"]`) as HTMLButtonElement;
    act(() => {
      deleteBtn.click();
    });
    await flushUi();
    expect(deleteSpy).toHaveBeenCalledWith("mem_0001");
    expect(container.textContent).not.toContain(initialEntry.content);

    // Two-step clear all.
    const clearTrigger = Array.from(container.querySelectorAll("button")).find(b => b.textContent === "清空全部")!;
    act(() => {
      clearTrigger.click();
    });
    const clearConfirm = Array.from(container.querySelectorAll("button")).find(b => b.textContent === "确认清空全部")!;
    act(() => {
      clearConfirm.click();
    });
    await flushUi();
    expect(clearSpy).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain("还没有保存个人长期记忆");
  });
});
