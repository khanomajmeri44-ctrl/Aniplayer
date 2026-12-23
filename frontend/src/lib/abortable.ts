function abortReason(signal: AbortSignal): Error {
  return signal.reason instanceof Error ? signal.reason : new DOMException("Canceled", "AbortError");
}

/** Race work that cannot itself be canceled (dynamic import) without allowing
 * its eventual result to reattach an obsolete player. Callers check the same
 * signal before every side effect after awaiting. */
export function abortable<T>(promise: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return promise;
  return new Promise<T>((resolve, reject) => {
    const cancel = () => reject(abortReason(signal));
    // Observe late rejection even when the caller has already canceled.
    const cleanup = () => signal.removeEventListener("abort", cancel);
    void promise.then(
      (value) => { cleanup(); resolve(value); },
      (reason: unknown) => { cleanup(); reject(reason instanceof Error ? reason : new Error("Asynchronous operation failed", { cause: reason })); },
    );
    if (signal.aborted) { cancel(); return; }
    signal.addEventListener("abort", cancel, { once: true });
  });
}

export function abortableDelay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(abortReason(signal)); return; }
    const done = () => { signal.removeEventListener("abort", cancel); resolve(); };
    const timer = setTimeout(done, ms);
    const cancel = () => { clearTimeout(timer); reject(abortReason(signal)); };
    signal.addEventListener("abort", cancel, { once: true });
  });
}
