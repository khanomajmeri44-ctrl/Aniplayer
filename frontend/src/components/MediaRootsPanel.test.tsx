// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import MediaRootsPanel from "./MediaRootsPanel";

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });

const mediaRoots = [
  { id: 1, name: "本机片库", enabled: true, is_primary: true, status: "online", host_path: "/media" },
  { id: 2, name: "远程片库", enabled: true, is_primary: false, status: "online", mount_type: "smb" },
];

it("shows successful checks and explains a failed SMB check on the correct card", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const host = document.createElement("div");
  document.body.append(host);
  const app = createRoot(host);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const responseFor = (url: string) => {
    if (url === "/api/v1/media-roots") return json({ ok: true, items: mediaRoots });
    if (url.endsWith("/1/validate")) return json({
      ok: true, enabled: true, readable: true, writable: true, downloader_mapping: true, ab_sync_ready: true,
    });
    if (url.endsWith("/2/validate")) return json({
      ok: false, enabled: true, readable: false, writable: false, downloader_mapping: false,
      ab_sync_ready: true, smb_mount_verified: false,
    });
    return json({ detail: "unexpected request" }, 404);
  };
  const fetch = vi.fn((url: string) => Promise.resolve(responseFor(url)));
  vi.stubGlobal("fetch", fetch);
  const interact = (action: () => void) => act(async () => { action(); await Promise.resolve(); });
  const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
  try {
    await interact(() => {
      app.render(<QueryClientProvider client={client}><MediaRootsPanel /></QueryClientProvider>);
    });
    await settle();
    const [primary, smb] = [...host.querySelectorAll("article")];
    await interact(() => primary.querySelector<HTMLButtonElement>('button[title="验证目录"]')!.click());
    await settle();
    expect(primary.querySelector('[role="status"]')?.textContent).toContain("目录检查通过");
    expect(smb.querySelector('[role="status"]')).toBeNull();
    await interact(() => smb.querySelector<HTMLButtonElement>('button[title="验证目录"]')!.click());
    await settle();
    expect(smb.querySelector('[role="status"]')?.textContent).toContain("SMB 挂载未通过核验");
    expect(primary.querySelector('[role="status"]')).toBeNull();
    expect(host.textContent).not.toContain("HTTP 200");
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([
      "/api/v1/media-roots", "/api/v1/media-roots/1/validate", "/api/v1/media-roots/2/validate",
    ]);
  } finally {
    await interact(() => app.unmount());
    client.clear();
    host.remove();
    vi.unstubAllGlobals();
  }
});
