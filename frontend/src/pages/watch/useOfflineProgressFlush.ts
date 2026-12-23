import { useCallback, useEffect, useRef } from "react";
import { api, endpoints } from "../../lib/api";
import { flushAllPendingProgress } from "../../lib/offlineProgress";

/** Flush this account's offline watch progress on page load and on every
 * reconnect. Failed entries stay queued for the next attempt. */
export function useOfflineProgressFlush(accountId: string): () => Promise<void> {
  const busy = useRef(false);
  const flush = useCallback(async () => {
    if (busy.current || !navigator.onLine) return;
    busy.current = true;
    try {
      await flushAllPendingProgress(
        accountId,
        async (entry) => {
          const payload = await api<{ item?: { position?: number; updated_at?: number; revision?: number } }>(
            `/api/v1/watch-progress/item?bangumi_id=${entry.bangumiId}&episode=${entry.episode}&file=${entry.file}${entry.episodeKind === "sp" ? "&kind=sp" : ""}`,
          );
          return payload.item;
        },
        (body) => endpoints.saveWatchProgress(body),
      );
    } catch {
      // Network failures keep the queue; the next mount/online event retries.
    } finally {
      busy.current = false;
    }
  }, [accountId]);
  useEffect(() => { void flush(); }, [flush]);
  return flush;
}
