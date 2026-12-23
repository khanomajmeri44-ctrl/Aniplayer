import type Hls from "hls.js";
import type { HlsConfig, Loader, LoaderCallbacks, LoaderConfiguration, LoaderContext, LoaderStats } from "hls.js";
import { retryAfterMsFromHeaders } from "./hlsRecovery";

/** Buffer growth is not transport progress: a large fragment may still be
 * downloading before the demuxer can append usable media. startLoad() aborts
 * that request. Let HLS's bounded network/retry policies own it until settled;
 * the external starvation watchdog only diagnoses an idle loading engine. */
export function hasPendingMediaRequest(hls: Pick<Hls, "inFlightFragments"> | null): boolean {
  if (!hls) return false;
  const flights = hls.inFlightFragments;
  return [flights?.main, flights?.audio].some(flight => {
    if (flight?.state === "FRAG_LOADING_WAITING_RETRY") return true;
    const stats = flight?.frag?.loader?.stats;
    // Progressive demux can enter PARSING/WAITING_INIT_PTS while fetch is
    // still reading. Transport ownership, not controller state, proves busy.
    return Boolean(stats && !stats.aborted && stats.loading.end === 0);
  });
}

/** ErrorData from the default XHR loader carries headers/body on the XHR. */
export function readMediaHttpError(details: unknown): { headers: Record<string, string>; bodyText: string } {
  const xhr = details as { getResponseHeader?: (name: string) => string | null; response?: unknown; responseText?: string; headers?: Headers } | null;
  const headers: Record<string, string> = {};
  for (const name of ["Retry-After", "X-AB-Error"]) {
    try {
      const value = xhr?.getResponseHeader?.(name) ?? xhr?.headers?.get(name);
      if (value) headers[name] = value;
    } catch { /* A disconnected XHR can reject header access. */ }
  }
  let bodyText = "";
  try {
    if (typeof xhr?.response === "string") bodyText = xhr.response;
    else if (xhr?.response instanceof ArrayBuffer) bodyText = new TextDecoder().decode(xhr.response);
    else bodyText = xhr?.responseText || "";
  } catch { /* responseText throws for arraybuffer responses. */ }
  if (headers["X-AB-Error"] === "quota-exhausted") bodyText = "[AB-ERROR:quota-exhausted]";
  return { headers, bodyText };
}

/** Shared across loader instances in ONE HLS session, including library retries.
 * Waiting is per resource, so another variant's independent request is not
 * mistaken for a retry. Terminal auth/quota errors stop the whole session.
 */
export function createGuardedHlsLoader(Base: HlsConfig["loader"], budgetMs = 90_000, onBudgetExhausted?: () => void) {
  const waits = new Map<string, number>();
  let faultDeadline = 0;
  let stableSince = 0;
  let terminal: { code: number; text: string; details: unknown } | null = null;
  return class GuardedLoader implements Loader<LoaderContext> {
    private inner: Loader<LoaderContext>;
    private timer: ReturnType<typeof setTimeout> | null = null;
    private canceled = false;
    private destroyed = false;
    private completed = false;
    private started = false;
    private callbacks: LoaderCallbacks<LoaderContext> | null = null;
    context: LoaderContext | null = null;
    constructor(config: HlsConfig) { this.inner = new Base(config); }
    get stats(): LoaderStats { return this.inner.stats; }
    getCacheAge() { return this.inner.getCacheAge?.() ?? null; }
    getResponseHeader(name: string) { return this.inner.getResponseHeader?.(name) ?? null; }
    abort() {
      if (this.canceled || this.destroyed || this.completed) return;
      this.canceled = true;
      this.clearWait();
      if (this.started) this.inner.abort();
      else if (this.context) {
        // No transport request exists yet during Retry-After, but HLS still
        // needs its pending fragment promise settled on explicit cancellation.
        this.completed = true;
        this.stats.aborted = true;
        this.callbacks?.onAbort?.(this.stats, this.context, null);
      }
    }
    private clearWait() {
      if (this.timer !== null) clearTimeout(this.timer);
      this.timer = null;
    }
    destroy() {
      if (this.destroyed) return;
      this.destroyed = true;
      this.canceled = true;
      this.clearWait();
      this.callbacks = null;
      // HLS calls destroy inside onSuccess/onError/onAbort. Calling abort
      // here emits onAbort synchronously and re-enters HLS resetLoader().
      // The transport's destroy already cancels I/O without notifying HLS.
      this.inner.destroy();
    }
    load(context: LoaderContext, config: LoaderConfiguration, callbacks: LoaderCallbacks<LoaderContext>) {
      if (this.destroyed || this.context) throw new Error("Loader can only be used once.");
      this.context = context;
      this.callbacks = callbacks;
      this.canceled = false;
      const key = context.url;
      const run = () => {
        this.timer = null;
        if (this.canceled) return;
        if (terminal) {
          this.completed = true;
          callbacks.onError(terminal, context, terminal.details, this.stats);
          return;
        }
        const wait = Math.max(0, (waits.get(key) || 0) - Date.now());
        if (wait > 0) {
          this.timer = setTimeout(run, Math.min(wait, 2_147_483_647));
          return;
        }
        // XHR's internal retries bypass load(); disable those. HLS error
        // controllers may retry, but each new loader must pass this gate.
        const noRetry = { ...config, maxRetry: 0, loadPolicy: { ...config.loadPolicy, errorRetry: null, timeoutRetry: null } };
        this.started = true;
        this.inner.load(context, noRetry, {
          ...callbacks,
          onSuccess: (...args) => {
            if (this.canceled || this.destroyed || this.completed) return;
            this.completed = true;
            waits.delete(key);
            if (faultDeadline) {
              stableSince ||= Date.now();
              if (Date.now() - stableSince >= 30_000) { faultDeadline = 0; stableSince = 0; }
            }
            callbacks.onSuccess(...args);
          },
          onError: (error, ctx, details, stats) => {
            if (this.canceled || this.destroyed || this.completed) return;
            this.completed = true;
            const info = readMediaHttpError(details);
            stableSince = 0;
            if (error.code === 401 || error.code === 403 || info.headers["X-AB-Error"] === "source-changed" || info.bodyText.includes("[AB-ERROR:quota-exhausted]") || info.bodyText.includes("今日流量额度已用完")) terminal = { ...error, details };
            if (error.code === 429 && !terminal) {
              faultDeadline ||= Date.now() + budgetMs;
              const delay = retryAfterMsFromHeaders(info.headers) ?? 1_000;
              if (Date.now() + delay >= faultDeadline) { terminal = { ...error, details }; onBudgetExhausted?.(); }
              else waits.set(key, Math.max(waits.get(key) || 0, Date.now() + delay));
            }
            if (!this.destroyed) callbacks.onError(error, ctx, details, stats);
          },
          onTimeout: (...args) => {
            if (this.canceled || this.destroyed || this.completed) return;
            this.completed = true;
            callbacks.onTimeout(...args);
          },
          onAbort: (...args) => {
            if (this.destroyed || this.completed) return;
            this.completed = true;
            callbacks.onAbort?.(...args);
          },
          onProgress: callbacks.onProgress ? (...args) => {
            if (!this.canceled && !this.destroyed && !this.completed) callbacks.onProgress?.(...args);
          } : undefined,
        });
      };
      run();
    }
  };
}
