import { useEffect, useRef } from "react";
import { observeTranscodeProgress } from "./transcodeProgress";
import { transcodeStatusEndedEarly } from "./transcodeLeaseHealth";
import { seekAheadOfTranscodeFrontier, type ActiveTranscode } from "../../lib/playerRuntime";
import type { TranscodeStatus } from "./videoTypes";

type Ports = {
  lease: () => ActiveTranscode | null;
  attempt: () => number;
  generation: () => number;
  position: () => number;
  frontier: (value: number) => void;
  caughtUp: () => void;
  hardwareStatus: (status: TranscodeStatus, lease: ActiveTranscode, attempt: number, generation: number) => boolean;
  leaseLost?: (status: TranscodeStatus, lease: ActiveTranscode, attempt: number) => void;
  visible: () => void;
  cancelRecovery: () => void;
};

/** One existing 8s heartbeat owns lease renewal, frontier updates and hardware
 * failure observation. No additional status polling or device probe is added. */
export function useWatchTranscodeHeartbeat(ports: Ports): void {
  const live = useRef(ports);
  useEffect(() => { live.current = ports; }, [ports]);
  useEffect(() => {
    let disposed = false;
    let pending: { controller: AbortController; timeout: number; lease: ActiveTranscode; attempt: number } | null = null;
    const cancelPending = () => {
      if (!pending) return;
      window.clearTimeout(pending.timeout);
      pending.controller.abort();
      pending = null;
    };
    const heartbeat = (replace = false) => {
      const owner = live.current, lease = owner.lease(), attempt = owner.attempt(), generation = owner.generation();
      if (!lease?.key) { cancelPending(); return; }
      if (pending && !replace && pending.lease === lease && pending.attempt === attempt) return;
      cancelPending();
      const controller = new AbortController();
      const timeout = window.setTimeout(() => {
        if (pending?.controller === controller) cancelPending();
      }, 10_000);
      pending = { controller, timeout, lease, attempt };
      void fetch("/api/transcode/heartbeat", {
        method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: lease.key, client_id: lease.clientId }), signal: controller.signal,
      }).then(response => response.ok ? response.json() : null).then((data: TranscodeStatus | null) => {
        if (disposed || controller.signal.aborted || pending?.controller !== controller
          || !data || live.current.lease() !== lease || live.current.attempt() !== attempt) return;
        if (live.current.hardwareStatus(data, lease, attempt, generation)) return;
        const frontier = observeTranscodeProgress(lease, data);
        if (frontier > 0) {
          live.current.frontier(frontier);
          if (!seekAheadOfTranscodeFrontier(live.current.position(), frontier, 1.5)) live.current.caughtUp();
        }
        if (lease.completedEnd === undefined && (transcodeStatusEndedEarly(data) || (data.status === "ready" && data.ready))) {
          live.current.leaseLost?.(data, lease, attempt);
        }
      }).catch(() => undefined).finally(() => {
        window.clearTimeout(timeout);
        if (pending?.controller === controller) pending = null;
      });
    };
    const onVisibility = () => {
      if (document.visibilityState !== "visible") return;
      heartbeat(true); live.current.visible();
    };
    const timer = window.setInterval(heartbeat, 8_000);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      disposed = true;
      cancelPending();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      live.current.cancelRecovery();
    };
  }, []);
}
