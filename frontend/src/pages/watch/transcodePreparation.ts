import { api } from "../../lib/api";
import { abortable, abortableDelay } from "../../lib/abortable";
import { preparedStartupMedia } from "../../lib/startupPlayback";
import type { ActiveTranscode } from "../../lib/playerRuntime";
import type { TranscodeStatus } from "./videoTypes";
import { tNow } from "../../i18n";

export function requestsSoftwareRecovery(status: TranscodeStatus): boolean {
  return status.status === "failed" && status.ready === false && status.hardware_recovery === "software";
}

type Preparation = {
  body: Record<string, unknown>;
  signal: AbortSignal;
  deadline: number;
  startTime: number;
  /** Only a cutover waits for the larger server window. The playback gate
   * measures the real browser buffer after a foreground attachment. */
  weakStartup?: boolean;
  playbackRate?: number;
  failedHardwareKey?: string;
  canceled: () => boolean;
  recoveryAllowed?: () => boolean;
  started: (status: TranscodeStatus) => void;
  /** A start may already have registered a server lease when its response
   * loses the cancellation race. Reconcile with the current owner, without
   * publishing stale speculative/newest-start state through started(). */
  lateStarted?: (status: TranscodeStatus) => void;
  stop: (lease: ActiveTranscode) => void;
};

/** Owns the complete start/queued/status preparation protocol. One logical
 * preparation has one deadline, one polling budget and at most one CPU handoff.
 * A pause generation change can suppress just the CPU handoff (null), while
 * legitimate preparation without autoplay retains its original authorization.
 * Source attachment and concurrent lease adoption remain with the page owner. */
export async function prepareTranscode(input: Preparation): Promise<TranscodeStatus | null> {
  const { signal, body } = input;
  const clientId = String(body.client_id);
  let software = body.software_decode === true;
  const check = () => {
    signal.throwIfAborted();
    if (input.canceled()) throw new DOMException("Preparation superseded", "AbortError");
    if (Date.now() >= input.deadline) throw new Error(tNow("watch.prepareDeadline.timeout"));
  };
  const start = async () => {
    check();
    const status = await abortable(api<TranscodeStatus>("/api/transcode/start", {
      method: "POST", body: JSON.stringify(body), signal,
    }).then(status => {
      // Observe the underlying result even if abortable() has already rejected.
      // Only the owner can decide whether a newer attempt shares this key.
      if (signal.aborted || input.canceled()) input.lateStarted?.(status);
      else input.started(status);
      return status;
    }), signal);
    check();
    if (software && status.key === input.failedHardwareKey) throw new Error(tNow("watch.transcodePreparation.sourceUnchanged"));
    return status;
  };
  let status = await start();
  let attempts = 0;
  for (;;) {
    check();
    if (requestsSoftwareRecovery(status) && !software) {
      const failedKey = status.key;
      input.stop({ key: failedKey, clientId });
      if (input.recoveryAllowed?.() === false) return null;
      software = true;
      body.software_decode = true;
      status = await start();
      if (status.key === failedKey) throw new Error(tNow("watch.transcodePreparation.sourceUnchanged"));
      continue;
    }
    if (status.status === "failed" || preparedStartupMedia(status, input.startTime, input.weakStartup ?? false, input.playbackRate)) return status;
    // A finalized playlist will never publish the missing startup media.
    if (status.status === "ready") throw new Error(tNow("watch.transcodePreparation.endedEarly"));
    if (attempts >= 180) return status;
    await abortableDelay(status.status === "queued" ? 1200 : 250, signal);
    check();
    status = status.status === "queued" ? await start() : await abortable(api<TranscodeStatus>(
      `/api/transcode/status?key=${encodeURIComponent(status.key)}&client_id=${encodeURIComponent(clientId)}`, { signal },
    ), signal);
    attempts++;
  }
}
