// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import { useWatchTranscodeRecovery } from './useWatchTranscodeRecovery';

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });
it('deduplicates reconnects, expires once, and fences ignored-abort responses and unmount', async () => {
  vi.useFakeTimers(); vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const pending: Array<{ resolve: (value: Response) => void; signal?: AbortSignal | null }> = [];
  vi.stubGlobal('fetch', (_url: string, init: RequestInit) => new Promise<Response>(resolve => { pending.push({ resolve, signal: init.signal }); }));
  const video = document.createElement('video');
  const lease = { key: 'one', clientId: 'viewer' }, publish = vi.fn(() => 60), rebuild = vi.fn(async () => { await Promise.resolve();});
  let trigger!: (visibility?: boolean) => void, attempt = 1;
  function Fixture() {
    trigger = useWatchTranscodeRecovery({ identity: 'episode', lease: () => lease, video: () => video,
      loading: () => false, terminal: () => false, retryableGiveUp: () => false, resetGiveUp() {}, intent: () => true, updateIntent() {},
      attempt: () => attempt, generation: () => 0, hardwareStatus: () => false, publish, position: () => 30, rebuild, retry() {}, failed() {}, hls: () => false, recovery: () => null }).recover;
    return null;
  }
  const root = createRoot(document.createElement('div'));
  await act(async () => { await Promise.resolve(); root.render(<Fixture />); });
  trigger(); trigger(); expect(pending).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(10_000);
  expect(pending[0].signal?.aborted).toBe(true);
  trigger(); expect(pending).toHaveLength(2);
  const response = () => new Response(JSON.stringify({ key: 'one', status: 'expired', ready: false }), { headers: { 'Content-Type': 'application/json' } });
  await act(async () => { await Promise.resolve(); pending[0].resolve(response()); });
  expect(publish).not.toHaveBeenCalled(); expect(rebuild).not.toHaveBeenCalled();
  attempt++;
  await act(async () => { await Promise.resolve(); pending[1].resolve(response()); });
  expect(publish).not.toHaveBeenCalled();
  trigger();
  await act(async () => { return await Promise.resolve(root.unmount()); });
  expect(pending[2].signal?.aborted).toBe(true);
  await act(async () => { await Promise.resolve(); pending[2].resolve(response()); });
  expect(rebuild).not.toHaveBeenCalled();
  expect(vi.getTimerCount()).toBe(0);
});
