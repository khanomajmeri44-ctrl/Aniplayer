import { tNow } from "../i18n";
import { api, isNetworkError } from "./api";
import { abortable, abortableDelay } from "./abortable";
import type { ApiTimingObserver } from "./apiTiming";

/** A bounded retry for this read-only startup request, never for /start or writes. */
export async function readStartupMetadata<T>(path: string, signal: AbortSignal, onRetry: (attempt: number) => void, onTiming?: ApiTimingObserver): Promise<T> {
  const controller = new AbortController();
  const cancel = () => controller.abort(signal.reason);
  if (signal.aborted) cancel();
  else signal.addEventListener("abort", cancel, { once: true });
  const timer = setTimeout(() => controller.abort(new DOMException(tNow("detail.startupMetadata.timeout"), "TimeoutError")), 15_000);
  try {
    for (let attempt = 0; ; attempt++) {
      controller.signal.throwIfAborted();
      try { return await abortable(api<T>(path, { signal: controller.signal }, onTiming), controller.signal); }
      catch (error) {
        // HTTP auth/quota/not-found and malformed JSON are not transient fetch errors.
        if (controller.signal.aborted || !isNetworkError(error) || attempt >= 2) throw error;
        onRetry(attempt + 1);
        await abortableDelay(500 * (attempt + 1), controller.signal);
      }
    }
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", cancel);
  }
}
