import type { ActiveTranscode } from "../../lib/playerRuntime";
import { requestsSoftwareRecovery } from "./transcodePreparation";
import type { TranscodeStatus } from "./videoTypes";

type RecoveryPorts = {
  current: () => { lease: ActiveTranscode | null; attempt: number; intent: boolean; terminal: boolean;
    preparing: boolean; seeking: boolean; ended: boolean; hostPaused: boolean };
  release: (lease: ActiveTranscode) => void;
  prepare: (signal: AbortSignal) => Promise<boolean>;
  failed: (reason: unknown) => void;
};

/** Runtime recovery is an owned, bounded request. Pause/teardown abort it;
 * seek/profile/source supersession is fenced by the existing prepare attempt. */
export class HardwarePlaybackRecovery {
  private recoveredAttempt: number | null = null;
  private epoch = 0;
  get generation(): number { return this.epoch; }
  private pending: AbortController | null = null;

  cancel(): void {
    this.epoch++;
    this.pending?.abort();
    this.pending = null;
  }

  handle(status: TranscodeStatus, lease: ActiveTranscode, attempt: number, ports: RecoveryPorts, generation = this.epoch): boolean {
    if (!requestsSoftwareRecovery(status) || status.key !== lease.key) return false;
    const current = ports.current();
    if (generation !== this.epoch || current.lease !== lease || current.attempt !== attempt || !current.intent || current.terminal
      || current.preparing || current.seeking || current.ended || current.hostPaused || this.recoveredAttempt === attempt) return true;
    this.recoveredAttempt = attempt;
    this.cancel();
    const controller = new AbortController();
    this.pending = controller;
    ports.release(lease);
    void ports.prepare(controller.signal).catch(reason => {
      if (!controller.signal.aborted && this.pending === controller) ports.failed(reason);
    }).finally(() => { if (this.pending === controller) this.pending = null; });
    return true;
  }
}
