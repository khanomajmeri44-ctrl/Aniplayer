// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { EpisodeExtras } from "./EpisodeExtras";

function mount(groups: string[]) {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const client = new QueryClient();
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  const render = (id: number, names: string[]) => {
    client.setQueryData(["episode-extras", "viewer", id], { items: names.map((group, index) => ({
      group, id: String(index), audio: group === "CD", name: group + ".file", size: 2048, album: "", duration: 5,
    })) });
    act(() => root.render(<QueryClientProvider client={client}>
      <EpisodeExtras key={id} itemId={id} userId="viewer" />
    </QueryClientProvider>));
  };
  render(1, groups);
  return { render, dispose: () => { act(() => root.unmount()); client.clear(); } };
}
afterEach(() => { document.body.replaceChildren(); vi.unstubAllGlobals(); });

it("keeps complete specials visible and groups short clips in one collapsed list", () => {
  const page = mount(["OVA", "OAD", "SP", "PV / CM", "CD", "新分类"]);
  try {
    expect(document.querySelectorAll(".bonus-specials .bonus-row")).toHaveLength(3);
    expect(document.querySelector("details")?.open).toBe(false);
    const click = (selector: string) => act(() => document.querySelector<HTMLElement>(selector)!.click());
    click("summary");
    click(".bonus-list button");
    expect(document.querySelector("video")?.getAttribute("src")).toBe("/api/v1/library/1/extras/3");
    act(() => { window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })); });
    expect(document.querySelector("video")).toBeNull();
    expect(document.querySelectorAll(".bonus-groups button")).toHaveLength(3);
    click(".bonus-groups button:nth-child(2)");
    expect(document.querySelector(".bonus-list")?.textContent).toContain("2 KB");
    click(".bonus-list button");
    expect(document.querySelector("audio")?.getAttribute("src")).toBe("/api/v1/library/1/extras/4");
    page.render(2, []);
    expect(document.querySelector("audio,details,.bonus-specials")).toBeNull();
  } finally { page.dispose(); }
});
