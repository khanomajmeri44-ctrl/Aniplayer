import { useEffect, useRef } from "react";
import { playerMetrics } from "../../lib/playerMetrics";

/** Read real DOM/data/image readiness after a paint opportunity. Diagnostics
 * update attributes rather than rerendering the entire video page. */
export function useWatchPageObservation(identity: string) {
  const pageRef = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const page = pageRef.current;
    if (!page) return;
    const metrics = playerMetrics();
    for (const name of ["pageContentReadyMs", "pageImagesReadyMs", "pageCompleteMs"]) delete page.dataset[name];
    page.dataset.pageImageErrors = "0";
    let startedAt = metrics.sessionStartedAt;
    let frame: number | null = null;
    let disposed = false;
    const measured = new Set<string>();
    const mark = (name: string, kind: string) => {
      if (measured.has(name)) return;
      measured.add(name);
      const elapsed = Math.ceil(metrics.elapsedMs());
      page.dataset[name] = String(elapsed);
      metrics.record(kind, elapsed);
    };
    const check = () => {
      frame = null;
      if (disposed) return;
      if (startedAt !== metrics.sessionStartedAt) {
        startedAt = metrics.sessionStartedAt;
        measured.clear();
        for (const name of ["pageContentReadyMs", "pageImagesReadyMs", "pageCompleteMs"]) delete page.dataset[name];
      }
      page.dataset.playerStartedAt = String(startedAt);
      page.dataset.playerClockSource = metrics.clockSource;
      page.dataset.playerSummary = JSON.stringify(metrics.summary());
      const regions = Array.from(page.querySelectorAll<HTMLElement>("[data-page-region]"));
      const ready = regions.length === 4 && regions.every(region => region.dataset.loadState === "ready");
      if (!ready) return;
      mark("pageContentReadyMs", "page_content_ready");
      const images = Array.from(page.querySelectorAll<HTMLImageElement>(".watch-meta img, .watch-side img"));
      if (!images.every(image => image.complete && image.naturalWidth > 0)) return;
      mark("pageImagesReadyMs", "page_images_ready");
      if (document.fonts && document.fonts.status !== "loaded") return;
      // A second frame lets the ready content/images reach a real paint.
      if (!measured.has("pageCompleteMs")) {
        frame = window.requestAnimationFrame(() => {
          frame = null;
          if (disposed) return;
          // React may replace a ready region/image between frames. Detached
          // nodes from the first check cannot establish the current page state.
          const currentRegions = Array.from(page.querySelectorAll<HTMLElement>("[data-page-region]"));
          const currentImages = Array.from(page.querySelectorAll<HTMLImageElement>(".watch-meta img, .watch-side img"));
          if (startedAt === metrics.sessionStartedAt && currentRegions.length === 4
            && currentRegions.every(region => region.dataset.loadState === "ready")
            && currentImages.every(image => image.complete && image.naturalWidth > 0)
            && (!document.fonts || document.fonts.status === "loaded")) mark("pageCompleteMs", "page_complete");
          else if (startedAt !== metrics.sessionStartedAt) schedule();
        });
      }
    };
    const schedule = () => { if (frame === null && !disposed) frame = window.requestAnimationFrame(check); };
    const imageError = (event: Event) => {
      if (event.target instanceof HTMLImageElement && event.target.closest(".watch-meta, .watch-side")) {
        page.dataset.pageImageErrors = String(Number(page.dataset.pageImageErrors || 0) + 1);
        metrics.record("page_image_error");
      }
      schedule();
    };
    const observer = new MutationObserver(schedule);
    observer.observe(page, { childList: true, subtree: true, attributes: true, attributeFilter: ["data-load-state", "src"] });
    page.addEventListener("load", schedule, true);
    page.addEventListener("error", imageError, true);
    document.fonts?.addEventListener("loadingdone", schedule);
    const unsubscribe = metrics.subscribe(schedule);
    schedule();
    return () => {
      disposed = true;
      if (frame !== null) window.cancelAnimationFrame(frame);
      observer.disconnect();
      unsubscribe();
      page.removeEventListener("load", schedule, true);
      page.removeEventListener("error", imageError, true);
      document.fonts?.removeEventListener("loadingdone", schedule);
    };
  }, [identity]);
  return pageRef;
}
