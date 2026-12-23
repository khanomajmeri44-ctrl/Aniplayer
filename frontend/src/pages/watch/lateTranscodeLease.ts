import type { ActiveTranscode } from '../../lib/playerRuntime';
import { decideStopOnSupersede } from '../../lib/transcodeLease';

/** A canceled request can finish after its async preparation has unwound.
 * Reconcile against the live owner, never publish it as the newest start. */
export function reconcileLateTranscodeLease(input: {
  lease: ActiveTranscode;
  attempt: number;
  currentAttempt: number;
  activeKey: string | null;
  newestKey: string | null;
  preparing: boolean;
  disposed: boolean;
  deferred: Map<string, ActiveTranscode>;
  stop: (lease: ActiveTranscode) => void;
}): void {
  const { lease } = input;
  if (!input.disposed && lease.key === input.activeKey) return;
  if (input.disposed || !input.preparing || decideStopOnSupersede({
    attempt: input.attempt, currentAttempt: input.currentAttempt,
    startedLeaseKey: lease.key, activeLeaseKey: input.activeKey,
    newestStartedLeaseKey: input.newestKey,
  })) {
    input.deferred.delete(lease.key);
    input.stop(lease);
  } else if (lease.key !== input.newestKey) {
    input.deferred.set(lease.key, lease);
  }
}
