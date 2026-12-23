import { completedTranscodeEnd } from '../../lib/completedTranscode';
import type { ActiveTranscode } from '../../lib/playerRuntime';
import type { TranscodeStatus } from './videoTypes';

// Heartbeat and reconnect/status reads share one publication frontier for the
// same attachment. A new attachment gets a fresh object even when keys match.
const frontiers = new WeakMap<ActiveTranscode, number>();
export function observeTranscodeProgress(lease: ActiveTranscode, status: TranscodeStatus): number {
  const completed = completedTranscodeEnd(status);
  if (completed !== undefined) lease.completedEnd = Math.max(lease.completedEnd ?? 0, completed);
  const observed = Number(status.transcoded_until || 0);
  const frontier = Math.max(frontiers.get(lease) ?? 0, lease.completedEnd ?? 0,
    Number.isFinite(observed) && observed > 0 ? observed : 0);
  frontiers.set(lease, frontier);
  return frontier;
}
