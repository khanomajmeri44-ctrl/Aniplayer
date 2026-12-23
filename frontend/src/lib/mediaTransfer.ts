/** Completed, uncached media payload evidence. Waiting is a separate clock. */
export type MediaResource = {
  name: string; startTime: number; transferSize: number; encodedBodySize: number;
  responseStart?: number; responseEnd?: number; responseStatus?: number; deliveryType?: string;
};
export type FragmentTransfer = {
  id: string; source: string; rate: number; at: number;
  bytes: number; downloadSeconds: number; waitSeconds: number; mediaSeconds: number;
};
type FragmentObservation = {
  frag?: { sn?: number | string; level?: number; cc?: number; duration?: number; type?: string; url?: string };
  part?: { index?: number; duration?: number } | null;
  stats?: { loaded?: number; aborted?: boolean; retry?: number; loading?: { start?: number; first?: number; end?: number } };
};

export function fragmentTransfer(data: FragmentObservation, resource: MediaResource | undefined,
  context: { source: string; rate: number; at: number; timeOrigin: number }): FragmentTransfer | null {
  const { frag, stats } = data;
  const { start, first, end } = stats?.loading || {};
  const mediaSeconds = data.part?.duration ?? frag?.duration;
  const bytes = stats?.loaded;
  if (!frag || frag.type !== "main" || typeof frag.sn !== "number" || !Number.isFinite(frag.sn)
    || stats?.aborted || (stats?.retry ?? 0) > 0 || !resource || resource.name !== frag.url
    || resource.responseStatus === 304 || resource.deliveryType === "cache"
    || !Number.isFinite(resource.transferSize) || !Number.isFinite(resource.encodedBodySize)
    || resource.transferSize <= 0 || resource.encodedBodySize <= 0 || resource.transferSize < resource.encodedBodySize
    || typeof start !== "number" || typeof first !== "number" || typeof end !== "number"
    || ![start, first, end, bytes, mediaSeconds, context.rate, context.at].every(Number.isFinite)
    || start < 0 || first < start || end <= first || Math.abs(resource.startTime - start) > 5
    || typeof bytes !== "number" || bytes <= 0 || typeof mediaSeconds !== "number" || mediaSeconds <= 0
    || !context.source || context.rate <= 0) return null;
  const responseStart = resource.responseStart, responseEnd = resource.responseEnd;
  if (typeof responseStart !== "number" || typeof responseEnd !== "number"
    || ![responseStart, responseEnd, context.timeOrigin].every(Number.isFinite)
    || responseStart <= 0 || responseStart < resource.startTime || responseEnd <= responseStart
    || context.timeOrigin < 0 || context.timeOrigin + responseEnd > context.at + 5) return null;
  // Allow up to 5ms of epoch rounding; never publish a future sample.
  // HLS callbacks may run long after a response completes (busy/background tab).
  // ResourceTiming is the network clock; callback arrival is only an upper bound.
  return { source: context.source, rate: context.rate, at: Math.min(context.at, context.timeOrigin + responseEnd), id: `${frag.cc ?? 0}:${frag.level ?? 0}:${frag.sn}:${data.part?.index ?? "whole"}:${start}`,
    bytes, downloadSeconds: (responseEnd - responseStart) / 1000, waitSeconds: (responseStart - resource.startTime) / 1000, mediaSeconds };
}

/** Observer-fed evidence stays bounded even after the browser's global buffer fills. */
export class MediaResourceLog {
  private readonly entries = new Map<string, MediaResource>();
  constructor(private readonly limit = 128) {}
  add(entries: readonly MediaResource[]): void {
    for (const entry of entries) {
      if (typeof entry.name !== "string" || !Number.isFinite(entry.startTime)) continue;
      // A full global ResourceTiming buffer may replay an old request while
      // the observer already holds this URL's newer completed request.
      const previous = this.entries.get(entry.name);
      if (previous && previous.startTime > entry.startTime) continue;
      this.entries.delete(entry.name);
      this.entries.set(entry.name, { name: entry.name, startTime: entry.startTime,
        transferSize: entry.transferSize, encodedBodySize: entry.encodedBodySize,
        responseStart: entry.responseStart, responseEnd: entry.responseEnd, responseStatus: entry.responseStatus, deliveryType: entry.deliveryType });
      while (this.entries.size > Math.max(1, Math.min(this.limit, 512))) {
        const first = this.entries.keys().next().value;
        if (first === undefined) break;
        this.entries.delete(first);
      }
    }
  }
  find(url: string, started: number): MediaResource | undefined {
    const entry = this.entries.get(url);
    return entry && Math.abs(entry.startTime - started) <= 5 ? entry : undefined;
  }
  clear(): void { this.entries.clear(); }
}
