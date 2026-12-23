// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import BackupVaultCard from "./BackupVaultCard";

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
const bundleResponse = () =>
  new Response(new Uint8Array([1, 2, 3, 4]), {
    status: 200,
    headers: {
      "content-type": "application/octet-stream",
      "content-disposition": 'attachment; filename="aniplayer-backup-test.anipbk"',
    },
  });

let fetchMock: ReturnType<typeof vi.fn>;
let requests: Array<{ url: string; init?: RequestInit }>;
let root: Root;
let host: HTMLDivElement;
let nextResponse: () => Response;

const interact = (action: () => void) => act(async () => {
  action();
  await Promise.resolve();
});
const settle = () => act(async () => {
  await new Promise((resolve) => setTimeout(resolve, 10));
});
const button = (text: string) => {
  const item = [...host.querySelectorAll("button")].find((entry) => entry.textContent?.includes(text));
  if (!item) throw new Error(`missing button: ${text}`);
  return item;
};
const passwordInputs = () => [...host.querySelectorAll("input[type=password]")] as HTMLInputElement[];
const type = async (input: HTMLInputElement, value: string) => {
  await interact(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
};
const pickFile = (file: File) => {
  const input = host.querySelector("input[type=file]");
  if (!input) throw new Error("missing file input");
  Object.defineProperty(input, "files", { value: [file], configurable: true });
  input.dispatchEvent(new Event("change", { bubbles: true }));
};

describe("BackupVaultCard", () => {
  beforeEach(() => {
    requests = [];
    nextResponse = () => json({ ok: true });
    fetchMock = vi.fn((url: string | URL, init?: RequestInit) => {
      requests.push({ url: String(url), init });
      return Promise.resolve(nextResponse());
    });
    vi.stubGlobal("fetch", fetchMock);
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  const render = async () => {
    await interact(() => root.render(createElement(BackupVaultCard)));
    await settle();
  };

  it("导出按钮在密码不足或两次不一致时禁用", async () => {
    await render();
    const [password, confirm] = passwordInputs();
    expect(button("导出并下载备份").disabled).toBe(true);
    await type(password, "short");
    await type(confirm, "short");
    expect(button("导出并下载备份").disabled).toBe(true);
    expect(host.textContent).toContain("至少需要 8 位");
    await type(password, "good-password");
    await type(confirm, "different-pass");
    expect(button("导出并下载备份").disabled).toBe(true);
    expect(host.textContent).toContain("不一致");
    await type(confirm, "good-password");
    expect(button("导出并下载备份").disabled).toBe(false);
  });

  it("导出成功后触发下载并清空密码", async () => {
    const createObjectURL = vi.fn(() => "blob:synthetic");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL, revokeObjectURL }));
    const anchorClick = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    nextResponse = bundleResponse;
    await render();
    const [password, confirm] = passwordInputs();
    await type(password, "good-password");
    await type(confirm, "good-password");
    await interact(() => button("导出并下载备份").click());
    await settle();
    expect(requests.some((item) => item.url === "/api/v1/backup/export" && item.init?.method === "POST")).toBe(true);
    expect(anchorClick).toHaveBeenCalled();
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:synthetic");
    expect(host.textContent).toContain("已导出 aniplayer-backup-test.anipbk");
    expect(passwordInputs()[0].value).toBe("");
  });

  it("检查备份失败时展示后端错误文案", async () => {
    nextResponse = () => json({ detail: "密码错误或备份文件已损坏" }, 400);
    await render();
    pickFile(new File(["x"], "backup.anipbk"));
    await type(passwordInputs()[2], "whatever-pass");
    await interact(() => button("检查备份内容").click());
    await settle();
    expect(host.textContent).toContain("密码错误或备份文件已损坏");
  });

  it("导入需要先检查并确认覆盖", async () => {
    const responses = [
      json({
        ok: true, created_at: "2026-10-28T03:00:00+0800", app_version: "1.0.0",
        secret_files: ["openlist-admin-password"], tables: { users: 6, media_items: 337 },
      }),
      json({
        ok: true, created_at: "2026-10-28T03:00:00+0800", app_version: "1.0.0",
        secret_files: ["openlist-admin-password"], tables: {},
        safety_backup: "/data/backups/import-x/state.db", restart_required: true,
      }),
    ];
    nextResponse = () => responses.shift() ?? json({ ok: true });
    await render();
    pickFile(new File(["x"], "backup.anipbk"));
    await type(passwordInputs()[2], "whatever-pass");
    await interact(() => button("检查备份内容").click());
    await settle();
    expect(host.textContent).toContain("账户：6 条");
    expect(host.textContent).toContain("媒体条目：337 条");
    expect(button("导入并覆盖当前数据").disabled).toBe(true);
    await interact(() => (host.querySelector("input[type=checkbox]") as HTMLInputElement).click());
    expect(button("导入并覆盖当前数据").disabled).toBe(false);
    await interact(() => button("导入并覆盖当前数据").click());
    await settle();
    expect(requests.some((item) => item.url === "/api/v1/backup/import" && item.init?.method === "POST")).toBe(true);
    expect(host.textContent).toContain("导入完成");
    expect(host.textContent).toContain("请立即重启 AniPlayer 服务");
    expect(host.textContent).toContain("/data/backups/import-x/state.db");
  });
});
