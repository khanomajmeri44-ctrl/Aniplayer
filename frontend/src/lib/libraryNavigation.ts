import type { BangumiItem, Preferences } from "../types";

// A series link resumes the remembered member. A selected work must remain
// selected on reload or when opened in another tab, without writing a preference.
export function libraryHref(id: number, view: "series" | "installment"): string {
  return `/library/${id}${view === "installment" ? "?view=installment" : ""}`;
}

export function resolveLibraryItem(
  routeId: number,
  routeItem: Pick<BangumiItem, "series_key" | "series_entries"> | undefined,
  saved: Preferences["series_installments"],
  params: URLSearchParams,
): number {
  const entries = routeItem?.series_entries;
  if (!routeItem || !entries?.length) return routeId;
  const allowed = entries.some(entry => entry.id === routeId);
  if (allowed && params.get("view") === "installment") return routeId;
  const preferred = routeItem.series_key && saved?.[routeItem.series_key];
  if (preferred && entries.some(entry => entry.id === preferred)) return preferred;
  return allowed ? routeId : entries[0].id;
}
