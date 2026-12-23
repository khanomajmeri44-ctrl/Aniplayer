import { expect, it, vi } from 'vitest';
import { playbackConnectionNotice, playbackControlPauses, runPlaybackCommand, type PlaybackCommandPorts } from './playbackCommand';
function fixture() {
  let intent = true;
  const pause = vi.fn();
  const video = { paused: true, pause } as unknown as HTMLVideoElement;
  const p: PlaybackCommandPorts = { guest: () => false, video: () => video, terminal: () => false, blocked: () => false,
    intent: () => intent, loading: () => false, setIntent: value => { intent = value; }, retry: vi.fn(async () => {}),
    buffered: vi.fn(), fallback: vi.fn(async () => {}), paused: vi.fn(), hint: vi.fn(), failed: vi.fn() };
  return { p, video, pause };
}
it('explicit play requests the gate on the first click even when old intent is already true', async () => {
  const { p } = fixture(); await runPlaybackCommand('play', p);
  expect(p.intent()).toBe(true); expect(p.buffered).toHaveBeenCalledOnce(); expect(p.paused).not.toHaveBeenCalled();
});
it('waiting uses pause semantics consistently with the shortcut and explicit pause', async () => {
  const { p, pause } = fixture(); expect(playbackControlPauses(p.intent(), false, false)).toBe(true);
  await runPlaybackCommand('toggle', p); expect(p.intent()).toBe(false); expect(pause).toHaveBeenCalledOnce();
  expect(playbackControlPauses(p.intent(), false, false)).toBe(false);
  await runPlaybackCommand('pause', p); expect(p.intent()).toBe(false); expect(p.buffered).not.toHaveBeenCalled();
});
it('browser denial offers play and the shortcut retries without first canceling intent', async () => {
  const { p } = fixture(); p.blocked = () => true;
  expect(playbackControlPauses(true, false, true)).toBe(false);
  await runPlaybackCommand('toggle', p); expect(p.intent()).toBe(true); expect(p.buffered).toHaveBeenCalledOnce();
});
it('does not bypass a pending preparation or guest authority', async () => {
  const { p } = fixture(); p.loading = () => true; await runPlaybackCommand('play', p);
  expect(p.buffered).not.toHaveBeenCalled(); expect(p.hint).toHaveBeenCalledWith('准备完成后继续播放');
  p.guest = () => true; await runPlaybackCommand('pause', p); expect(p.intent()).toBe(true);
});
it('retries a terminal source only on a play request', async () => {
  const { p } = fixture(); p.terminal = () => true; await runPlaybackCommand('pause', p);
  expect(p.retry).not.toHaveBeenCalled(); await runPlaybackCommand('play', p); expect(p.retry).toHaveBeenCalledOnce();
});
it('does not promise automatic playback after the user paused while offline', () => {
  expect(playbackConnectionNotice('offline', false)).toBe('网络已断开');
  expect(playbackConnectionNotice('recovering', false)).toBe('网络已恢复');
  expect(playbackConnectionNotice('online', true)).toBeNull();
  expect(playbackConnectionNotice('recovering', true)).toContain('继续播放');
});
