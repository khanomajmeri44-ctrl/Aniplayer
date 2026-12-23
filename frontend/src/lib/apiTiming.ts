/** Opt-in transport evidence. Header wait includes browser scheduling, network
 * and server work; it is not a measurement of network latency alone. */
export type ApiRequestTiming = {
  headersMs: number | null;
  bodyMs: number | null;
  totalMs: number;
  serverAppMs: number | null;
  status: number | null;
  outcome: "complete" | "failed" | "aborted";
  requestId?: string;
};
export type ApiTimingObserver = (timing: ApiRequestTiming) => void;

export function beginApiTiming(observer?: ApiTimingObserver) {
  if (!observer) return undefined;
  const started = performance.now();
  let received: number | null = null;
  let response: Response | undefined;
  return {
    headers(value: Response) { received = performance.now(); response = value; },
    finish(outcome: ApiRequestTiming["outcome"]) {
      const ended = performance.now();
      // Read only the numeric app duration, never server descriptions, URLs,
      // request bodies or arbitrary headers into player diagnostics.
      const duration = response?.headers.get("server-timing")?.match(/(?:^|,)\s*app\s*;\s*dur\s*=\s*(\d+(?:\.\d+)?)(?=\s*(?:;|,|$))/i)?.[1];
      const serverAppMs = duration === undefined ? null : Number(duration);
      const rawId = response?.headers.get("x-request-id");
      const requestId = rawId && /^[\w.-]{1,128}$/.test(rawId) ? rawId : undefined;
      try {
        observer({ headersMs: received === null ? null : Math.max(0, received - started),
          bodyMs: received === null ? null : Math.max(0, ended - received), totalMs: Math.max(0, ended - started),
          serverAppMs: serverAppMs !== null && Number.isFinite(serverAppMs) ? serverAppMs : null,
          status: response?.status ?? null, outcome, ...(requestId ? { requestId } : {}) });
      } catch { /* Observation must not replace errors or trigger retries. */ }
    },
  };
}
