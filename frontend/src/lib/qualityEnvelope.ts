/** Only real, comparable and playable sampled-content measurements enter ABR. */
export type MeasuredRendition = Readonly<{
  id: string; height: number; measured_kbps: number; quality: number; playlist: string;
}>;
export type MeasuredRecipe = Readonly<{
  status: "measured"; recipe_id: string; metric: "xpsnr-luma-7.1.5";
  comparison: "sampled-content"; render_basis: "source"; budget_basis: "delivered-kbps";
  source_height: number; coverage: readonly (readonly [number, number])[];
  renditions: readonly MeasuredRendition[];
}>;
export type MeasuredLevelLike = { height?: number; uri?: string; url?: string | string[] };

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : null;
}
function finite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}
const fields = new Set(["id", "height", "measured_kbps", "quality", "playlist"]);

export function parseMeasuredRecipe(value: unknown, sourceHeight?: number): MeasuredRecipe | null {
  const raw = record(value);
  if (!raw || raw.status !== "measured" || typeof raw.recipe_id !== "string" || !/^[a-f0-9]{64}$/.test(raw.recipe_id)
    || raw.metric !== "xpsnr-luma-7.1.5" || raw.comparison !== "sampled-content"
    || raw.render_basis !== "source" || raw.budget_basis !== "delivered-kbps"
    || !finite(raw.source_height) || !Number.isSafeInteger(raw.source_height) || raw.source_height <= 0
    || (sourceHeight !== undefined && (!finite(sourceHeight) || sourceHeight <= 0 || sourceHeight !== raw.source_height))) return null;
  if (!Array.isArray(raw.coverage) || !raw.coverage.length || raw.coverage.length > 3) return null;
  const coverage: (readonly [number, number])[] = [];
  let previousEnd = 0;
  for (const interval of raw.coverage) {
    if (!Array.isArray(interval) || interval.length !== 2) return null;
    const [start, duration] = interval;
    // Backend coverage is [start, duration], not [start, end].
    if (!finite(start) || !finite(duration) || start < previousEnd || duration <= 0 || !Number.isFinite(start + duration)) return null;
    coverage.push(Object.freeze([start, duration] as const));
    previousEnd = start + duration;
  }
  if (!Array.isArray(raw.renditions) || !raw.renditions.length || raw.renditions.length > 16) return null;
  const points: MeasuredRendition[] = [], ids = new Set<string>();
  const declaredMinimum = finite(raw.min_height) && Number.isSafeInteger(raw.min_height) && raw.min_height > 0
    ? raw.min_height : Math.min(raw.source_height, 720);
  const minimum = Math.min(declaredMinimum, Math.min(raw.source_height, 1080));
  const maximum = Math.min(raw.source_height, 1080);
  for (const input of raw.renditions) {
    const row = record(input);
    if (!row || Object.keys(row).some(key => !fields.has(key))
      || typeof row.id !== "string" || !/^[A-Za-z0-9_-]{1,80}$/.test(row.id) || ids.has(row.id)
      || !finite(row.height) || !Number.isSafeInteger(row.height) || row.height < minimum || row.height > maximum
      || !finite(row.measured_kbps) || row.measured_kbps <= 0 || !finite(row.quality)
      || row.playlist !== `stream_${row.id}.m3u8`) return null;
    ids.add(row.id);
    points.push(Object.freeze({ id: row.id, height: row.height, measured_kbps: row.measured_kbps,
      quality: row.quality, playlist: row.playlist }));
  }
  return Object.freeze({ status: "measured", recipe_id: raw.recipe_id, metric: "xpsnr-luma-7.1.5",
    comparison: "sampled-content", render_basis: "source", budget_basis: "delivered-kbps",
    source_height: raw.source_height, coverage: Object.freeze(coverage), renditions: Object.freeze(points) });
}

/** Discrete Pareto frontier. A convex hull would lose some budget-optimal encodes. */
export function measuredFrontier(points: readonly MeasuredRendition[]): readonly MeasuredRendition[] {
  const sorted = [...points].sort((a, b) => a.measured_kbps - b.measured_kbps || b.quality - a.quality
    || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  const frontier: MeasuredRendition[] = [];
  for (const point of sorted) {
    if (!frontier.length || point.quality > frontier.at(-1)!.quality) frontier.push(point);
  }
  return frontier;
}

/** Budget already includes the caller's safety margin and playback consumption rate. */
export function chooseMeasuredRendition(recipe: MeasuredRecipe, budgetKbps: number): MeasuredRendition | null {
  if (!finite(budgetKbps) || budgetKbps <= 0) return null;
  return measuredFrontier(recipe.renditions).filter(point => point.measured_kbps <= budgetKbps).at(-1) ?? null;
}

/** Resolve actual variant URLs in this source directory; never map by height. */
export function bindMeasuredLevels(recipe: MeasuredRecipe, levels: readonly MeasuredLevelLike[],
  manifestUrl: string, origin: string): ReadonlyMap<number, MeasuredRendition> | null {
  if (levels.length !== recipe.renditions.length) return null;
  try {
    const base = new URL(manifestUrl, origin);
    if (base.origin !== new URL(origin).origin || base.username || base.password) return null;
    // Relative URL resolution drops the master's query. The HLS endpoint
    // binds each child to the same transcode generation, including after
    // a restart under the same cache key. Preserve only that binding.
    const versions = base.searchParams.getAll("generation");
    const generation = versions[0];
    if (versions.length > 1 || (generation !== undefined && !/^[0-9a-f]{32}$/.test(generation))) return null;
    const expected = new Map<string, MeasuredRendition>();
    for (const point of recipe.renditions) {
      const url = new URL(point.playlist, base);
      if (generation !== undefined) url.searchParams.set("generation", generation);
      expected.set(url.href, point);
    }
    const bound = new Map<number, MeasuredRendition>(), seen = new Set<string>();
    for (const [index, level] of levels.entries()) {
      const urls = [level.uri, ...(Array.isArray(level.url) ? level.url : [level.url])]
        .filter((url): url is string => typeof url === "string" && url.length > 0);
      if (!urls.length) return null;
      const resolved = urls.map(url => new URL(url, base).href);
      const point = expected.get(resolved[0]);
      if (!point || seen.has(point.id) || resolved.some(url => url !== resolved[0])
        || (level.height !== undefined && (!finite(level.height) || level.height < 0 || (level.height > 0 && level.height !== point.height)))) return null;
      seen.add(point.id);
      bound.set(index, point);
    }
    return bound;
  } catch { return null; }
}
