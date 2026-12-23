import { tNow } from "../i18n";

/** 兼容播放准备超时文案（调用时取当前语言；transcodePreparation.ts 复用同一键）。 */
export function prepareTimeoutMessage(): string {
  return tNow("watch.prepareDeadline.timeout");
}

/** The absolute wall-clock deadline survives delayed timer delivery on resume.
 * Pair with abortable(request, signal): an intercepted fetch need not settle itself. */
export function armPrepareDeadline(controller: AbortController, timeoutMs: number, onExpire: (elapsedMs: number) => void) {
  const startedAt = Date.now();
  let disposed = false;
  const check = () => {
    if (disposed || controller.signal.aborted || Date.now() - startedAt < timeoutMs) return;
    onExpire(Date.now() - startedAt);
    controller.abort(new Error(prepareTimeoutMessage()));
  };
  const timer = setTimeout(check, timeoutMs);
  if (typeof window !== "undefined") {
    window.addEventListener("pageshow", check);
    window.addEventListener("focus", check);
  }
  if (typeof document !== "undefined") document.addEventListener("visibilitychange", check);
  return {
    check,
    dispose() {
      disposed = true;
      clearTimeout(timer);
      if (typeof window !== "undefined") {
        window.removeEventListener("pageshow", check);
        window.removeEventListener("focus", check);
      }
      if (typeof document !== "undefined") document.removeEventListener("visibilitychange", check);
    },
  };
}
