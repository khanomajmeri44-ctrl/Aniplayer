// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AccountPage from "./AccountPage";
import type { User } from "../types";

// 用户管理面板：邀请码卡位于顶部；非管理员权限编辑器默认折叠、点头部展开。

const ADMIN: User = { id: "u-admin", username: "duo0621", role: "admin", enabled: true, permissions: ["users.manage", "settings.manage"], is_admin: true };

const TREE = [
  {
    id: "library",
    label: "片库与播放",
    children: [
      { id: "monitor.view", label: "查看监控", description: "查看番剧状态" },
      { id: "monitor.refresh", label: "刷新状态", description: "触发状态刷新" },
      { id: "mikan.browse", label: "浏览 Mikan", description: "浏览 Mikan 列表" },
    ],
  },
];

const USERS = [
  ADMIN,
  { id: "u-2", username: "xiaoyu", role: "user", enabled: true, permissions: ["monitor.view"], daily_traffic_limit_gb: 5 },
];

let root: Root;
let host: HTMLDivElement;
let queryClient: QueryClient;
let invitePosts: unknown[];
let guestAccessPosts: unknown[];

const jsonResponse = (payload: unknown) => new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });

// 查询解析 + tab 切换渲染链需要多轮宏任务才稳定；单次 flush 会读到中间态。
const flush = async () => {
  for (let round = 0; round < 3; round += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  }
};

// 受控输入必须走原生 value setter, 直接赋值会被 React 的 value tracker 去重,
// onChange 不会触发。
const setInputValue = (input: HTMLInputElement, value: string) => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.appendChild(host);
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  invitePosts = [];
  guestAccessPosts = [];
  root = createRoot(host);
  vi.stubGlobal("fetch", (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/api/v1/users/guest-access")) {
      if (init?.method === "POST") {
        guestAccessPosts.push(JSON.parse(typeof init?.body === "string" ? init.body : "{}"));
        return Promise.resolve(jsonResponse({ ok: true, guest_access: true }));
      }
      return Promise.resolve(jsonResponse({ ok: true, guest_access: false }));
    }
    if (url.includes("/api/users")) return Promise.resolve(jsonResponse({ ok: true, users: USERS, permissions: [], permission_tree: TREE, default_permissions: ["monitor.view"] }));
    if (url.includes("/api/v1/invites")) {
      if (init?.method === "POST") {
        invitePosts.push(JSON.parse(typeof init?.body === "string" ? init.body : "{}"));
        return Promise.resolve(jsonResponse({ ok: true, invite: { id: 9, code: "ABCD-1111-2222" } }));
      }
      return Promise.resolve(jsonResponse({ ok: true, invites: [{
        id: 9, code: "ABCD-1111-2222", name: "夏日元气", permissions: ["monitor.view", "mikan.browse"],
        daily_traffic_limit_gb: 5, max_uses: 1, used_count: 0, expires_at: 1893456000,
        expired: false, disabled: false, created_at: 1760000000,
      }] }));
    }
    return Promise.resolve(jsonResponse({ ok: true }));
  });
});

afterEach(async () => {
  await act(async () => {
    queryClient.clear();
    root.unmount();
    await Promise.resolve();
  });
  host.remove();
  vi.unstubAllGlobals();
});

const renderUsersTab = () => {
  act(() => {
    root.render(
      createElement(QueryClientProvider, { client: queryClient },
        createElement(MemoryRouter, { initialEntries: ["/account?tab=users"] },
          createElement(AccountPage, { user: ADMIN, onLogout: () => undefined }))),
    );
  });
};

describe("AccountPage users panel", () => {
  it("toggles passwordless guest access from the users panel", async () => {
    renderUsersTab();
    await flush();
    const card = host.querySelector<HTMLElement>("#users-guest");
    expect(card).toBeTruthy();
    const toggle = card!.querySelector<HTMLInputElement>('input[type="checkbox"]');
    expect(toggle).toBeTruthy();
    await act(async () => { toggle!.click(); await Promise.resolve(); });
    expect(guestAccessPosts).toEqual([{ enabled: true }]);
  });

  it("labels the new account fields and explains the daily limit without a placeholder", async () => {
    renderUsersTab();
    await flush();
    const form = host.querySelector<HTMLFormElement>(".create-user")!;
    expect(form.closest("[hidden]")).toBeNull();
    const fields = form.querySelectorAll("input");
    expect(fields).toHaveLength(3);
    for (const field of fields) expect(field.labels?.length).toBe(1);
    const limit = form.querySelector<HTMLInputElement>('input[type="number"]')!;
    expect(limit.closest("label")?.textContent).toContain("每日流量");
    act(() => limit.closest("label")!.querySelector<HTMLElement>(".settings-hint")!.focus());
    expect(document.querySelector('[role="tooltip"]')?.textContent).toContain("0");
    expect(limit.value).toBe("0");
  });

  it("keeps the invite card before the create form in the DOM and in its own pane", async () => {
    renderUsersTab();
    await flush();
    const invite = host.querySelector(".invite-card");
    const form = host.querySelector<HTMLFormElement>(".create-user");
    expect(invite).toBeTruthy();
    expect(form).toBeTruthy();
    expect(invite!.compareDocumentPosition(form!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(invite!.closest("[hidden]")).not.toBeNull();
    act(() => host.querySelectorAll<HTMLButtonElement>(".settings-panes button")[1].click());
    expect(invite!.closest("[hidden]")).toBeNull();
    expect(form!.closest("[hidden]")).not.toBeNull();
  });

  it("seeds invite permission selection from defaults after the async tree arrives", async () => {
    // 回归：permission_tree 晚于组件首渲染到达时，useState 初始化器已把选中
    // 定格为空——页面全部 pill 未选、生成的邀请码不带任何权限。现改为树首次
    // 就绪后按 defaults 播种一次。
    renderUsersTab();
    await flush();
    const pills = host.querySelectorAll<HTMLButtonElement>(".invite-permission-pill");
    expect(pills.length).toBe(3);
    // defaults = ["monitor.view"]：对应 pill 选中，其余未选。
    const pressed = [...pills].filter((pill) => pill.getAttribute("aria-pressed") === "true");
    expect(pressed).toHaveLength(1);
    expect(pressed[0]?.getAttribute("title")).toBe("monitor.view");
    // 计数与全选/清空操作可用。
    expect(host.querySelector(".invite-permissions-head")?.textContent).toContain("已选 1/3");
    const selectAll = [...host.querySelectorAll<HTMLButtonElement>(".invite-permissions-actions button")].find((button) => button.textContent === "全选")!;
    await act(async () => { selectAll.click(); await Promise.resolve(); });
    expect([...host.querySelectorAll<HTMLButtonElement>(".invite-permission-pill")].every((pill) => pill.getAttribute("aria-pressed") === "true")).toBe(true);
  });

  it("keeps each non-admin permission editor collapsed by default", async () => {
    renderUsersTab();
    await flush();
    const toggle = host.querySelector<HTMLButtonElement>(".user-expand-toggle");
    expect(toggle).toBeTruthy();
    expect(toggle!.getAttribute("aria-expanded")).toBe("false");
    expect(toggle!.textContent).toContain("xiaoyu");
    // 折叠时权限树不在文档中；管理员卡没有折叠开关。
    expect(host.querySelector(".perm-tree")).toBeNull();
    expect(host.querySelectorAll(".user-expand-toggle")).toHaveLength(1);
  });

  it("expands and collapses the editor from the header toggle", async () => {
    renderUsersTab();
    await flush();
    const toggle = host.querySelector<HTMLButtonElement>(".user-expand-toggle")!;
    await act(async () => { toggle.click(); await Promise.resolve(); });
    expect(host.querySelector(".perm-tree")).toBeTruthy();
    expect(host.querySelector(".user-expand-toggle")!.getAttribute("aria-expanded")).toBe("true");
    await act(async () => { host.querySelector<HTMLButtonElement>(".user-expand-toggle")!.click(); await Promise.resolve(); });
    expect(host.querySelector(".perm-tree")).toBeNull();
  });

  it("explains each zero-valued invite field on focus and rejects negative days inline", async () => {
    renderUsersTab();
    await flush();
    const access = [...host.querySelectorAll<HTMLButtonElement>(".settings-panes button")].find(b => b.textContent === "邀请与访客")!;
    act(() => access.click());
    const row = host.querySelector(".invite-create-row")!;
    expect(row.closest("[hidden]")).toBeNull();
    expect(row.textContent).not.toContain("0 为不限");
    const fields = row.querySelectorAll('input[type="number"]');
    expect(fields).toHaveLength(3);
    for (const [index, meaning] of ["0 为不限", "0 为不限次数", "0 为永久有效"].entries()) {
      const help = fields[index].closest("label")?.querySelector<HTMLElement>(".settings-hint");
      expect(help).toBeTruthy();
      act(() => help!.focus());
      expect(document.querySelector('[role="tooltip"]')?.textContent).toContain(meaning);
      act(() => help!.blur());
      expect(document.querySelector('[role="tooltip"]')).toBeNull();
    }
    // 名称与自定义号码输入框存在。
    const inputs = host.querySelectorAll<HTMLInputElement>(".invite-create-row input");
    expect(inputs.length).toBe(5);
    // 负数有效期: 行内报错, 不发创建请求。
    const expires = inputs[4];
    await act(async () => { setInputValue(expires, "-7"); await Promise.resolve(); });
    const createButton = [...host.querySelectorAll<HTMLButtonElement>(".invite-create-row button")].find((button) => button.textContent?.includes("生成邀请码"))!;
    const postsBefore = invitePosts.length;
    await act(async () => { createButton.click(); await Promise.resolve(); });
    expect((host.querySelector(".form-error") ?? document.querySelector(".form-error"))?.textContent).toContain("不能为负数");
    expect(invitePosts.length).toBe(postsBefore);
  });

  it("copies the code from the row and opens a detail dialog with permission labels", async () => {
    renderUsersTab();
    await flush();
    const codeButton = host.querySelector<HTMLButtonElement>("button.invite-code")!;
    expect(codeButton.textContent).toContain("ABCD-1111-2222");
    await act(async () => { codeButton.click(); await Promise.resolve(); });
    expect(codeButton.textContent).toContain("已复制");
    // 详情按钮: 打开弹窗并展示中文名权限。
    const detailButton = [...host.querySelectorAll<HTMLButtonElement>(".invite-list article button")].find((button) => button.textContent?.includes("详情"))!;
    await act(async () => { detailButton.click(); await Promise.resolve(); });
    const modal = document.querySelector(".glass-modal");
    expect(modal?.textContent).toContain("邀请码详情 · 夏日元气");
    expect(modal?.textContent).toContain("查看监控、浏览 Mikan");
    // 有效期: 秒级时间戳按毫秒换算, 不再显示 1970。
    expect(modal?.textContent).not.toContain("1970");
    document.querySelector(".glass-modal")?.remove();
  });
});
