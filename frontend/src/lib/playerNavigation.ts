import { playerMetrics } from "./playerMetrics";

/** A season's episode target may be resolved asynchronously. Preserve the
 * actual click time while waiting, then bind it to the resolved destination. */
export function captureWatchNavigation(): (target: string) => void {
  const clickedAt = Date.now();
  const monotonicAt = performance.now();
  return target => playerMetrics().record("navigation_start", monotonicAt, target, clickedAt);
}

/** Capture before React navigation so route-chunk download belongs to startup.
 * Modified/new-tab clicks have a different document and cannot share its clock. */
export function listenForWatchNavigation(): () => void {
  const clicked = (event: MouseEvent) => {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || !(event.target instanceof Element)) return;
    const control = event.target.closest<HTMLElement>("a[href], [data-middle-href]");
    if (!control || control.matches(":disabled") || control.getAttribute("aria-disabled") === "true") return;
    const href = control.dataset.middleHref || control.getAttribute("href");
    if (!href) return;
    const url = new URL(href, window.location.href);
    if (url.origin !== window.location.origin || url.pathname !== "/watch") return;
    captureWatchNavigation()(url.pathname + url.search);
  };
  document.addEventListener("click", clicked, true);
  return () => document.removeEventListener("click", clicked, true);
}
