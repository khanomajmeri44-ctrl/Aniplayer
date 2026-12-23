// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { catalogQueryKey } from "../lib/catalogQuery";
import type { User } from "../types";
import LibraryPage from "./LibraryPage";
import DetailPage from "./DetailPage";

const user: User = { id: "viewer", username: "viewer", enabled: true, is_admin: false, role: "user", permissions: [] };
const series = "series:comet";
const entries = [
  { id: 18, title: "遥星 故乡", label: "故乡", kind: "movie", season: 1 },
  { id: 29, title: "遥星 启程", label: "启程", kind: "movie", season: 2 },
].map(item => ({ ...item, expected_count: 1, landed_count: 0 }));
const items = entries.map((item, index) => ({
  ...item, status: "missing", series_key: series, series_title: "遥星", series_entries: entries,
  year: 2010 + index, search_aliases: [index ? "遥星 M6" : "遥星 M60"], installment_kind: "movie",
  episode_statuses: [], summary: { expected_count: 1, landed_count: 0 },
}));
let client: QueryClient;
let host: HTMLDivElement;
let root: Root;
let media: number[];
const save = vi.fn();
const interact = (action: () => void) => act(async () => {
  action();
  await Promise.resolve();
});

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
  media = [];
  save.mockClear();
  client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(catalogQueryKey(user.id), { ok: true, items });
  vi.stubGlobal("fetch", (input: string | URL) => {
    const id = String(input).match(/\/library\/(\d+)\/episodes(?:\?|$)/)?.[1];
    if (id) media.push(Number(id));
    return Promise.resolve(Response.json({ ok: true, items: [], rooms: [] }));
  });
});
afterEach(async () => {
  await interact(() => root.unmount());
  client.clear();
  host.remove();
  vi.unstubAllGlobals();
  localStorage.clear();
});

async function open(url: string, saved: number) {
  const props = { preferences: { series_installments: { [series]: saved } }, onPreferences: save };
  await interact(() => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[url]}>
          <Routes>
            <Route path="/library" element={<LibraryPage userId={user.id} {...props} />} />
            <Route path="/library/:id" element={<DetailPage user={user} {...props} />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  });
}

it.each([
  ["M006", 18, 29, ".anime-cover"],
  ["遥星剧场版60", 29, 18, ".anime-title-link"],
  ["启程", 18, 29, ".card-detail-link"],
  ["遥星", 29, 29, ".anime-cover"],
  ["", 29, 29, ".anime-title-link"],
] as const)("follows the displayed installment for %s and keeps the preference for series links", async (q, saved, target, selector) => {
  await open("/library?q=" + encodeURIComponent(q), saved);
  const links = [...host.querySelectorAll<HTMLAnchorElement>(".masonry-library article a")];
  expect(links).toHaveLength(3);
  expect(new Set(links.map(a => a.href)).size).toBe(1);
  await interact(() => host.querySelector<HTMLAnchorElement>(selector)!.click());
  expect(host.querySelector(".detail-title h1")?.textContent).toBe(entries.find(x => x.id === target)?.title);
  expect(media).toEqual([target]);
  expect(save).not.toHaveBeenCalled();
});

it("keeps an explicitly chosen tab even while the previous preference is still in flight", async () => {
  await open("/library/18", 18);
  await interact(() => host.querySelectorAll<HTMLButtonElement>(".installment-picker button")[1].click());
  expect(save).toHaveBeenCalledWith({ series_installments: { [series]: 29 } });
  expect(host.querySelector(".detail-title h1")?.textContent).toBe(entries[1].title);
  expect(media).toEqual([18, 29]);
});

it.each([
  ["/library/29?view=installment", 18, 29],
  ["/library/29?view=unknown", 18, 18],
  ["/library/18", 373, 18],
] as const)("resolves a fresh page at %s without modifying the saved member", async (url, saved, expected) => {
  await open(url, saved);
  expect(media).toEqual([expected]);
  expect(host.querySelector(".detail-title h1")?.textContent).toBe(entries.find(x => x.id === expected)?.title);
  expect(save).not.toHaveBeenCalled();
});

it("never opens an excluded member even through a previously copied exact link", async () => {
  client.setQueryData(catalogQueryKey(user.id), {
    ok: true, items: items.map(item => ({ ...item, series_entries: [entries[0]] })),
  });
  await open("/library/29?view=installment", 29);
  expect(media).toEqual([18]);
  expect(host.querySelector(".detail-title h1")?.textContent).toBe(entries[0].title);
  expect(save).not.toHaveBeenCalled();
});
