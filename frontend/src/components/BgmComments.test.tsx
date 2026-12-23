// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { BgmComments } from "./BgmComments";

let root: Root, host: HTMLDivElement, client: QueryClient;
const commentHtml = `<div id="post_101" class="topic_post">
  <div class="avatar" style="background-image:url('//lain.bgm.tv/pic/user/l/102.jpg')"></div>
  <strong><a href="/user/102">测试用户</a></strong>
  <div class="message clearit"><p>真实正文
    <img src="/img/smiles/01.gif" loading="eager" fetchpriority="high" onerror="evil()" style="position:fixed">
    <a href="/subject/77" target="_blank">条目</a><script>evil()</script>
  </p></div></div>`;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("fetch", (input: string) => {
    const data = input.includes("/episodes?") ? { ok: true, data: [{ id: 11, type: 0, ep: 1 }] }
      : input.includes("/comments") ? { ok: true, ep_id: 11, html: commentHtml, erasable: [] }
        : { ok: true, bound: false };
    return Promise.resolve(new Response(JSON.stringify(data), { headers: { "Content-Type": "application/json" } }));
  });
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => {
  await act(async () => { root.unmount(); await Promise.resolve(); });
  client.clear(); host.remove(); vi.unstubAllGlobals();
});
async function mount(episode = 1, userId = "viewer") {
  await act(async () => {
    root.render(createElement(QueryClientProvider, { client }, createElement(BgmComments, { userId, subjectId: 77, episode })));
    await Promise.resolve();
  });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 30)); });
}

it("keeps comment avatars and body images lazy with low request priority instead of competing with playback", async () => {
  await mount();
  expect(host.querySelector("article")?.textContent).toContain("真实正文");
  const images = Array.from(host.querySelectorAll("article img"));
  expect(images).toHaveLength(2);
  for (const img of images) {
    expect(img.getAttribute("loading")).toBe("lazy");
    expect(img.getAttribute("fetchpriority")).toBe("low");
    expect(img.getAttribute("decoding")).toBe("async");
  }
});

it("retains image proxy paths and the parser's script/event removal while rendering deferred images", async () => {
  await mount();
  const content = host.querySelector(".watch-comment-content")!;
  const image = content.querySelector("img")!;
  expect(image.getAttribute("src")).toBe("/api/v1/bgm/img?u=https%3A%2F%2Fbgm.tv%2Fimg%2Fsmiles%2F01.gif");
  expect(image.hasAttribute("onerror")).toBe(false);
  expect(content.querySelector("script")).toBeNull();
  expect(content.querySelector("a")?.getAttribute("href")).toBe("https://bgm.tv/subject/77");
});

it("does not show the previous episode's comments while the next episode loads", async () => {
  let releaseSecond!: (response: Response) => void;
  vi.stubGlobal("fetch", (input: string) => {
    if (input.includes("/episodes?")) {
      return Promise.resolve(new Response(JSON.stringify({ ok: true, data: [{ id: 11, type: 0, ep: 1 }, { id: 12, type: 0, ep: 2 }] }), { headers: { "Content-Type": "application/json" } }));
    }
    if (input.includes("/bgm/ep/12/comments")) {
      return new Promise<Response>(resolve => { releaseSecond = resolve; });
    }
    const data = input.includes("/comments") ? { ok: true, ep_id: 11, html: commentHtml.replace("真实正文", "第一集评论"), erasable: [] }
      : { ok: true, bound: false };
    return Promise.resolve(new Response(JSON.stringify(data), { headers: { "Content-Type": "application/json" } }));
  });
  await mount(1);
  expect(host.textContent).toContain("第一集评论");
  await mount(2);
  expect(host.textContent).not.toContain("第一集评论");
  await act(async () => {
    releaseSecond(new Response(JSON.stringify({ ok: true, ep_id: 12, html: commentHtml.replace("真实正文", "第二集评论"), erasable: [] }), { headers: { "Content-Type": "application/json" } }));
    await new Promise(resolve => setTimeout(resolve, 30));
  });
  expect(host.textContent).toContain("第二集评论");
});

it("shows episode resolution progress instead of claiming a missing match", async () => {
  vi.stubGlobal("fetch", (input: string) => {
    if (input.includes("/episodes?")) return new Promise<Response>(() => undefined);
    return Promise.resolve(new Response(JSON.stringify({ ok: true, bound: true }), { headers: { "Content-Type": "application/json" } }));
  });
  await mount();
  expect(host.textContent).toContain("正在解析 Bangumi 分集…");
  expect(host.textContent).not.toContain("这一集暂未匹配到 Bangumi 分集。");
});

it("surfaces episode resolution failures instead of the misleading no-match note", async () => {
  vi.stubGlobal("fetch", (input: string) => {
    if (input.includes("/episodes?")) {
      return Promise.resolve(new Response(JSON.stringify({ detail: "bgm.tv 连接失败，请稍后重试" }), { status: 502, headers: { "Content-Type": "application/json" } }));
    }
    return Promise.resolve(new Response(JSON.stringify({ ok: true, bound: true }), { headers: { "Content-Type": "application/json" } }));
  });
  await mount();
  const errorNote = host.querySelector(".watch-comments-note.error");
  expect(errorNote?.textContent).toContain("分集解析失败");
  expect(errorNote?.textContent).toContain("重试");
  expect(host.textContent).toContain("分集解析失败，暂时无法发表评论。");
  expect(host.textContent).not.toContain("这一集暂未匹配到 Bangumi 分集。");
});

it("drops the TV thread and resolves only the matching special before any reply or deletion", async () => {
  await mount();
  expect(host.querySelector("article")).not.toBeNull();
  client.setQueryData(["bgm-episodes", 77], { data: [{ id: 11, ep: 1 }, { id: 12, type: 1, sort: 1, ep: 0 }] });
  act(() => {
    root.render(createElement(QueryClientProvider, { client }, createElement(BgmComments, {
      userId: "viewer", subjectId: 77, episode: 1, episodeKind: "sp",
    })));
  });
  expect(client.getQueryState(["bgm-comments", "viewer", 12, 0])).toBeDefined();
  await act(async () => {
    client.setQueryData(["bgm-episodes", 77], { data: [{ id: 11, ep: 1 }] });
    await new Promise(resolve => setTimeout(resolve, 30));
  });
  expect(host.querySelector("article")).toBeNull();
  expect(host.querySelector("textarea")).toBeNull();
});

it("drops the previous viewer's account state, draft and cached comments on a switch", async () => {
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => {
    const user = new Headers(init.headers).get("X-Expected-User-Id");
    const payload = url.includes("/episodes?") ? { data: [{ id: 11, type: 0, ep: 1 }] }
      : url.endsWith("/comments") ? { html: commentHtml.replace("真实正文", "viewer-" + user), erasable: [] }
        : { bound: user === "alpha" };
    return Promise.resolve(new Response(JSON.stringify({ ok: true, ...payload }), { headers: { "content-type": "application/json" } }));
  });
  await mount(1, "alpha");
  expect(host.querySelector("article")?.textContent).toContain("viewer-alpha");
  const input = host.querySelector("textarea")!;
  expect(input).not.toBeNull();
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(input, "draft for alpha");
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await mount(1, "beta");
  expect(host.querySelector("article")?.textContent).toContain("viewer-beta");
  expect(host.querySelector("textarea")).toBeNull();
  await mount(1, "alpha");
  expect(host.querySelector("textarea")?.value).toBe("");
});
