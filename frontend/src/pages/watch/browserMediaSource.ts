export function sourceEvent(target: EventTarget, ready: string, signal: AbortSignal, run?: () => void): Promise<void> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const cleanup = () => {
      target.removeEventListener(ready, onReady);
      target.removeEventListener("error", onError);
      signal.removeEventListener("abort", onAbort);
    };
    const onReady = () => { cleanup(); resolve(); };
    const onError = () => { cleanup(); reject(new Error("Local media output failed")); };
    const onAbort = () => {
      cleanup();
      reject(signal.reason instanceof Error ? signal.reason : new DOMException("Local output canceled", "AbortError"));
    };
    target.addEventListener(ready, onReady, { once: true });
    target.addEventListener("error", onError, { once: true });
    signal.addEventListener("abort", onAbort, { once: true });
    try { run?.(); } catch (error) { cleanup(); reject(error instanceof Error ? error : new Error(String(error))); }
  });
}
