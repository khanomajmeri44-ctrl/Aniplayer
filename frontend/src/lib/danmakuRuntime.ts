let runtime: Promise<typeof import("danmaku")> | null = null;
/** Start the optional engine download alongside data, with retry after failure. */
export function loadDanmakuRuntime(): Promise<typeof import("danmaku")> {
  return runtime ??= import("danmaku").catch((error: unknown) => {
    runtime = null;
    throw error;
  });
}
