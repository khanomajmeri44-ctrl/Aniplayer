import { afterEach, expect, it, vi } from 'vitest';
import { startQuarkTvPolling } from './quarkTvLogin';

afterEach(() => vi.useRealTimers());

it('polls immediately without overlapping requests and stops on success', async () => {
  vi.useFakeTimers();
  let resolve!: (value: { status: string; ok: boolean }) => void;
  const poll = vi.fn().mockImplementationOnce(() => new Promise(r => { resolve = r; }))
    .mockResolvedValue({ status: 'ok', ok: true });
  const onResult = vi.fn();
  const stop = startQuarkTvPolling(poll, onResult, vi.fn());
  expect(poll).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(15000);
  expect(poll).toHaveBeenCalledTimes(1);
  resolve({ status: 'pending', ok: false });
  await vi.advanceTimersByTimeAsync(3000);
  expect(onResult).toHaveBeenLastCalledWith({ status: 'ok', ok: true });
  await vi.advanceTimersByTimeAsync(30000);
  expect(poll).toHaveBeenCalledTimes(2);
  stop();
});

it('stops on an expired QR', async () => {
  vi.useFakeTimers();
  const poll = vi.fn().mockResolvedValue({ status: 'expired', ok: false });
  const onResult = vi.fn();
  startQuarkTvPolling(poll, onResult, vi.fn());
  await vi.advanceTimersByTimeAsync(30000);
  expect(poll).toHaveBeenCalledTimes(1);
  expect(onResult).toHaveBeenCalledWith({ status: 'expired', ok: false });
});

it('ignores an old response after cleanup', async () => {
  vi.useFakeTimers();
  let resolve!: (value: { status: string; ok: boolean }) => void;
  const poll = vi.fn(() => new Promise<{ status: string; ok: boolean }>(r => { resolve = r; }));
  const onResult = vi.fn();
  const stop = startQuarkTvPolling(poll, onResult, vi.fn());
  stop();
  resolve({ status: 'ok', ok: true });
  await vi.advanceTimersByTimeAsync(30000);
  expect(onResult).not.toHaveBeenCalled();
  expect(poll).toHaveBeenCalledTimes(1);
});

it('reports repeated network errors and stops for explicit retry', async () => {
  vi.useFakeTimers();
  const poll = vi.fn().mockRejectedValue(new Error('暂时不可用'));
  const onError = vi.fn();
  startQuarkTvPolling(poll, vi.fn(), onError);
  await vi.advanceTimersByTimeAsync(30000);
  expect(poll).toHaveBeenCalledTimes(3);
  expect(onError).toHaveBeenCalledWith(expect.objectContaining({ message: '暂时不可用' }));
});

it('accepts a successful polling response whose login is still pending', async () => {
  const { pollQuarkTvSession } = await import('./quarkTvLogin');
  const originalFetch = globalThis.fetch;
  globalThis.fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: false, status: 'pending' }), { status: 200 }));
  try {
    await expect(pollQuarkTvSession('session-one')).resolves.toEqual({ ok: false, status: 'pending' });
    expect(globalThis.fetch).toHaveBeenCalledWith('/api/v1/quark/login/tv/poll', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ session_id: 'session-one' }),
    }));
  } finally { globalThis.fetch = originalFetch; }
});
