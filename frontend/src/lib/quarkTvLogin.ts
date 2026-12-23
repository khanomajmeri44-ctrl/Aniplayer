import { tNow } from "../i18n";

export interface QuarkTvPollResult { ok: boolean; status: string; message?: string }

export async function pollQuarkTvSession(sessionId: string): Promise<QuarkTvPollResult> {
  // Pending/expired are normal poll results even though login itself is not successful.
  const response = await fetch('/api/v1/quark/login/tv/poll', {
    method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sessionId }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || result.message || `HTTP ${response.status}`);
  if (!['pending', 'expired', 'superseded', 'ok'].includes(result.status)) throw new Error(tNow("detail.quarkTvLogin.unknownStatus"));
  return result;
}

/** One request at a time; cleanup also invalidates an already pending response. */
export function startQuarkTvPolling(
  poll: () => Promise<QuarkTvPollResult>,
  onResult: (result: QuarkTvPollResult) => void,
  onError: (error: unknown) => void,
): () => void {
  let active = true;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let errors = 0;
  const step = async () => {
    try {
      const result = await poll();
      if (!active) return;
      errors = 0;
      onResult(result);
      if (result.status !== 'pending') { active = false; return; }
    } catch (error) {
      if (!active) return;
      if (++errors >= 3) { active = false; onError(error); return; }
    }
    if (active) timer = setTimeout(() => { void step(); }, 3000);
  };
  void step();
  return () => { active = false; if (timer !== undefined) clearTimeout(timer); };
}
