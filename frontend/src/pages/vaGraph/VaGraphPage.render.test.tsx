// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { VoiceGraphPayload } from "../../types";
import VaGraphPage from "./VaGraphPage";

const json = (value: unknown) => new Response(JSON.stringify(value), { status: 200, headers: { "content-type": "application/json" } });

const graphPayload: VoiceGraphPayload = {
  ok: true,
  state: "ready",
  subject_count: 2,
  library_subjects: 3,
  total_nodes: 2,
  nodes: [
    { id: 1, name: "声优甲", name_original: "Alice", avatar: "/api/v1/media/image?purpose=bangumi&url=a", works: 2, lead_roles: 1, top_works: [100] },
    { id: 2, name: "声优乙", name_original: "Bob", avatar: "", works: 2, lead_roles: 0, top_works: [100, 200] },
  ],
  edges: [{ a: 1, b: 2, weight: 2, subjects: [100, 200] }],
  subjects: {
    "100": { id: 100, title: "作品一", cover: "" },
    "200": { id: 200, title: "作品二", cover: "" },
  },
};

let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let requestUrls: string[];

const renderPage = async () => {
  await act(async () => {
    root.render(createElement(QueryClientProvider, { client },
      createElement(MemoryRouter, null, createElement(VaGraphPage))));
    await Promise.resolve();
  });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  requestUrls = [];
  vi.stubGlobal("fetch", (input: string | URL) => {
    const url = String(input);
    requestUrls.push(url);
    if (url.includes("/api/v1/voice-graph")) return Promise.resolve(json(graphPayload));
    if (url.includes("/api/v1/people/")) {
      return Promise.resolve(json({
        ok: true,
        state: "ready",
        person: { id: 1, name: "Alice", name_cn: "声优甲", summary: "", avatar: "", kind: "voice_actor" },
        items: [{ subject_id: 100, title: "作品一", local_bangumi_id: 100 }],
      }));
    }
    return Promise.resolve(json({ ok: true, items: [] }));
  });
});
afterEach(async () => {
  await act(async () => {
    client.clear();
    root.unmount();
    await Promise.resolve();
  });
  host.remove();
  localStorage.clear();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

const setInputValue = (input: HTMLInputElement, value: string) => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
};

describe("va graph page", () => {
  it("renders heading, toolbar and graph nodes/edges from the payload", async () => {
    await renderPage();
    expect(host.querySelector(".va-graph-page h1")?.textContent).toContain("声优关系图");
    expect(host.querySelectorAll(".va-node").length).toBe(2);
    expect(host.querySelectorAll(".va-edge").length).toBe(1);
    expect(requestUrls.some((url) => url.includes("/api/v1/voice-graph"))).toBe(true);
    expect(host.querySelector(".va-visible-slider")?.textContent).toContain("2");
  });

  it("links each shared work to its own installment", async () => {
    await renderPage();
    await act(async () => {
      host.querySelector(".va-edge-hit")!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    const targets = Array.from(host.querySelectorAll(".va-edge-work-card"), card => card.getAttribute("data-middle-href"));
    expect(targets.sort()).toEqual(["/library/100?view=installment", "/library/200?view=installment"]);
  });

  it("search selects a node and opens the detail panel with co-stars and works", async () => {
    await renderPage();
    const input = host.querySelector<HTMLInputElement>(".va-graph-search input")!;
    await act(async () => { setInputValue(input, "Alice"); await Promise.resolve(); });
    const form = host.querySelector<HTMLFormElement>(".va-graph-search")!;
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
    const panel = host.querySelector(".va-detail-panel");
    expect(panel).toBeTruthy();
    expect(panel!.textContent).toContain("声优甲");
    expect(panel!.textContent).toContain("共同出演");
    expect(panel!.textContent).toContain("声优乙");
    expect(requestUrls.some((url) => url.includes("/api/v1/people/1/works"))).toBe(true);
    expect(document.body.textContent).toContain("作品一");
  });

  it("shows the warming empty state when there is no cast cache", async () => {
    vi.stubGlobal("fetch", (input: string | URL) => {
      const url = String(input);
      requestUrls.push(url);
      if (url.includes("/api/v1/voice-graph")) {
        return Promise.resolve(json({ ...graphPayload, state: "warming", nodes: [], edges: [], subjects: {}, total_nodes: 0, subject_count: 0 }));
      }
      return Promise.resolve(json({ ok: true, items: [] }));
    });
    await renderPage();
    expect(host.textContent).toContain("声优数据预热中");
    expect(host.querySelector(".va-node")).toBeNull();
  });
});
