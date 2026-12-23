import { useEffect, useMemo, useRef } from "react";
import type { BrowserTranscode } from "./browserClientTranscode";

type Attempt = Parameters<typeof import("./browserClientTranscode").openBrowserClientTranscode>[0];

export function useBrowserClientTranscode(identity: string, enabled: boolean) {
  const settings = useRef({ identity, enabled });
  useEffect(() => { settings.current = { identity, enabled }; }, [identity, enabled]);
  const active = useRef<BrowserTranscode | null>(null);
  const localUrl = useRef("");
  const failedIdentity = useRef("");
  const source = useRef({ identity: "", compatibility: false });
  const controls = useMemo(() => ({
    source(id: string, compatibility: boolean) { source.current = { identity: id, compatibility }; },
    active(this: void) { return active.current !== null; },
    handlesMediaError(media: HTMLVideoElement, directUrl: string, identity: string) {
      if (media.src && localUrl.current === media.src) return true;
      if (media.getAttribute("src") === directUrl
        && (media.error?.code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED || media.error?.code === MediaError.MEDIA_ERR_DECODE)) {
        source.current = { identity, compatibility: true };
      }
      return false;
    },
    close() { active.current?.close(); active.current = null; },
    reject(id: string) { failedIdentity.current = id; },
    async try(id: string, attempt: Attempt): Promise<boolean> {
      if (!settings.current.enabled || settings.current.identity !== id || source.current.identity !== id
        || !source.current.compatibility || failedIdentity.current === id
        || !Number.isFinite(attempt.start) || !Number.isFinite(attempt.duration)
        || attempt.start < 0 || attempt.start >= attempt.duration
        || typeof MediaSource === "undefined") return false;
      try {
        const { openBrowserClientTranscode } = await import("./browserClientTranscode");
        const result = await openBrowserClientTranscode({
          ...attempt,
          attach(url) { localUrl.current = url; attempt.attach(url); },
        });
        if (attempt.signal.aborted || settings.current.identity !== id) { result.close(); return false; }
        active.current = result;
        return true;
      } catch {
        if (!attempt.signal.aborted) failedIdentity.current = id;
        return false;
      }
    },
  }), []);
  useEffect(() => () => controls.close(), [controls, identity]);
  return controls;
}
