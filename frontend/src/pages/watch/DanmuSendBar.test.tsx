// @vitest-environment happy-dom
import { act, useState, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { bumpSessionEpoch } from "../../lib/sessionEpoch";
import { ApiError, endpoints } from "../../lib/api";
import DanmuSendBar, { DANMU_COLORS, DanmuStyles } from "./DanmuSendBar";
import WatchDanmuControls from "./WatchDanmuControls";
import type { MenuName } from "./useWatchPlayerInteractions";
import { useWatchDanmuSend } from "./useWatchDanmuSend";

let root: Root, host: HTMLDivElement, client: QueryClient;

const media = { bangumi_id: 32, episode: 21, file: 0, episode_kind: "tv" as const };

function Composer({ kind = "tv", episode = 21, file = 0, allowed = true }:
  { kind?: "tv" | "sp"; episode?: number; file?: number; allowed?: boolean }) {
  const composer = useWatchDanmuSend({ identity: `test:${episode}:${file}:${kind}`, account: "test", allowed,
    media: { ...media, episode, file, episode_kind: kind }, position: () => 74.5 });
  return <><DanmuSendBar composer={composer} onLogin={() => undefined} /><DanmuStyles composer={composer} /></>;
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.spyOn(endpoints, "danmuPlayMatch").mockResolvedValue({ ok: true, episodeId: 123, cached: false });
  vi.spyOn(endpoints, "danmuPlaySend").mockResolvedValue({ ok: true, sent: true });
});

afterEach(() => {
  act(() => { root.unmount(); });
  client.clear();
  host.remove();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function render(loggedIn = true, component: ReactNode = <Composer />) {
  client.setQueryData(["danmu-play-status", "test"], { ok: true, logged_in: loggedIn });
  await act(() => {
    root.render(<QueryClientProvider client={client}>{component}</QueryClientProvider>);
    return Promise.resolve();
  });
}

const input = () => host.querySelector<HTMLInputElement>(".danmu-send-input")!;
const sendButton = () => host.querySelector<HTMLButtonElement>(".danmu-send-button")!;

function setInput(value: string) {
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input(), value);
    input().dispatchEvent(new Event("input", { bubbles: true }));
  });
}

it("renders three positions and eight standard colors outside the form", async () => {
  await render();
  expect(input()).toBeTruthy();
  expect(host.querySelector("form")?.querySelector(".danmu-send-options")).toBeNull();
  expect(host.querySelectorAll(".danmu-send-modes button")).toHaveLength(3);
  expect(host.querySelectorAll(".danmu-send-colors button")).toHaveLength(DANMU_COLORS.length);
});

it("shows a login action instead of the send form when logged out", async () => {
  await render(false);
  expect(input()).toBeNull();
  expect(sendButton()).toBeNull();
  expect(host.querySelector("button")?.textContent).toBe("点我登陆发弹幕～");
  expect(endpoints.danmuPlaySend).not.toHaveBeenCalled();
});

it("sends the chosen position and color, then clears the successfully sent draft", async () => {
  await render();
  setInput("  名场面 +1 ");
  act(() => {
    host.querySelector<HTMLButtonElement>('[aria-label="顶部"]')!.click();
    host.querySelector<HTMLButtonElement>('[aria-label="红"]')!.click();
  });
  await act(() => { sendButton().click(); return Promise.resolve(); });
  expect(endpoints.danmuPlayMatch).toHaveBeenCalledWith(media);
  expect(endpoints.danmuPlaySend).toHaveBeenCalledWith({ episode_id: 123, text: "名场面 +1", mode: 1, color: 0xfe0302, position: 74.5 });
  expect(input().value).toBe("");
  expect(host.querySelector('[role="status"]')?.textContent).toContain("第 74 秒");
  expect(host.querySelector('[aria-label="红"]')?.getAttribute("aria-checked")).toBe("true");
});

it("keeps the draft for retry when sending fails", async () => {
  vi.mocked(endpoints.danmuPlaySend).mockRejectedValueOnce(new Error("网络异常"));
  await render();
  setInput("重试这条");
  await act(() => { sendButton().click(); return Promise.resolve(); });
  expect(input().value).toBe("重试这条");
  expect(host.querySelector('[role="status"]')?.textContent).toBe("发送失败：网络异常");
  expect(sendButton().disabled).toBe(false);
});

it("blocks empty submissions and Enter during IME composition", async () => {
  await render();
  expect(sendButton().disabled).toBe(true);
  setInput("输入法选字");
  const composing = new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true, cancelable: true });
  await act(() => { input().dispatchEvent(composing); return Promise.resolve(); });
  expect(composing.defaultPrevented).toBe(true);
  expect(endpoints.danmuPlaySend).not.toHaveBeenCalled();
});


function PlayerControls({ fullscreen }: { fullscreen: boolean }) {
  const composer = useWatchDanmuSend({ identity: "test:21:0", account: "test", allowed: true,
    media, position: () => 0 });
  const [menu, setMenu] = useState<MenuName | null>(fullscreen ? "danmu-send" : null);
  return <WatchDanmuControls fullscreen={fullscreen} composer={composer} enabled loading={false}
    onToggle={() => undefined} openMenu={menu} onOpen={setMenu}>{null}</WatchDanmuControls>;
}

it.each([false, true])("clicks the login prompt and enables sending after binding (fullscreen=%s)", async fullscreen => {
  vi.spyOn(endpoints, "bindDanmuPlayAccount").mockResolvedValue({ ok: true, logged_in: true });
  await render(false, <PlayerControls fullscreen={fullscreen} />);
  act(() => { host.querySelector<HTMLButtonElement>("button.danmu-login-entry")!.click(); });
  const dialog = document.body.querySelector('[role="dialog"][aria-label="登录弹弹play"]')!;
  const credential = dialog.querySelector("input")!;
  expect(credential.type).toBe("password");
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(credential, "fixture-personal");
    credential.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(() => {
    dialog.querySelector<HTMLButtonElement>('button[type="submit"]')!.click();
    return Promise.resolve();
  });
  // React Query publishes the new account snapshot on its notification tick.
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(endpoints.bindDanmuPlayAccount).toHaveBeenCalledWith("fixture-personal");
  expect(document.body.querySelector('[role="dialog"]')).toBeNull();
  expect(input()).toBeTruthy();
  expect(host.querySelector("button.danmu-login-entry")).toBeNull();
});

it("resolves the selected special and preserves a fractional number and file", async () => {
  await render(true, <Composer kind="sp" episode={2.5} file={3} />);
  setInput("只发到特典");
  await act(() => { sendButton().click(); return Promise.resolve(); });
  expect(endpoints.danmuPlayMatch).toHaveBeenCalledWith({ ...media, episode_kind: "sp", episode: 2.5, file: 3 });
  expect(endpoints.danmuPlaySend).toHaveBeenCalledOnce();
});

it("keeps unmatched comments so the viewer can select a target and retry", async () => {
  vi.mocked(endpoints.danmuPlayMatch).mockRejectedValueOnce(new ApiError("no match", 404));
  await render(true, <Composer kind="sp" />);
  setInput("待选择");
  await act(() => { sendButton().click(); return Promise.resolve(); });
  expect(input().value).toBe("待选择");
  expect(host.querySelector('[role="status"]')?.textContent).toContain("选择");
  expect(endpoints.danmuPlaySend).not.toHaveBeenCalled();
  await act(() => { sendButton().click(); return Promise.resolve(); });
  expect(endpoints.danmuPlaySend).toHaveBeenCalledOnce();
  expect(input().value).toBe("");
});

it.each(["kind", "file", "guest", "login", "unmount"])("drops a delayed match after a %s change", async change => {
  let resolve!: (item: { ok: boolean; episodeId: number }) => void;
  vi.mocked(endpoints.danmuPlayMatch).mockReturnValueOnce(new Promise(done => { resolve = done; }));
  await render();
  setInput("原先的片源");
  await act(() => { sendButton().click(); return Promise.resolve(); });
  expect(endpoints.danmuPlayMatch).toHaveBeenCalledOnce();
  if (change === "login") bumpSessionEpoch();
  if (change === "unmount") await render(true, <div />);
  if (change === "kind") await render(true, <Composer kind="sp" />);
  if (change === "file") await render(true, <Composer file={8} />);
  if (change === "guest") await render(true, <Composer allowed={false} />);
  await act(() => { resolve({ ok: true, episodeId: 1002 }); return Promise.resolve(); });
  expect(endpoints.danmuPlaySend).not.toHaveBeenCalled();
  if (change === "file" || change === "kind") expect(input().value).toBe("");
});

it.each([0, 0.5, Number.MAX_SAFE_INTEGER + 1])("blocks invalid target %s before posting", async episodeId => {
  vi.mocked(endpoints.danmuPlayMatch).mockResolvedValueOnce({ ok: true, episodeId });
  await render();
  setInput("还没有确认目标");
  await act(() => { sendButton().click(); return Promise.resolve(); });
  expect(endpoints.danmuPlaySend).not.toHaveBeenCalled();
  expect(input().value).toBe("还没有确认目标");
});

it("retains a draft until the send response acknowledges delivery", async () => {
  vi.mocked(endpoints.danmuPlaySend).mockResolvedValueOnce({ ok: true, sent: false });
  await render();
  setInput("等待确认");
  await act(() => { sendButton().click(); return Promise.resolve(); });
  expect(input().value).toBe("等待确认");
  expect(host.querySelector('[role="status"]')?.textContent).toContain("未收到发送确认");
  expect(sendButton().disabled).toBe(false);
});
